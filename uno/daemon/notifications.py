"""Listener locale notifiche Windows con whitelist rigida e fallback sicuro."""
import asyncio
from collections.abc import Iterable
import os
import shutil
import sqlite3
import tempfile

from .. import config
from ..core.events import Priority
from ..logging_setup import logger


def is_app_whitelisted(app_name: str, whitelist: Iterable[str]) -> bool:
    """True solo se la whitelist non e' vuota e contiene una corrispondenza."""
    items = [w.strip().lower() for w in (whitelist or ()) if isinstance(w, str) and w.strip()]
    if not items:
        return False
    low = (app_name or "").strip().lower()
    if not low:
        return False
    return any(w in low for w in items)


def _wpn_db_path() -> str:
    localappdata = os.environ.get("LOCALAPPDATA", "")
    return os.path.join(localappdata, "Microsoft", "Windows", "Notifications", "wpndatabase.db")


def _wpn_signature(src_db: str) -> tuple[tuple[int, int] | None, ...]:
    """Firma (mtime_ns, size) del DB e del suo -wal per evitare copie inutili."""
    sig = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(src_db + suffix)
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    return tuple(sig)


def _read_wpndatabase_since(last_arrival: int) -> tuple[int, list[tuple[str, str]]]:
    """Legge in sola lettura una copia temp di wpndatabase.db + WAL/SHM."""
    src_db = _wpn_db_path()
    if not os.path.isfile(src_db):
        return last_arrival, []
    tmp_dir = tempfile.mkdtemp(prefix="uno_wpn_")
    try:
        for suffix in ("", "-wal", "-shm"):
            src = src_db + suffix
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(tmp_dir, "wpndatabase.db" + suffix))
        dst_db = os.path.join(tmp_dir, "wpndatabase.db")
        conn = sqlite3.connect(f"file:{dst_db}?mode=ro", uri=True)
        try:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT n.Id, n.ArrivalTime, COALESCE(h.PrimaryId, ''), COALESCE(n.Payload, '')
                FROM Notification n
                LEFT JOIN NotificationHandler h ON n.HandlerId = h.RecordId
                WHERE n.ArrivalTime > ?
                ORDER BY n.ArrivalTime ASC
                """,
                (last_arrival,),
            )
            rows = cur.fetchall()
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    max_ts = last_arrival
    out: list[tuple[str, str]] = []
    for _nid, arrival, app_id, _payload in rows:
        if arrival and int(arrival) > max_ts:
            max_ts = int(arrival)
        out.append((str(app_id), f"Nuova notifica da {app_id}."))
    return max_ts, out


class NotificationsWatcher:
    """Osserva le notifiche Windows per le sole app in NOTIFICATIONS_WHITELIST."""

    def __init__(
        self,
        bus,
        whitelist: list[str] | None = None,
        poll_seconds: float = config.NOTIFICATIONS_POLL_SECONDS,
    ):
        self.bus = bus
        self.whitelist = list(config.NOTIFICATIONS_WHITELIST if whitelist is None else whitelist)
        self.poll_seconds = poll_seconds
        self._last_arrival = 0
        self._last_sig = None
        self._disabled_logged = False

    async def run(self, stop_event: asyncio.Event) -> None:
        if not self.whitelist:
            logger.info("[DAEMON] NotificationsWatcher inattivo (whitelist vuota)")
            return

        if not os.path.isfile(_wpn_db_path()):
            logger.info("[DAEMON] NotificationsWatcher disattivato: nessuna sorgente disponibile")
            return

        # Inizializza il cursore temporale al momento dell'avvio (ignora notifiche vecchie).
        try:
            sig = _wpn_signature(_wpn_db_path())
            self._last_arrival, _ = await asyncio.to_thread(_read_wpndatabase_since, 0)
            self._last_sig = sig
        except Exception as e:
            logger.info(f"[DAEMON] NotificationsWatcher fallback DB non disponibile: {e}")
            return

        logger.info("[DAEMON] NotificationsWatcher avviato (fallback SQLite read-only)")
        while not stop_event.is_set():
            try:
                sig = _wpn_signature(_wpn_db_path())
                if sig != self._last_sig:
                    self._last_arrival, items = await asyncio.to_thread(
                        _read_wpndatabase_since, self._last_arrival
                    )
                    self._last_sig = sig
                    for app_id, msg in items:
                        if not is_app_whitelisted(app_id, self.whitelist):
                            continue  # scarto silenzioso senza loggare app fuori whitelist
                        await self.bus.emit(
                            Priority.PROACTIVE_INFO,
                            "proactive_notice",
                            {"text": msg, "key": f"notif:{app_id.lower()}"},
                            source="notifications",
                        )
            except Exception as e:
                if not self._disabled_logged:
                    logger.info(f"[DAEMON] NotificationsWatcher errore temporaneo: {e}")
                    self._disabled_logged = True
                else:
                    logger.debug(f"[DAEMON] NotificationsWatcher errore temporaneo: {e}")

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.poll_seconds)
            except asyncio.TimeoutError:
                pass
