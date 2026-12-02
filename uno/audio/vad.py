"""Cattura microfono e segmentazione del parlato con VAD Silero: un unico
InputStream condiviso, con pre-buffer per non perdere l'attacco della frase."""
import os
import queue
import threading
import time
from collections import deque

import numpy as np
import onnxruntime as ort
import sounddevice as sd

from .. import config
from ..core import state

# --- Silero VAD v5 su ONNX Runtime ------------------------------------------
# Stesso modello della versione torch (silero_vad.onnx, licenza MIT), senza
# torch: avvio ~0,2 s invece di ~3,7 s e ~0,10 ms per blocco invece di ~0,17
# (misurato il 26/10/2026). Il modello vuole in ingresso gli ultimi 64 campioni
# del blocco precedente (contesto) piu' lo stato ricorrente: li portiamo noi.
_VAD_CONTEXT = 64
_opts = ort.SessionOptions()
_opts.intra_op_num_threads = _opts.inter_op_num_threads = 1
_vad = ort.InferenceSession(os.path.join(os.path.dirname(__file__), "silero_vad.onnx"),
                            _opts, providers=["CPUExecutionProvider"])
_vad_sr = np.array(config.SAMPLE_RATE, dtype=np.int64)
_vad_state = _vad_ctx = None


def _vad_reset():
    """Azzera stato ricorrente e contesto: da chiamare a inizio registrazione."""
    global _vad_state, _vad_ctx
    _vad_state = np.zeros((2, 1, 128), dtype=np.float32)
    _vad_ctx = np.zeros((1, _VAD_CONTEXT), dtype=np.float32)


def _vad_score(chunk):
    """Probabilita' di parlato (0-1) di un blocco da 512 campioni float32."""
    global _vad_state, _vad_ctx
    x = np.concatenate([_vad_ctx, chunk.reshape(1, -1)], axis=1)
    out, _vad_state = _vad.run(None, {"input": x, "state": _vad_state, "sr": _vad_sr})
    _vad_ctx = x[:, -_VAD_CONTEXT:]
    return float(out[0, 0])


_vad_reset()

_input_stream = None
# ponytail: il callback accoda solo mentre si registra, altrimenti a riposo
# audio_queue cresce senza limite (~64 KB/s). Gate esplicito, niente maxsize.
_capturing = threading.Event()


def _audio_callback(indata, frames, time_info, status):
    """Callback di sounddevice (thread audio dedicato): aggiorna sempre il
    livello per la UI, ma accoda i campioni solo mentre si registra."""
    state.mic_level = float(np.sqrt(np.mean(indata * indata)))  # pallino pulsante
    if _capturing.is_set() and not state.stop_event.is_set():
        state.audio_queue.put(indata.copy())


def start_audio_stream():
    """Apre l'InputStream una volta sola per l'intero programma."""
    global _input_stream
    if _input_stream is not None:
        return
    _input_stream = sd.InputStream(samplerate=config.SAMPLE_RATE, channels=1, dtype='float32',
                                    blocksize=512, callback=_audio_callback)
    _input_stream.start()


def stop_audio_stream():
    """Ferma e chiude l'InputStream in modo sicuro allo shutdown."""
    global _input_stream
    _capturing.clear()
    stream = _input_stream
    _input_stream = None
    if stream is not None:
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass


def record_with_vad(silence_duration=config.VAD_SILENCE_DURATION,
                     max_wait_seconds=config.RECORD_MAX_WAIT_SECONDS):
    """Registra fino a 'silence_duration' di silenzio dopo l'inizio parola,
    oppure fino a 'max_wait_seconds' se non parte mai. Ritorna il parlato
    (float32 mono), tagliando via il silenzio finale accodato."""
    _vad_reset()
    recorded_frames, pre_buffer, is_speaking, silence_chunks = [], deque(maxlen=5), False, 0
    chunks_for_silence = int((config.SAMPLE_RATE / 512) * silence_duration)
    start_time = time.time()

    # Scarta eventuali campioni residui accumulati prima di questa chiamata.
    while not state.audio_queue.empty():
        try:
            state.audio_queue.get_nowait()
        except queue.Empty:
            break

    _capturing.set()
    while not state.stop_event.is_set():
        if not is_speaking and (time.time() - start_time) > max_wait_seconds:
            break
        try:
            chunk = state.audio_queue.get(timeout=3.0)
        except queue.Empty:
            break
        score = _vad_score(chunk)
        if score > config.VAD_CONFIDENCE_THRESHOLD:
            if not is_speaking:
                is_speaking = True
                recorded_frames.extend(pre_buffer)
                pre_buffer.clear()
            silence_chunks = 0
            recorded_frames.append(chunk)
        else:
            if is_speaking:
                silence_chunks += 1
                recorded_frames.append(chunk)
                if silence_chunks > chunks_for_silence:
                    if chunks_for_silence > 0:
                        recorded_frames = recorded_frames[:-chunks_for_silence]
                    break
            else:
                pre_buffer.append(chunk)
    _capturing.clear()

    if recorded_frames:
        return np.concatenate(recorded_frames, axis=0).flatten()
    return np.array([], dtype=np.float32)
