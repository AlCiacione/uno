import asyncio
import queue
import threading

import aiohttp
import edge_tts
import miniaudio
import numpy as np
import sounddevice as sd

from .. import config
from ..core import state
from ..logging_setup import logger
from .pcm import to_pcm16

# --- Event loop dedicato per le chiamate async a Edge --------------------
# Il worker TTS e' un thread sincrono (coda + sounddevice); le chiamate di
# rete a Edge girano su questo loop separato e il worker ne attende il
# risultato. Un connector aiohttp condiviso tiene calda DNS/TLS tra le
# richieste, cosi' la prima frase non paga l'intero handshake (pre-warm).
_loop = asyncio.new_event_loop()
_connector = None


def _run_loop():
    asyncio.set_event_loop(_loop)
    _loop.run_forever()


threading.Thread(target=_run_loop, daemon=True).start()


async def _synth_coro(text):
    global _connector
    if _connector is None or _connector.closed:
        _connector = aiohttp.TCPConnector(limit=4, ttl_dns_cache=300, keepalive_timeout=30)
    comm = edge_tts.Communicate(text, config.EDGE_VOICE, rate=config.EDGE_RATE,
                                connector=_connector,
                                connect_timeout=config.EDGE_CONNECT_TIMEOUT,
                                receive_timeout=config.EDGE_RECEIVE_TIMEOUT)
    buf = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            buf += chunk["data"]
    return bytes(buf)


def _synth_mp3(text):
    """Sintetizza l'intera frase e restituisce i byte MP3 (bloccante)."""
    return asyncio.run_coroutine_threadsafe(_synth_coro(text), _loop).result()


def prewarm():
    """Fire-and-forget: apre in anticipo DNS/TLS/connessione all'inizio del
    ciclo, mentre l'utente parla, cosi' la prima frase trova la rotta gia' calda."""
    fut = asyncio.run_coroutine_threadsafe(_synth_coro("."), _loop)
    fut.add_done_callback(_log_prewarm_error)


def _log_prewarm_error(fut):
    exc = fut.exception()
    if exc:
        logger.debug(f"Prewarm TTS fallito: {exc}")


def _apply_spaceship_effect(audio, sample_rate, carrier_freq, mod_depth, delay_ms, decay):
    if len(audio) == 0:
        return audio
    data = audio.astype(np.float32) / 32768.0
    t = np.arange(len(data)) / sample_rate
    # Compressione morbida e modulazione minima per un timbro metallico,
    # mantenendo intelligibilita e naturalezza della voce.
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
    return to_pcm16(data)


def _synthesize(text):
    mp3 = _synth_mp3(text)
    if not mp3:
        return
    decoded = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16,
                               nchannels=1, sample_rate=config.EDGE_SAMPLE_RATE)
    pcm = np.array(decoded.samples, dtype=np.int16)
    if len(pcm) == 0:
        return
    yield _apply_spaceship_effect(pcm, config.EDGE_SAMPLE_RATE, config.DSP_CARRIER_FREQ,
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
        stream = sd.OutputStream(samplerate=config.EDGE_SAMPLE_RATE, channels=1, dtype='int16')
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
                    # Scrittura a blocchi da 0.1 s: rende il barge-in reattivo
                    # anche a meta' frase (stream.write blocca tutto il buffer).
                    block = config.EDGE_SAMPLE_RATE // 10
                    for i in range(0, len(chunk), block):
                        if state.stop_event.is_set():
                            break
                        stream.write(chunk[i:i + block])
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
