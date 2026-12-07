"""Test offline per uno.daemon.file_watcher."""
import asyncio

from uno.core.events import EventBus, Priority
from uno.daemon.file_watcher import FileWatcher


def test_scan_once_requires_stable_size_and_ignores_temp_and_hidden_files(tmp_path):
    (tmp_path / "scarico.crdownload").write_bytes(b"123")
    (tmp_path / ".nascosto").write_bytes(b"123")
    (tmp_path / "vuoto.txt").write_bytes(b"")
    report = tmp_path / "report.pdf"
    report.write_bytes(b"abc")

    watcher = FileWatcher(bus=None, watched_dirs=[str(tmp_path)], min_bytes=1)
    dirs = [str(tmp_path)]

    # 1o scan: registra solo la dimensione iniziale -> nessun annuncio.
    assert watcher._scan_once(dirs) == []

    # Se cambia dimensione, aggiorna la dimensione ma non annuncia ancora.
    report.write_bytes(b"abcdef")
    assert watcher._scan_once(dirs) == []

    # 2o scan con stessa dimensione > 0 -> annuncia una volta sola.
    ready = watcher._scan_once(dirs)
    assert len(ready) == 1
    assert ready[0][0] == f"file:{report}"
    assert "report.pdf" in ready[0][1]

    # Scan successivo: gia' annunciato -> deduplicato.
    assert watcher._scan_once(dirs) == []


async def test_file_watcher_run_ignores_preexisting_files_and_emits_new_ones(tmp_path):
    preexisting = tmp_path / "vecchio.zip"
    preexisting.write_bytes(b"old")

    bus = EventBus(asyncio.get_running_loop())
    watcher = FileWatcher(bus=bus, watched_dirs=[str(tmp_path)], poll_seconds=0.02, min_bytes=1)
    stop = asyncio.Event()
    task = asyncio.create_task(watcher.run(stop))

    try:
        # Lascia girare almeno un ciclo di polling sul file preesistente.
        await asyncio.sleep(0.06)
        assert bus.qsize() == 0

        # Aggiunge un nuovo file stabile dopo l'avvio.
        nuovo = tmp_path / "nuovo.pdf"
        nuovo.write_bytes(b"contenuto")

        ev = await asyncio.wait_for(bus.get(), timeout=1.0)
        assert ev.kind == "proactive_notice"
        assert ev.priority == Priority.PROACTIVE_INFO
        assert ev.source == "file_watcher"
        assert "nuovo.pdf" in ev.payload["text"]
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=1.0)
