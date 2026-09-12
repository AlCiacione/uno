import queue
import threading

import numpy as np
import sounddevice as sd

from .. import config
from ..core import state
from ..logging_setup import logger
from kokoro import KPipeline

kokoro_pipeline = KPipeline(repo_id=config.KOKORO_REPO_ID,
                            lang_code=config.KOKORO_LANG_CODE)


def _apply_spaceship_effect(audio, sample_rate, carrier_freq, mod_depth, delay_ms, decay):
    if len(audio) == 0:
        return audio
    data = audio.astype(np.float32) / 32768.0
    t = np.arange(len(data)) / sample_rate
    # Compressione morbida e modulazione minima per un timbro metallico,
    # mantenendo intelligibilita e naturalezza della voce.
    peak = np.max(np.abs(data))
    if peak > 0.0:
        data = np.tanh(data * 1.35) / np.tanh(1.35)
    data = data * ((1.0 - mod_depth) + mod_depth * np.sin(2.0 * np.pi * carrier_freq * t))
    delay_samples = int((delay_ms / 1000.0) * sample_rate)
    if delay_samples < len(data):
        delayed = np.zeros_like(data)
        delayed[delay_samples:] = data[:-delay_samples]
        data = data + (delayed * decay)
    max_val = np.max(np.abs(data))
    if max_val > 1.0:
        data = data / max_val
    return (data * 32767.0).astype(np.int16)


def _synthesize(text):
    for _, _, audio in kokoro_pipeline(text, voice=config.KOKORO_VOICE,
                                       speed=config.KOKORO_SPEED):
        if audio is None:
            continue
        if hasattr(audio, "numpy"):
            audio = audio.numpy()
        if len(audio) == 0:
            continue
        pcm = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
        yield _apply_spaceship_effect(pcm, config.KOKORO_SAMPLE_RATE, config.DSP_CARRIER_FREQ,
                                       config.DSP_MOD_DEPTH, config.DSP_DELAY_MS, config.DSP_DECAY)


def speak_blocking(text):
    """Accoda una frase e ATTENDE che sia pronunciata (usato dalle conferme vocali)."""
    done = threading.Event()
    try:
        state.tts_queue.put((text, done), timeout=5.0)
        done.wait(timeout=60.0)
    except Exception as e:
        logger.error(f"Errore riproduzione conferma vocale: {e}", exc_info=True)


def drain_pending():
    """Scarta il TTS non ancora pronunciato (es. dopo un barge-in)."""
    while True:
        try:
            _text, done = state.tts_queue.get_nowait()
        except queue.Empty:
            return
        if done is not None:
            done.set()


def _worker():
    try:
        stream = sd.OutputStream(samplerate=config.KOKORO_SAMPLE_RATE, channels=1, dtype='int16')
        stream.start()
    except Exception as e:
        logger.error(f"Errore apertura stream TTS: {e}")
        return
    try:
        while not state.shutdown_event.is_set():
            try:
                text, done = state.tts_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if text is None:
                if done is not None:
                    done.set()
                continue
            if state.stop_event.is_set():
                if done is not None:
                    done.set()
                continue
            try:
                for chunk in _synthesize(text):
                    if state.stop_event.is_set():
                        break
                    stream.write(chunk)
            except Exception as e:
                logger.error(f"Errore TTS: {e}")
            finally:
                if done is not None:
                    done.set()
    finally:
        try:
            stream.close()
        except Exception:
            pass


def start_worker():
    """Avvia il worker TTS persistente (una sola volta, da main())."""
    threading.Thread(target=_worker, daemon=True).start()
