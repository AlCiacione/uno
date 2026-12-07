"""Listener locale notifiche Windows con whitelist rigida e fallback sicuro."""
import asyncio
from collections.abc import Iterable
import os
import re
import shutil
import sqlite3
import tempfile
import time
import xml.etree.ElementTree as ET

from .. import config
from ..core import security
from ..core.events import Priority
from ..logging_setup import logger

_NOMI_APP = {
    "whatsapp": "WhatsApp",
    "telegram": "Telegram",
    "discord": "Discord",
    "outlook": "Outlook",
    "thunderbird": "Thunderbird",
    "slack": "Slack",
    "teams": "Teams",
}


def _nome_app(app_id: str) -> str:
    """Normalizza un AUMID Windows (es. '5319275A.WhatsAppDesktop_xxx!App' -> 'WhatsApp')."""
    raw = str(app_id or "").strip()
    low = raw.lower()
    for chiave, label in _NOMI_APP.items():
        if chiave in low:
            return label
    base = raw.split("!")[0].split("_")[0].split(".")[-1]
    return base or raw


def _pulisci_mittente(raw: str) -> str:
    """Sanitizza e redige eventuali segreti dal mittente, limitando a 40 caratteri."""
    clean = re.sub(r"[^\w\s.,:'+\-]", " ", security.redact_text(str(raw or "")))
    return " ".join(clean.split())[:40].strip()


def _estrai_mittente_xml(payload: str | bytes | None) -> tuple[bool, str]:
    """Decodifica BLOB/str XML toast. Ritorna (valida_toast, mittente)."""
    if payload is None:
        return True, ""
    if isinstance(payload, (bytes, bytearray, memoryview)):
        raw = bytes(payload).decode("utf-8", errors="replace")
    else:
        raw = str(payload)
    s = raw.strip()
    if not s:
        return True, ""
    if not s.startswith("<"):
        return True, ""
    try:
        root = ET.fromstring(s)
    except ET.ParseError:
        return True, ""
    root_tag = root.tag.split("}")[-1].lower()
    if root_tag in ("badge", "tile"):
        return False, ""
    for el in root.iter():
        if el.tag == "text" or el.tag.endswith("}text"):
            if el.text and el.text.strip():
                return True, _pulisci_mittente(el.text)
    return True, ""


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
            cols = {str(r[1]).lower() for r in cur.execute("PRAGMA table_info(Notification)").fetchall()}
            type_filter = "AND LOWER(COALESCE(n.Type, '')) = 'toast'" if "type" in cols else ""
            cur.execute(
                f"""
                SELECT n.Id, n.ArrivalTime, COALESCE(h.PrimaryId, ''), COALESCE(n.Payload, '')
                FROM Notification n
                LEFT JOIN NotificationHandler h ON n.HandlerId = h.RecordId
                WHERE n.ArrivalTime > ? {type_filter}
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
    for _nid, arrival, app_id, payload in rows:
        if arrival and int(arrival) > max_ts:
            max_ts = int(arrival)
        valida, mittente = _estrai_mittente_xml(payload)
        if not valida:
            continue
        out.append((_nome_app(str(app_id)), mittente))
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
        self._last_notified: dict[tuple[str, str], float] = {}
        self._pending_groups: dict[tuple[str, str], list[float | int]] = {}

    def _format_notice(self, app_name: str, mittente: str, count: int) -> str:
        if count > 1:
            return f"{app_name}: {count} messaggi da {mittente}." if mittente else f"{app_name}: {count} nuove notifiche."
        return f"{app_name}: nuovo messaggio da {mittente}." if mittente else f"Nuova notifica da {app_name}."

    def _process_item(self, app_name: str, mittente: str, now: float) -> list[tuple[str, str, str]]:
        """Emette subito il primo messaggio dopo >5 min; raggruppa quelli successivi in 20 s."""
        chiave = (app_name, mittente)
        prev_ts = self._last_notified.get(chiave)
        if chiave not in self._pending_groups and (
            prev_ts is None or (now - prev_ts) >= config.NOTIFICATIONS_BURST_RESET_SECONDS
        ):
            self._last_notified[chiave] = now
            return [(app_name, f"notif:{app_name.lower()}", self._format_notice(app_name, mittente, 1))]
        grp = self._pending_groups.get(chiave)
        if grp is None:
            self._pending_groups[chiave] = [1, now]
        else:
            grp[0] = int(grp[0]) + 1
        return []

    def _flush_groups(self, now: float) -> list[tuple[str, str, str]]:
        pronti: list[tuple[str, str, str]] = []
        for chiave, (count, first_ts) in list(self._pending_groups.items()):
            if (now - float(first_ts)) >= config.NOTIFICATIONS_GROUP_WINDOW_SECONDS:
                self._pending_groups.pop(chiave)
                self._last_notified[chiave] = now
                app_name, mittente = chiave
                pronti.append((app_name, f"notif:{app_name.lower()}", self._format_notice(app_name, mittente, int(count))))
        return pronti

    async def _emetti_avvisi(self, avvisi: list[tuple[str, str, str]]) -> None:
        for app_name, key, msg in avvisi:
            logger.info(f"[DAEMON] notifica {app_name}")  # mai loggare il mittente
            await self.bus.emit(
                Priority.PROACTIVE_INFO,
                "proactive_notice",
                {"text": msg, "key": key, "fonte": "chat"},
                source="notifications",
            )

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
                now = time.monotonic()
                sig = _wpn_signature(_wpn_db_path())
                if sig != self._last_sig:
                    self._last_arrival, items = await asyncio.to_thread(
                        _read_wpndatabase_since, self._last_arrival
                    )
                    self._last_sig = sig
                    da_emettere: list[tuple[str, str, str]] = []
                    for app_name, mittente in items:
                        if not is_app_whitelisted(app_name, self.whitelist):
                            continue  # scarto silenzioso senza loggare app fuori whitelist
                        da_emettere.extend(self._process_item(app_name, mittente, now))
                    await self._emetti_avvisi(da_emettere)
                flushed = self._flush_groups(now)
                if flushed:
                    await self._emetti_avvisi(flushed)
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
