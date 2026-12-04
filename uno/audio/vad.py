"""Cattura microfono 10 ms -> WebRTC AEC -> Silero VAD / Barge-In / Wake-Word / Streaming."""
from collections import deque
import os
import queue
import threading
import time

import numpy as np
import onnxruntime as ort
import sounddevice as sd

from .. import config
from ..core import state
from ..core.events import Priority
from ..logging_setup import logger
from . import tts
from .aec import aec
from .wakeword import WakeWordDetector

# --- Silero VAD v5 su ONNX Runtime ------------------------------------------
_VAD_CONTEXT = 64
_opts = ort.SessionOptions()
_opts.intra_op_num_threads = _opts.inter_op_num_threads = 1
_vad = ort.InferenceSession(
    os.path.join(os.path.dirname(__file__), "silero_vad.onnx"),
    _opts,
    providers=["CPUExecutionProvider"],
)
_vad_sr = np.array(config.SAMPLE_RATE, dtype=np.int64)
_vad_state = np.zeros((2, 1, 128), dtype=np.float32)
_vad_ctx = np.zeros((1, _VAD_CONTEXT), dtype=np.float32)

# Stato Silero VAD separato per il monitoraggio barge-in durante SPEAKING.
_barge_state = np.zeros((2, 1, 128), dtype=np.float32)
_barge_ctx = np.zeros((1, _VAD_CONTEXT), dtype=np.float32)
_barge_buf = np.zeros(0, dtype=np.float32)
_barge_hits = 0

