"""Entry point UNO 3.0: avvia core asyncio (uno-core), audio e UI Tkinter su main thread."""
import os
import subprocess

from pynput import keyboard

from . import config
from .agent.worker import worker
from .audio import earcon, tts, vad
from .core import state
from .core.events import Priority
from .core.orchestrator import Orchestrator
from .llm import apprendimento, live
from .logging_setup import logger
from .tools import browser_cdp, tools, ui_control
from .ui.overlay_win32 import abilita_dpi_awareness
from .ui.status_ui import StatusUI


def _gia_avviato():
    """True se un altro UNO e' gia' acceso (mutex di Windows)."""
    import ctypes
    k32 = ctypes.windll.kernel32
    main._mutex = k32.CreateMutexW(None, False, "Local\\UNO_2.0")
    return k32.GetLastError() == 183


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
    })
    listener.start()

    abilita_dpi_awareness()
    ui_app = StatusUI(on_quit=orch.stop)
    state.ui_app = ui_app

    orch.add_shutdown_hook(apprendimento.flush_sincrono)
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


if __name__ == "__main__":
    main()
