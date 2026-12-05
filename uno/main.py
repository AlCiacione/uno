"""Entry point UNO 3.0: avvia core asyncio (uno-core), audio e UI Tkinter su main thread."""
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
from .ui.status_ui import StatusUI


def _gia_avviato():
    """True se un altro UNO e' gia' acceso (mutex di Windows)."""
    import ctypes
    k32 = ctypes.windll.kernel32
    main._mutex = k32.CreateMutexW(None, False, "Local\\UNO_2.0")
    return k32.GetLastError() == 183


def main():
    """Avvia audio, TTS, orchestratore uno-core e UI Tkinter (main thread)."""
    if _gia_avviato():
        logger.warning("UNO e' gia' acceso: questa seconda istanza si chiude")
        return

    vad.start_audio_stream()
    tts.start_worker()

    # Nota UNO 3.0: nessuna chiamata a live.prepara() all'avvio (0 token a riposo).
    orch = Orchestrator()
    state.event_bus = orch.bus
    orch.start()
    tools.carica_promemoria()

    earcon.play("avvio")
    listener = keyboard.GlobalHotKeys({
        config.HOTKEY_PRIMARY: lambda: orch.bus.emit_threadsafe(
            Priority.USER_VOICE, "hotkey_toggle", source="hotkey"
        ),
        config.HOTKEY_SECONDARY: lambda: orch.bus.emit_threadsafe(
            Priority.USER_VOICE, "hotkey_toggle", source="hotkey"
        ),
    })
    listener.start()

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
    orch.add_shutdown_hook(ui_app.request_quit)

    ui_app.run()
    orch.join(timeout=8.0)


if __name__ == "__main__":
    main()
