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
def run_interaction_cycle(bip=True):
    """earcon -> ascolto (VAD) -> trascrizione -> risposta LLM in streaming verso il TTS.
    True se Giacomo ha parlato, False se l'ascolto e' finito a vuoto."""
    state.stop_event.clear()
    tts.drain_pending()

    with state.processing_lock:
        state.timing.clear()
        speech_enqueued = False
        try:
            if bip:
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
                return False

            state.set_status(config.UI_COLOR_THINK)
            if live.disponibile():
                try:
                    eventi = live.avvia(audio16=to_pcm16(audio_array))
                    state.timing["stt"] = state.timing["primo_chunk_llm"] = time.perf_counter()
                    state.set_status(config.UI_COLOR_SPEAK)
                    state.tts_queue.put(("live", tts.Flusso(live.solo_audio(eventi)), None))
                    speech_enqueued = True
                    return True
                except live.LiveGiu:
                    pass  # si rifa' il turno col motore classico, qui sotto
            user_text = transcribe_audio(audio_array)
            if not user_text or state.stop_event.is_set():
                return True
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
    return True


# --- Conversazione fluida (F8 la accende e la spegne) ---------------------------
_conversazione = threading.Event()
_generazione = [0]  # ogni accensione ha il suo numero: un ciclo vecchio non riparte


def _conversa(gen):
    """Un ciclo dopo l'altro finche' la conversazione e' accesa: finita la risposta Uno
    riascolta da solo. Dopo CONVERSAZIONE_SILENZIO secondi senza parole si spegne."""
    zitto_da, bip = time.monotonic(), True
    while _conversazione.is_set() and gen == _generazione[0]:
        bip = run_interaction_cycle(bip)  # bip solo dopo una risposta, non a ogni ascolto a vuoto
        if bip:
            zitto_da = time.monotonic()
        elif time.monotonic() - zitto_da > config.CONVERSAZIONE_SILENZIO and gen == _generazione[0]:
            _conversazione.clear()
            earcon.play("barge")
            state.set_status(config.UI_COLOR_IDLE)


# --- Hotkey e avvio ------------------------------------------------------------
def on_hotkey_trigger():
    """F8: accende la conversazione fluida (microfono aperto, Uno riascolta dopo ogni
    risposta) o la spegne, interrompendo anche la risposta in corso. Sempre in
    thread separato: l'hotkey listener non deve mai bloccarsi."""
    if _conversazione.is_set():
        _conversazione.clear()
        state.stop_event.set()
        tts.drain_pending()
        earcon.play("barge")
        state.set_status(config.UI_COLOR_IDLE)
    else:
        _generazione[0] += 1
        _conversazione.set()
        threading.Thread(target=_conversa, args=(_generazione[0],), daemon=True).start()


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