_cap_buf = np.zeros(0, dtype=np.float32)
_prebuffer = deque(maxlen=max(1, config.BARGE_IN_PREBUFFER_MS // 10))
_wakeword: WakeWordDetector | None = None

_input_stream = None
_capturing = threading.Event()
_raw_audio_queue: queue.Queue = queue.Queue(maxsize=64)
_proc_stop = threading.Event()
_proc_thread: threading.Thread | None = None


def _vad_reset():
    """Azzera stato ricorrente e contesto della registrazione principale."""
    global _vad_state, _vad_ctx
    _vad_state = np.zeros((2, 1, 128), dtype=np.float32)
    _vad_ctx = np.zeros((1, _VAD_CONTEXT), dtype=np.float32)


def _barge_reset():
    """Azzera stato del rilevatore barge-in post-AEC."""
    global _barge_state, _barge_ctx, _barge_buf, _barge_hits
    _barge_state = np.zeros((2, 1, 128), dtype=np.float32)
    _barge_ctx = np.zeros((1, _VAD_CONTEXT), dtype=np.float32)
    _barge_buf = np.zeros(0, dtype=np.float32)
    _barge_hits = 0


def _vad_score(chunk):
    """Probabilita' di parlato (0-1) di un blocco da 512 campioni float32."""
    global _vad_state, _vad_ctx
    x = np.concatenate([_vad_ctx, chunk.reshape(1, -1)], axis=1)
    out, _vad_state = _vad.run(None, {"input": x, "state": _vad_state, "sr": _vad_sr})
    _vad_ctx = x[:, -_VAD_CONTEXT:]
    return float(out[0, 0])


def _barge_vad_score(chunk):
    """Probabilita' di parlato (0-1) dedicata al barge-in durante SPEAKING."""
    global _barge_state, _barge_ctx
    x = np.concatenate([_barge_ctx, chunk.reshape(1, -1)], axis=1)
    out, _barge_state = _vad.run(None, {"input": x, "state": _barge_state, "sr": _vad_sr})
    _barge_ctx = x[:, -_VAD_CONTEXT:]
    return float(out[0, 0])


def get_wakeword_detector() -> WakeWordDetector | None:
    global _wakeword
    if _wakeword is None and config.WAKEWORD_ENABLED:
        _wakeword = WakeWordDetector()
    return _wakeword


def process_input_frame(raw_160_int16: np.ndarray, adc_time: float | None = None) -> np.ndarray:
    """Pipeline 10 ms: raw -> WebRTC AEC -> prebuffer -> audio_queue / barge-in / wake-word."""
    global _cap_buf, _barge_buf, _barge_hits

    clean_160 = aec.process_capture_16k(raw_160_int16, adc_time=adc_time)
    clean_f32 = clean_160.astype(np.float32) / 32768.0
    state.mic_level = float(np.sqrt(np.mean(clean_f32 * clean_f32)))
    _prebuffer.append(clean_160.copy())

    if _capturing.is_set() and not state.stop_event.is_set():
        _cap_buf = np.concatenate([_cap_buf, clean_f32])
        while len(_cap_buf) >= 512:
            state.audio_queue.put(_cap_buf[:512].copy())
            _cap_buf = _cap_buf[512:]
    else:
        _cap_buf = np.zeros(0, dtype=np.float32)

    if config.BARGE_IN_ENABLED and state.phase == state.AgentPhase.SPEAKING and not state.stop_event.is_set():
        _barge_buf = np.concatenate([_barge_buf, clean_f32])
        while len(_barge_buf) >= 512:
            blk = _barge_buf[:512]
            _barge_buf = _barge_buf[512:]
            if _barge_vad_score(blk) >= config.BARGE_IN_VAD_THRESHOLD:
                _barge_hits += 1
                if _barge_hits >= config.BARGE_IN_MIN_FRAMES:
                    prebuf = np.concatenate(list(_prebuffer)) if _prebuffer else np.zeros(0, dtype=np.int16)
                    _barge_reset()
                    state.stop_event.set()
                    tts.drain_pending()
                    if state.event_bus is not None:
                        state.event_bus.emit_threadsafe(
                            Priority.CRITICAL_STOP,
                            "barge_in",
                            {"prebuffer": prebuf},
                            source="vad_barge_in",
                        )
                    break
            else:
                _barge_hits = 0
    elif _barge_hits or len(_barge_buf):
        _barge_reset()

    if config.WAKEWORD_ENABLED and state.phase == state.AgentPhase.IDLE:
        det = get_wakeword_detector()
        if det is not None and det.available and det.detect(clean_160):
            if state.event_bus is not None:
                state.event_bus.emit_threadsafe(
                    Priority.USER_VOICE,
                    "wakeword_triggered",
                    {},
                    source="wakeword",
                )

    return clean_160


def _audio_callback(indata, frames, time_info, status):
    """Callback PortAudio 10 ms (160 campioni int16 @ 16 kHz): accoda soltanto, zero ONNX."""
    adc_time = getattr(time_info, "inputBufferAdcTime", None)
    frame = indata[:, 0].copy()
    try:
        _raw_audio_queue.put_nowait((frame, adc_time))
    except queue.Full:
        try:
            _raw_audio_queue.get_nowait()
        except queue.Empty:
            pass
        try:
            _raw_audio_queue.put_nowait((frame, adc_time))
        except queue.Full:
            pass


def _audio_proc_loop():
    """Thread dedicato uno-audio-proc: esegue AEC, VAD, barge-in e wake-word fuori da PortAudio."""
    while not _proc_stop.is_set():
        try:
            frame, adc_time = _raw_audio_queue.get(timeout=0.1)
        except queue.Empty:
            continue
        try:
            process_input_frame(frame, adc_time=adc_time)
        except Exception as e:
            logger.debug(f"[AUDIO] errore process_input_frame: {e}")


def start_audio_stream():
    """Apre l'InputStream a 10 ms (160 campioni int16 @ 16 kHz) una volta sola."""
    global _input_stream, _proc_thread
    if _input_stream is not None:
        return
    get_wakeword_detector()
    _proc_stop.clear()
    if _proc_thread is None or not _proc_thread.is_alive():
        _proc_thread = threading.Thread(target=_audio_proc_loop, daemon=True, name="uno-audio-proc")
        _proc_thread.start()
    _input_stream = sd.InputStream(
        samplerate=config.SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=160,
        callback=_audio_callback,
    )
    _input_stream.start()


def stop_audio_stream():
    """Ferma e chiude l'InputStream e il thread di processing allo shutdown."""
    global _input_stream, _proc_thread
    _capturing.clear()
    _proc_stop.set()
    stream = _input_stream
    _input_stream = None
    if stream is not None:
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass
    while True:
        try:
            _raw_audio_queue.get_nowait()
        except queue.Empty:
            break
    t = _proc_thread
    _proc_thread = None
    if t is not None and t.is_alive():
        t.join(timeout=1.0)


def record_with_vad(
    silence_duration=config.VAD_SILENCE_DURATION,
    max_wait_seconds=config.RECORD_MAX_WAIT_SECONDS,
):
    """Registra fino a 'silence_duration' di silenzio dopo l'inizio parola."""
    _vad_reset()
    recorded_frames, pre_buffer, is_speaking, silence_chunks = [], deque(maxlen=5), False, 0
    chunks_for_silence = int((config.SAMPLE_RATE / 512) * silence_duration)
    start_time = time.time()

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


def stream_utterance_with_vad(
    on_chunk,
    prebuffer: np.ndarray | None = None,
    silence_duration: float = config.VAD_SILENCE_DURATION,
    max_wait_seconds: float = config.RECORD_MAX_WAIT_SECONDS,
) -> bool:
    """Invia in tempo reale i chunk int16 @ 16 kHz parlati a `on_chunk` senza attendere fine frase.
    Ritorna True se ha rilevato parlato, False se silenzio/timeout/stop."""
    _vad_reset()
    pre_buffer: deque[np.ndarray] = deque(maxlen=5)
    chunks_for_silence = int((config.SAMPLE_RATE / 512) * silence_duration)
    start_time = time.time()
    is_speaking = False
    silence_chunks = 0

    while not state.audio_queue.empty():
        try:
            state.audio_queue.get_nowait()
        except queue.Empty:
            break

    if prebuffer is not None and len(prebuffer) > 0:
        is_speaking = True
        on_chunk(np.asarray(prebuffer, dtype=np.int16).reshape(-1))

    _capturing.set()
    try:
        while not state.stop_event.is_set():
            if not is_speaking and (time.time() - start_time) > max_wait_seconds:
                break
            try:
                chunk = state.audio_queue.get(timeout=0.5)
            except queue.Empty:
                if not is_speaking and (time.time() - start_time) > max_wait_seconds:
                    break
                continue
            chunk_i16 = np.clip(np.round(chunk * 32768.0), -32768, 32767).astype(np.int16)
            score = _vad_score(chunk)
            if score > config.VAD_CONFIDENCE_THRESHOLD:
                if not is_speaking:
                    is_speaking = True
                    for pb in pre_buffer:
                        on_chunk(pb)
                    pre_buffer.clear()
                silence_chunks = 0
                on_chunk(chunk_i16)
            else:
                if is_speaking:
                    silence_chunks += 1
                    on_chunk(chunk_i16)
                    if silence_chunks > chunks_for_silence:
                        break
                else:
                    pre_buffer.append(chunk_i16)
    finally:
        _capturing.clear()

    return is_speaking
