"""Entry point UNO 3.0: avvia core asyncio (uno-core), audio e UI Tkinter su main thread."""
import ctypes
import os
import subprocess
import sys
import threading
import time

from pynput import keyboard

from . import config
from .agent.worker import worker
from .audio import earcon, tts, vad
from .core import state
from .core.events import Priority
from .core.orchestrator import Orchestrator, richiedi_arresto_emergenza
from .llm import apprendimento, live
from .logging_setup import logger
from .tools import browser_cdp, tools, ui_control
from .ui.overlay_win32 import abilita_dpi_awareness
from .ui.status_ui import StatusUI


def _gia_avviato():
    """True se un altro UNO e' gia' acceso (mutex di Windows)."""
    k32 = ctypes.windll.kernel32
    main._mutex = k32.CreateMutexW(None, False, "Local\\UNO_2.0")
    return k32.GetLastError() == 183


def rilascia_mutex() -> None:
    """Chiude l'handle del mutex singleton prima del riavvio/uscita su Windows."""
    handle = getattr(main, "_mutex", None)
    main._mutex = None
    if handle:
        try:
            ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass


def installa_excepthook() -> None:
    """Registra sys.excepthook e threading.excepthook nei log (F85)."""
    def _sys_hook(exc_type, exc_val, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_val, exc_tb)
            return
        logger.error("Eccezione non gestita (main)", exc_info=(exc_type, exc_val, exc_tb))

    def _thr_hook(args):
        if issubclass(args.exc_type, SystemExit):
            return
        nome = getattr(args.thread, "name", "thread")
        logger.error(
            f"Eccezione non gestita nel thread {nome}",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _sys_hook
    threading.excepthook = _thr_hook


def riavvia_processo(repo_root: str | None = None):
    """Riavvia UNO in sicurezza su Windows: rilascia mutex e usa Popen (mai os.execv)."""
    rilascia_mutex()
    cwd = repo_root or os.path.dirname(config.BASE_DIR)
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return subprocess.Popen(
        [sys.executable, "-m", "uno.main"],
        cwd=cwd,
        close_fds=True,
        creationflags=flags,
    )


def _avvia_watchdog(
    orch,
    ui_app,
    on_restart,
    *,
    timeout_s: float = config.WATCHDOG_TIMEOUT_SECONDS,
    check_interval: float = 5.0,
) -> threading.Event:
    """Sorveglia il battito di _maintenance_loop; riavvia se bloccato oltre `timeout_s`."""
    stop_ev = threading.Event()

    def _loop():
        while not stop_ev.wait(check_interval):
            quit_ev = getattr(ui_app, "_quit_requested", None)
            if quit_ev is not None and quit_ev.is_set():
                break
            hb = getattr(orch, "last_heartbeat", None)
            if hb is None:
                continue
            ritardo = time.monotonic() - hb
            if ritardo > timeout_s:
                logger.error(f"[WATCHDOG] cuore uno-core fermo da {ritardo:.1f}s: riavvio UNO")
                stop_ev.set()
                on_restart()
                break

    threading.Thread(target=_loop, daemon=True, name="uno-watchdog").start()
    return stop_ev


def _log_avvio():
    """Riga di contesto all'avvio: commit, dispositivi audio, modello e funzioni attive."""
    try:
        repo = os.path.dirname(config.BASE_DIR)
        r = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=repo, capture_output=True, text=True, timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        rev = r.stdout.strip() if r.returncode == 0 else "n/d"
    except Exception:
        rev = "n/d"
    in_dev = out_dev = "n/d"
    try:
        import sounddevice as sd
        d_in, d_out = sd.default.device
        devs = sd.query_devices()
        if isinstance(d_in, int) and 0 <= d_in < len(devs):
            in_dev = f"{devs[d_in]['name']}@{int(devs[d_in]['default_samplerate'])}"
        if isinstance(d_out, int) and 0 <= d_out < len(devs):
            out_dev = f"{devs[d_out]['name']}@{int(devs[d_out]['default_samplerate'])}"
    except Exception:
        pass
    logger.info(
        f"[AVVIO] rev={rev} live={config.LIVE_MODEL} aec={config.AEC_ENABLED} "
        f"ww={config.WAKEWORD_ENABLED} in={in_dev!r} out={out_dev!r}"
    )


def main():
    """Avvia audio, TTS, orchestratore uno-core e UI Tkinter (main thread)."""
    installa_excepthook()
    if _gia_avviato():
        logger.warning("UNO e' gia' acceso: questa seconda istanza si chiude")
        return

    _log_avvio()
    mic_ok = vad.start_audio_stream()
    out_ok = tts.start_worker()

    # Nota UNO 3.0: nessuna chiamata a live.prepara() all'avvio (0 token a riposo).
    orch = Orchestrator()
    state.event_bus = orch.bus
    orch.start()
    tools.carica_promemoria()

    if out_ok:
        earcon.play("avvio")
    if not mic_ok:
        tts.say("Non trovo il microfono, riprovo.")
    listener = keyboard.GlobalHotKeys({
        config.HOTKEY_PRIMARY: lambda: orch.bus.emit_threadsafe(
            Priority.USER_VOICE, "hotkey_toggle", source="hotkey"
        ),
        config.HOTKEY_SECONDARY: lambda: orch.bus.emit_threadsafe(
            Priority.USER_VOICE, "hotkey_toggle", source="hotkey"
        ),
        config.HOTKEY_MIC_TOGGLE: lambda: orch.bus.emit_threadsafe(
            Priority.USER_VOICE, "mic_toggle", source="hotkey"
        ),
        config.HOTKEY_EMERGENCY_STOP: lambda: richiedi_arresto_emergenza(orch.bus),
    })
    listener.start()

    abilita_dpi_awareness()
    ui_app = StatusUI(on_quit=orch.stop)
    state.ui_app = ui_app
    restart_req = threading.Event()

    def _richiedi_riavvio():
        restart_req.set()
        orch.stop()

    ui_app._on_restart = _richiedi_riavvio
    wd_stop = _avvia_watchdog(orch, ui_app, _richiedi_riavvio)

    orch.add_shutdown_hook(apprendimento.flush_sincrono)
    orch.add_shutdown_hook(wd_stop.set)
    orch.add_shutdown_hook(listener.stop)
    orch.add_shutdown_hook(worker.shutdown)
    orch.add_shutdown_hook(ui_control.shutdown)
    orch.add_shutdown_hook(browser_cdp.close_browser)
    orch.add_shutdown_hook(live.chiudi)
    orch.add_shutdown_hook(vad.stop_audio_stream)
    orch.add_shutdown_hook(tts.drain_pending)
    orch.add_shutdown_hook(tts.stop_worker)
    if hasattr(ui_app, "stop_tray"):
        orch.add_shutdown_hook(ui_app.stop_tray)
    orch.add_shutdown_hook(ui_app.request_quit)

    ui_app.run()
    orch.join(timeout=8.0)
    if restart_req.is_set():
        riavvia_processo()
    else:
        rilascia_mutex()


if __name__ == "__main__":
    main()
