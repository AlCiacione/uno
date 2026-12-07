"""Watcher opzionale di cartelle locali (es. Download) per file completati."""
import asyncio
import os

from .. import config
from ..core.events import Priority
from ..logging_setup import logger
from ..tools.file_e_python import _cartella_nota

_TEMP_SUFFIXES = (".crdownload", ".part", ".partial", ".opdownload", ".tmp", ".download")
_IGNORE_NAMES = {"desktop.ini", "thumbs.db"}


def _formatta_dimensione(size: int) -> str:
    if size >= 1_000_000:
        return f"{round(size / 1_000_000)} megabyte"
    if size >= 1_000:
        return f"{max(1, round(size / 1_000))} kilobyte"
    return f"{size} byte"


def _resolve_dir(entry: str) -> str:
    s = (entry or "").strip()
    if s.lower() in ("desktop", "documenti", "download", "immagini", "musica", "video"):
        return _cartella_nota(s.lower())
    return os.path.realpath(os.path.expanduser(s))


class FileWatcher:
    """Segnala file completati nelle cartelle configurate in WATCHED_DIRS."""

    def __init__(
        self,
        bus,
        watched_dirs: list[str] | None = None,
        poll_seconds: float = 2.0,
        min_bytes: int | None = None,
    ):
        self.bus = bus
        self.watched_dirs = list(config.WATCHED_DIRS if watched_dirs is None else watched_dirs)
        self.poll_seconds = poll_seconds
        self.min_bytes = config.WATCHED_MIN_BYTES if min_bytes is None else min_bytes
        self._seen_sizes: dict[str, tuple[int, int]] = {}
        self._announced: set[tuple[str, int, int]] = set()

    def _scan_once(self, dirs: list[str]) -> list[tuple[str, str]]:
        ready: list[tuple[str, str]] = []
        visti_ora: dict[str, tuple[int, int]] = {}
        for d in dirs:
            if not os.path.isdir(d):
                continue
            try:
                entries = list(os.scandir(d))
            except OSError:
                continue
            for e in entries:
                if not e.is_file():
                    continue
                low = e.name.lower()
                if low in _IGNORE_NAMES or low.endswith(_TEMP_SUFFIXES) or e.name.startswith("."):
                    continue
                try:
                    st = e.stat()
                except OSError:
                    continue
                size = st.st_size
                if size <= 0 or size < self.min_bytes:
                    continue
                sig = (st.st_mtime_ns, size)
                path = e.path
                visti_ora[path] = sig
                if (path, sig[0], sig[1]) in self._announced:
                    continue
                prev = self._seen_sizes.get(path)
                self._seen_sizes[path] = sig
                if prev is not None and prev == sig:
                    self._announced.add((path, sig[0], sig[1]))
                    nome_pulito = " ".join(e.name.split())[:50].strip()
                    ready.append((f"file:{path}", f"Download finito: {nome_pulito}, {_formatta_dimensione(size)}."))
        # Pruning di file rimossi o sovrascritti per evitare crescita infinita e consentire ri-annunci.
        for path in list(self._seen_sizes):
            if path not in visti_ora:
                self._seen_sizes.pop(path, None)
        self._announced = {
            item for item in self._announced
            if item[0] in visti_ora and visti_ora[item[0]] == (item[1], item[2])
        }
        return ready

    async def run(self, stop_event: asyncio.Event) -> None:
        if not self.watched_dirs:
            return
        dirs = [_resolve_dir(d) for d in self.watched_dirs]
        # Snapshot iniziale in thread per non annunciare file gia' presenti all'avvio.
        await asyncio.to_thread(self._scan_once, dirs)
        for path, (mtime_ns, size) in list(self._seen_sizes.items()):
            self._announced.add((path, mtime_ns, size))

        logger.info(f"[DAEMON] FileWatcher avviato su {len(dirs)} cartelle")
        while not stop_event.is_set():
            try:
                for key, text in await asyncio.to_thread(self._scan_once, dirs):
                    await self.bus.emit(
                        Priority.PROACTIVE_INFO,
                        "proactive_notice",
                        {"text": text, "key": key, "fonte": "download"},
                        source="file_watcher",
                    )
            except Exception as e:
                logger.debug(f"[DAEMON] FileWatcher errore: {e}")

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.poll_seconds)
            except asyncio.TimeoutError:
                pass
