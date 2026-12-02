"""Watcher opzionale di cartelle locali (es. Download) per file completati."""
import asyncio
import os

from .. import config
from ..core.events import Priority
from ..logging_setup import logger
from ..tools.file_e_python import _cartella_nota

_TEMP_SUFFIXES = (".crdownload", ".part", ".tmp", ".download")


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
    ):
        self.bus = bus
        self.watched_dirs = list(config.WATCHED_DIRS if watched_dirs is None else watched_dirs)
        self.poll_seconds = poll_seconds
        self._seen_sizes: dict[str, int] = {}
        self._announced: set[str] = set()

    def _scan_once(self, dirs: list[str]) -> list[tuple[str, str]]:
        ready: list[tuple[str, str]] = []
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
                if low.endswith(_TEMP_SUFFIXES) or e.name.startswith("."):
                    continue
                try:
                    size = e.stat().st_size
                except OSError:
                    continue
                path = e.path
                if path in self._announced:
                    continue
                prev = self._seen_sizes.get(path)
                self._seen_sizes[path] = size
                if prev is not None and prev == size and size > 0:
                    self._announced.add(path)
                    ready.append((f"file:{path}", f"File completato in {os.path.basename(d)}: {e.name}."))
        return ready

    async def run(self, stop_event: asyncio.Event) -> None:
        if not self.watched_dirs:
            return
        dirs = [_resolve_dir(d) for d in self.watched_dirs]
        # Snapshot iniziale per non annunciare file gia' presenti all'avvio.
        for _, _ in self._scan_once(dirs):
            pass
        for path in list(self._seen_sizes):
            self._announced.add(path)

        logger.info(f"[DAEMON] FileWatcher avviato su {len(dirs)} cartelle")
        while not stop_event.is_set():
            try:
                for key, text in await asyncio.to_thread(self._scan_once, dirs):
                    await self.bus.emit(
                        Priority.PROACTIVE_INFO,
                        "proactive_notice",
                        {"text": text, "key": key},
                        source="file_watcher",
                    )
            except Exception as e:
                logger.debug(f"[DAEMON] FileWatcher errore: {e}")

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.poll_seconds)
            except asyncio.TimeoutError:
                pass
