"""Entry point: avvia audio e UI di stato, orchestra il ciclo ascolto -> LLM -> sintesi vocale."""
import threading
import time

from pynput import keyboard

from . import config, server
from .audio import earcon, tts, vad
from .audio.pcm import to_pcm16
from .audio.whisper import transcribe_audio
from .core import state
from .llm import live
from .llm.groq_client import query_llm_stream
from .logging_setup import logger
from .ui.status_ui import StatusUI


def _log_latency():
    """Una riga per ciclo: tempi misurati dalla fine del parlato dell'utente."""
    t = state.timing

    def rel(key):
        """Tempo trascorso da 'fine_parlato' a `key`, o 'n/d' se non misurato."""
        return f"{t[key] - t['fine_parlato']:.2f}s" if key in t else "n/d"

    logger.info(f"LATENZA stt={rel('stt')} primo_chunk_llm={rel('primo_chunk_llm')} "
                f"primo_audio={rel('primo_audio')} "
                f"attesa_sintesi_max={t.get('attesa_sintesi_max', 0.0):.2f}s")


# --- Ciclo di interazione ---------------------------------------------------
def run_interaction_cycle():
    """earcon -> ascolto (VAD) -> trascrizione -> risposta LLM in streaming verso il TTS."""
    state.stop_event.clear()
    tts.drain_pending()

    with state.processing_lock:
        state.timing.clear()
        speech_enqueued = False
        try:
            earcon.play("ascolto")
            # ponytail: il microfono potrebbe captare l'inizio del suono; se il VAD scatta
            # a vuoto, ritardare l'ascolto di ~100 ms
            state.set_status(config.UI_COLOR_LISTEN)
            if live.disponibile():
                live.prepara()  # apre la sessione Live mentre l'utente parla, se era caduta
            else:
                tts.prewarm()  # scalda DNS/TLS verso Edge mentre l'utente parla
            audio_array = vad.record_with_vad()
            state.timing["fine_parlato"] = time.perf_counter()

            if state.stop_event.is_set() or len(audio_array) < config.SAMPLE_RATE * 0.3:
                return

            state.set_status(config.UI_COLOR_THINK)
            if live.disponibile():
                try:
                    eventi = live.avvia(audio16=to_pcm16(audio_array))
                    state.timing["stt"] = state.timing["primo_chunk_llm"] = time.perf_counter()
                    state.set_status(config.UI_COLOR_SPEAK)
                    state.tts_queue.put(("live", tts.Flusso(live.solo_audio(eventi)), None))
                    speech_enqueued = True
                    return
                except live.LiveGiu:
                    pass  # si rifa' il turno col motore classico, qui sotto
            user_text = transcribe_audio(audio_array)
            if not user_text or state.stop_event.is_set():
                return
            state.timing["stt"] = time.perf_counter()

            for sentence in query_llm_stream(user_text):
                state.timing.setdefault("primo_chunk_llm", time.perf_counter())
                if state.stop_event.is_set():
                    break
                tts.say(sentence)
                speech_enqueued = True

        except Exception as e:
            state.set_status(config.UI_COLOR_ERROR)
            logger.error(f"Ciclo fallito: {e}")
        finally:
            if speech_enqueued:
                # Sentinella di flush: (None, None, evento) dice al worker TTS
                # "hai finito la coda, sveglia chi aspetta" senza fermare il thread.
                flush_done = threading.Event()
                try:
                    state.tts_queue.put((None, None, flush_done), timeout=2.0)
                    if not state.stop_event.is_set():
                        flush_done.wait(timeout=60.0)
                except Exception:
                    pass
            if "stt" in state.timing:
                _log_latency()


# --- Barge-in ----------------------------------------------------------------
def _barge_in_restart():
    """Riavvia il ciclo dopo un'interruzione (barge-in). Il lock non bloccante evita
    che due hotkey ravvicinati schedulino due riavvii concorrenti; l'attesa
    su processing_lock aspetta che il ciclo interrotto rilasci davvero prima
    di ripartire."""
    if not state.restart_lock.acquire(blocking=False):
        return
    try:
        with state.processing_lock:
            pass
        run_interaction_cycle()
    finally:
        state.restart_lock.release()


# --- Hotkey e avvio ------------------------------------------------------------
def on_hotkey_trigger():
    """Callback hotkey: se un ciclo e' in corso lo interrompe (barge-in),
    altrimenti ne avvia uno nuovo. Sempre in thread separato: l'hotkey
    listener non deve mai bloccarsi."""
    if state.processing_lock.locked():
        state.stop_event.set()
        tts.drain_pending()
        earcon.play("barge")
        threading.Thread(target=_barge_in_restart, daemon=True).start()
    else:
        threading.Thread(target=run_interaction_cycle, daemon=True).start()


def start_background_listeners():
    """Avvia il listener globale degli hotkey (thread separato, blocca su join)."""
    earcon.play("avvio")
    with keyboard.GlobalHotKeys({config.HOTKEY_PRIMARY: on_hotkey_trigger,
                                  config.HOTKEY_SECONDARY: on_hotkey_trigger}) as listener:
        listener.join()


def _gia_avviato():
    """True se un altro UNO e' gia' acceso (mutex di Windows): due istanze
    rispondono entrambe a F8, con due voci sovrapposte."""
    import ctypes
    k32 = ctypes.windll.kernel32
    main._mutex = k32.CreateMutexW(None, False, "Local\\UNO_2.0")  # resta aperto finche' vive il processo
    return k32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def main():
    """Avvia audio, TTS e UI di stato, poi l'hotkey listener in background;
    il main thread resta sul mainloop Tkinter (deve girare sul thread principale)."""
    if _gia_avviato():
        logger.warning("UNO e' gia' acceso: questa seconda istanza si chiude")
        return
    vad.start_audio_stream()
    tts.start_worker()
    server.avvia()
    live.prepara()
    state.ui_app = StatusUI()
    threading.Thread(target=start_background_listeners, daemon=True).start()
    state.ui_app.run()


if __name__ == "__main__":
    main()
