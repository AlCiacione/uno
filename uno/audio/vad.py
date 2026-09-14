"""Cattura microfono e segmentazione del parlato con VAD Silero: un unico
InputStream condiviso, con pre-buffer per non perdere l'attacco della frase."""
import os
import queue
import threading
import time
from collections import deque

import numpy as np
import sounddevice as sd
import torch

from .. import config
from ..core import state

torch.set_num_threads(min(2, os.cpu_count() or 1))
vad_model, _ = torch.hub.load('snakers4/silero-vad', model='silero_vad',
                               force_reload=False, trust_repo=True)
vad_model.eval()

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


def record_with_vad(silence_duration=config.VAD_SILENCE_DURATION,
                     max_wait_seconds=config.RECORD_MAX_WAIT_SECONDS):
    """Registra fino a 'silence_duration' di silenzio dopo l'inizio parola,
    oppure fino a 'max_wait_seconds' se non parte mai. Ritorna il parlato
    (float32 mono), tagliando via il silenzio finale accodato."""
    vad_model.reset_states()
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
        score = vad_model(torch.from_numpy(chunk.squeeze()).unsqueeze(0), config.SAMPLE_RATE).item()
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
