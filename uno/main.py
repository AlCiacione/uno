from . import boot  # noqa: F401  -- deve restare il primo import (setup DLL CUDA Windows)

import threading
import winsound

from pynput import keyboard

from . import config
from .audio import tts, vad
from .audio.whisper import transcribe_audio
from .core import state
from .llm.groq_client import query_llm_stream
from .logging_setup import logger
from .ui.status_ui import StatusUI

ui_app = None


def run_interaction_cycle(is_auto=False):
    """beep -> ascolto (VAD) -> trascrizione -> risposta LLM in streaming verso il TTS."""
    state.stop_event.clear()
    tts.drain_pending()

    with state.processing_lock:
        speech_enqueued = False
        try:
            winsound.Beep(800, 100) if is_auto else winsound.Beep(1200, 150)
            state.set_status(config.UI_COLOR_LISTEN)
            tts.prewarm()  # scalda DNS/TLS verso Edge mentre l'utente parla
            audio_array = vad.record_with_vad()

            if state.stop_event.is_set() or len(audio_array) < config.SAMPLE_RATE * 0.3:
                return

            state.set_status(config.UI_COLOR_THINK)
            user_text = transcribe_audio(audio_array)
            if not user_text or state.stop_event.is_set():
                return

            for sentence in query_llm_stream(user_text):
                if state.stop_event.is_set():
                    break
                state.tts_queue.put((sentence, None))
                speech_enqueued = True

        except Exception as e:
            state.set_status(config.UI_COLOR_ERROR)
            logger.error(f"Ciclo fallito: {e}")
        finally:
            if speech_enqueued:
                flush_done = threading.Event()
                try:
                    state.tts_queue.put((None, flush_done), timeout=2.0)
                    if not state.stop_event.is_set():
                        flush_done.wait(timeout=60.0)
                except Exception:
                    pass


def _barge_in_restart():
    with state.restart_mutex:
        if state.restart_scheduled:
            return
        state.restart_scheduled = True
    try:
        with state.processing_lock:
            pass
        run_interaction_cycle()
    finally:
        with state.restart_mutex:
            state.restart_scheduled = False


def on_hotkey_trigger():
    if state.processing_lock.locked():
        state.stop_event.set()
        tts.drain_pending()
        winsound.Beep(300, 150)
        threading.Thread(target=_barge_in_restart, daemon=True).start()
    else:
        threading.Thread(target=run_interaction_cycle, daemon=True).start()


def start_background_listeners():
    winsound.Beep(1000, 100)
    winsound.Beep(1500, 150)
    with keyboard.GlobalHotKeys({config.HOTKEY_PRIMARY: on_hotkey_trigger,
                                  config.HOTKEY_SECONDARY: on_hotkey_trigger}) as listener:
        listener.join()


def main():
    global ui_app
    vad.start_audio_stream()
    tts.start_worker()
    ui_app = StatusUI()
    state.ui_app = ui_app
    threading.Thread(target=start_background_listeners, daemon=True).start()
    ui_app.run()


if __name__ == "__main__":
    main()
