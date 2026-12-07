"""Cattura microfono 10 ms -> WebRTC AEC -> Silero VAD / Barge-In / Wake-Word / Streaming."""
from collections import deque
import json
import os
import queue
import threading
import time

import numpy as np
import onnxruntime as ort
import sounddevice as sd

from .. import config
from ..fileutil import scrivi_json_atomico
from ..core import state
from ..core.events import Priority
from ..logging_setup import logger, metrica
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


class _Silero:
    """Stato ricorrente + contesto di Silero VAD per un flusso audio."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.stato = np.zeros((2, 1, 128), dtype=np.float32)
        self.ctx = np.zeros((1, _VAD_CONTEXT), dtype=np.float32)

    def score(self, chunk):
        """Probabilita' di parlato (0-1) di un blocco da 512 campioni float32."""
        x = np.concatenate([self.ctx, chunk.reshape(1, -1)], axis=1)
        out, self.stato = _vad.run(None, {"input": x, "state": self.stato, "sr": _vad_sr})
        self.ctx = x[:, -_VAD_CONTEXT:]
        return float(out[0, 0])


# Flussi separati: frase dell'utente e monitoraggio barge-in durante SPEAKING.
_ascolto, _barge = _Silero(), _Silero()
_vad_reset, _vad_score, _barge_vad_score = _ascolto.reset, _ascolto.score, _barge.score
_barge_buf = np.zeros(0, dtype=np.float32)
_barge_hits = 0
_barge_dips = 0
_last_phase = state.AgentPhase.IDLE
_speaking_started_at = 0.0
_speaking_ended_at = 0.0

_cap_buf = np.zeros(0, dtype=np.float32)
_prebuffer = deque(maxlen=max(1, config.BARGE_IN_PREBUFFER_MS // 10))
_wakeword: WakeWordDetector | None = None
_PREF_LOCK = threading.Lock()
_audio_lock = threading.RLock()
_last_cb_ts = 0.0
_reopen_backoff_until = 0.0
_reopen_failures = 0


def carica_preferenze() -> dict:
    """Legge preferenze.json (dispositivi audio e offset AEC per dispositivo)."""
    with _PREF_LOCK:
        if not os.path.exists(config.PREFERENZE_FILE):
            return {}
        try:
            with open(config.PREFERENZE_FILE, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception as e:
            logger.warning(f"[AUDIO] preferenze.json illeggibile ({e}): uso default")
            return {}


def salva_preferenze(prefs: dict) -> None:
    """Salva preferenze.json in modo atomico."""
    with _PREF_LOCK:
        scrivi_json_atomico(config.PREFERENZE_FILE, prefs, indent=2)


def elenca_microfoni() -> list[tuple[int, str]]:
    """Restituisce [(indice, nome), ...] per i dispositivi di ingresso disponibili."""
    try:
        devs = sd.query_devices()
    except Exception:
        return []
    return [
        (int(d.get("index", i)), str(d.get("name", "")))
        for i, d in enumerate(devs)
        if (d.get("max_input_channels") or 0) > 0
    ]


def _applica_aec_dispositivo(dev_name: str, prefs: dict | None = None) -> None:
    """Applica l'offset AEC salvato per `dev_name` se presente in preferenze.json."""
    if not dev_name:
        return
    p = prefs if prefs is not None else carica_preferenze()
    offsets = p.get("aec_offsets") or {}
    if dev_name in offsets and isinstance(offsets[dev_name], (int, float)):
        config.AEC_DELAY_OFFSET_MS = int(offsets[dev_name])

# Dopo un barge-in il nuovo ascolto parte con qualche centinaio di ms di ritardo (fine
# del ciclo vecchio, nuovo thread): in quel buco la domanda andava persa. Qui si
# accumula l'audio dal momento del barge-in finche' il nuovo ascolto non lo prende.
_barge_coda: list | None = None
_coda_lock = threading.Lock()
_CODA_MAX_BLOCCHI = 1000  # 10 s di blocchi da 10 ms

_input_stream = None
_capturing = threading.Event()
_raw_audio_queue: queue.Queue = queue.Queue(maxsize=64)
_proc_stop = threading.Event()
_proc_thread: threading.Thread | None = None


def _barge_reset():
    """Azzera stato del rilevatore barge-in post-AEC."""
    global _barge_buf, _barge_hits, _barge_dips
    _barge.reset()
    _barge_buf = np.zeros(0, dtype=np.float32)
    _barge_hits = 0
    _barge_dips = 0


def get_wakeword_detector() -> WakeWordDetector | None:
    global _wakeword
    if _wakeword is None and config.WAKEWORD_ENABLED:
        _wakeword = WakeWordDetector()
    return _wakeword


def process_input_frame(raw_160_int16: np.ndarray, adc_time: float | None = None) -> np.ndarray:
    """Pipeline 10 ms: raw -> WebRTC AEC -> prebuffer -> audio_queue / barge-in / wake-word."""
    global _cap_buf, _barge_buf, _barge_hits, _barge_dips, _barge_coda
    global _last_phase, _speaking_started_at, _speaking_ended_at

    cur_phase = state.phase
    now = time.monotonic()
    if cur_phase != _last_phase:
        if cur_phase == state.AgentPhase.SPEAKING:
            _speaking_started_at = now
        elif _last_phase == state.AgentPhase.SPEAKING:
            _speaking_ended_at = now
            _barge_reset()
        if cur_phase == state.AgentPhase.IDLE:
            _barge_reset()
            det = get_wakeword_detector()
            if det is not None and hasattr(det, "reset"):
                det.reset()
        _last_phase = cur_phase

    if state.mic_off:
        state.mic_level = 0.0
        _cap_buf = np.zeros(0, dtype=np.float32)
        _prebuffer.clear()
        _barge_reset()
        with _coda_lock:
            _barge_coda = None
        return np.zeros(len(raw_160_int16), dtype=np.int16)

    clean_160 = aec.process_capture_16k(raw_160_int16, adc_time=adc_time)
    clean_f32 = clean_160.astype(np.float32) / 32768.0
    state.mic_level = float(np.sqrt(np.mean(clean_f32 * clean_f32)))
    _prebuffer.append(clean_160.copy())
    with _coda_lock:
        if _barge_coda is not None:
            _barge_coda.append(clean_160.copy())
            if len(_barge_coda) > _CODA_MAX_BLOCCHI:
                del _barge_coda[0]

    if _capturing.is_set() and not state.stop_event.is_set():
        _cap_buf = np.concatenate([_cap_buf, clean_f32])
        while len(_cap_buf) >= 512:
            state.audio_queue.put(_cap_buf[:512].copy())
            _cap_buf = _cap_buf[512:]
    else:
        _cap_buf = np.zeros(0, dtype=np.float32)

    barge_in_attivo = (
        config.BARGE_IN_ENABLED
        and cur_phase == state.AgentPhase.SPEAKING
        and not state.stop_event.is_set()
        and (now - _speaking_started_at) >= config.BARGE_IN_WARMUP_SECONDS
    )
    if barge_in_attivo:
        _barge_buf = np.concatenate([_barge_buf, clean_f32])
        while len(_barge_buf) >= 512:
            blk = _barge_buf[:512]
            _barge_buf = _barge_buf[512:]
            if float(np.sqrt(np.mean(blk * blk))) >= config.BARGE_IN_MIN_RMS and _barge_vad_score(blk) >= config.BARGE_IN_VAD_THRESHOLD:
                _barge_hits += 1
                _barge_dips = 0
                if _barge_hits >= config.BARGE_IN_MIN_FRAMES:
                    metrica(
                        "barge_in",
                        tts_level=round(state.tts_level, 4),
                        mic_level=round(state.mic_level, 4),
                        hits=_barge_hits,
                    )
                    prebuf = np.concatenate(list(_prebuffer)) if _prebuffer else np.zeros(0, dtype=np.int16)
                    with _coda_lock:
                        _barge_coda = []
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
                _barge_dips += 1
                if _barge_dips > config.BARGE_IN_HANGOVER_DIPS:
                    _barge_hits = 0
                    _barge_dips = 0
    elif _barge_hits or _barge_dips or len(_barge_buf):
        _barge_reset()

    if config.WAKEWORD_ENABLED and cur_phase == state.AgentPhase.IDLE:
        det = get_wakeword_detector()
        if det is not None and getattr(det, "available", False):
            thr_override = None
            thr = getattr(det, "threshold", None)
            if (
                isinstance(thr, (int, float))
                and _speaking_ended_at > 0.0
                and (now - _speaking_ended_at) < config.WAKEWORD_POST_SPEAK_COOLDOWN_S
            ):
                thr_override = min(0.99, float(thr) + config.WAKEWORD_POST_SPEAK_BOOST)
            try:
                triggered = det.detect(clean_160, threshold_override=thr_override) if thr_override is not None else det.detect(clean_160)
            except TypeError:
                triggered = det.detect(clean_160)
            if triggered:
                metrica("wakeword", source="wakeword")
                with _coda_lock:
                    _barge_coda = []
                if state.event_bus is not None:
                    state.event_bus.emit_threadsafe(
                        Priority.USER_VOICE,
                        "wakeword_triggered",
                        {"da_wakeword": True},
                        source="wakeword",
                    )

    return clean_160


def _audio_callback(indata, frames, time_info, status):
    """Callback PortAudio 10 ms (160 campioni int16 @ 16 kHz): accoda soltanto, zero ONNX."""
    global _last_cb_ts
    _last_cb_ts = time.monotonic()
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


def start_audio_stream(device: str | int | None = None) -> bool:
    """Apre l'InputStream a 10 ms (160 campioni int16 @ 16 kHz) una volta sola. Ritorna False se assente."""
    global _input_stream, _proc_thread, _last_cb_ts
    with _audio_lock:
        if _input_stream is not None:
            state.mic_assente = False
            return True
        prefs = carica_preferenze()
        pref_name = device if isinstance(device, str) else (config.AUDIO_INPUT_DEVICE or prefs.get("input_device", ""))
        dev = tts.trova_dispositivo(pref_name, ingresso=True) if isinstance(pref_name, str) and pref_name.strip() else (
            device if isinstance(device, int) else None
        )
        kwargs = {"device": dev} if dev is not None else {}
        try:
            stream = sd.InputStream(
                samplerate=config.SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=160,
                callback=_audio_callback,
                **kwargs,
            )
            stream.start()
        except Exception as e:
            logger.warning(f"[AUDIO] impossibile aprire InputStream ({pref_name or 'default'}): {e}")
            state.mic_assente = True
            state.mic_level = 0.0
            return False
        _input_stream = stream
        state.mic_assente = False
        _last_cb_ts = time.monotonic()
        try:
            idx = dev if dev is not None else getattr(stream, "device", None)
            if isinstance(idx, (tuple, list)):
                idx = idx[0]
            if isinstance(idx, int):
                info = sd.query_devices(idx)
                _applica_aec_dispositivo(str(info.get("name", "")), prefs)
        except Exception:
            pass
        get_wakeword_detector()
        _proc_stop.clear()
        if _proc_thread is None or not _proc_thread.is_alive():
            _proc_thread = threading.Thread(target=_audio_proc_loop, daemon=True, name="uno-audio-proc")
            _proc_thread.start()
        return True


def input_stalled(timeout_s: float = 2.0) -> bool:
    """True se InputStream e' aperto ma il callback PortAudio non gira da oltre `timeout_s`."""
    if _input_stream is None:
        return False
    if not getattr(_input_stream, "active", True):
        return True
    return _last_cb_ts > 0.0 and (time.monotonic() - _last_cb_ts) > timeout_s


def riapri_audio_coordinato(input_device: str | int | None = None, output_device: str | int | None = None) -> tuple[bool, bool]:
    """Chiude entrambi gli stream, aggiorna PortAudio per USB hotplug e li riapre in sicurezza."""
    global _reopen_backoff_until, _reopen_failures
    with _audio_lock:
        stop_audio_stream()
        tts.stop_worker()
        try:
            sd._terminate()
            sd._initialize()
        except Exception as e:
            logger.debug(f"[AUDIO] refresh PortAudio fallito: {e}")
        prefs = carica_preferenze()
        in_dev = input_device if input_device is not None else (prefs.get("input_device") or None)
        out_dev = output_device if output_device is not None else (prefs.get("output_device") or None)
        in_ok = start_audio_stream(device=in_dev)
        out_ok = tts.start_worker(device=out_dev)
        if in_ok or out_ok:
            _reopen_failures = 0
            _reopen_backoff_until = 0.0
        else:
            _reopen_failures += 1
            _reopen_backoff_until = time.monotonic() + min(30.0, float(2 ** min(_reopen_failures, 4)))
        return in_ok, out_ok


def controlla_salute_audio() -> None:
    """Rileva microfono o altoparlante scollegati/bloccati e tenta la riapertura con backoff."""
    if time.monotonic() < _reopen_backoff_until:
        return
    needs_in = state.mic_assente or input_stalled()
    needs_out = tts.output_stalled()
    if not (needs_in or needs_out):
        return
    logger.warning(f"[AUDIO] rilevato problema audio (in_need={needs_in}, out_need={needs_out}): riapro")
    riapri_audio_coordinato()


def stop_audio_stream():
    """Ferma e chiude l'InputStream e il thread di processing allo shutdown."""
    global _input_stream, _proc_thread, _last_cb_ts
    _capturing.clear()
    _proc_stop.set()
    _last_cb_ts = 0.0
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


def stream_utterance_with_vad(
    on_chunk,
    prebuffer: np.ndarray | None = None,
    silence_duration: float = config.VAD_SILENCE_DURATION,
    max_wait_seconds: float = config.RECORD_MAX_WAIT_SECONDS,
    max_speech_seconds: float = config.RECORD_MAX_SPEECH_SECONDS,
    interrompi=None,
    da_wakeword: bool = False,
) -> bool:
    """Invia in tempo reale i chunk int16 @ 16 kHz parlati a `on_chunk` senza attendere fine frase.
    Ritorna True se ha rilevato parlato, False se silenzio/timeout/stop.

    La pausa che chiude la frase dipende da quanto si e' gia' parlato: una risposta
    breve ("si'", "basta") chiude subito, una frase lunga tollera le pause per pensare."""
    global _barge_coda
    _vad_reset()
    pre_buffer: deque[np.ndarray] = deque(maxlen=5)
    blocchi_al_secondo = config.SAMPLE_RATE / 512
    chunks_breve = int(blocchi_al_secondo * config.VAD_SILENCE_SHORT)
    chunks_lunga = int(blocchi_al_secondo * silence_duration)
    soglia_breve = int(blocchi_al_secondo * config.VAD_SHORT_UTTERANCE_SECONDS)
    start_time = time.time()
    is_speaking = False
    silence_chunks = 0
    speech_chunks = 0
    inizio_parlato = None

    while not state.audio_queue.empty():
        try:
            state.audio_queue.get_nowait()
        except queue.Empty:
            break

    if prebuffer is not None and len(prebuffer) > 0:
        is_speaking = True
        inizio_parlato = time.time()
        speech_chunks = soglia_breve  # dopo un barge-in si sta gia' parlando
        on_chunk(np.asarray(prebuffer, dtype=np.int16).reshape(-1))

    with _coda_lock:
        coda, _barge_coda = _barge_coda, None
        _capturing.set()  # dentro il lock: nessun blocco fra la coda e la cattura va perso
    if prebuffer is not None and coda:
        on_chunk(np.concatenate(coda))
    pending_chunks: deque[np.ndarray] = deque()
    if prebuffer is None and da_wakeword and coda:
        raw_f32 = np.concatenate(coda).astype(np.float32) / 32768.0
        for i in range(0, len(raw_f32) - 511, 512):
            pending_chunks.append(raw_f32[i:i + 512])
    try:
        while not state.stop_event.is_set() and not state.mic_off:
            if not is_speaking and interrompi is not None and interrompi():
                break
            if not is_speaking and (time.time() - start_time) > max_wait_seconds:
                break
            if inizio_parlato is not None and (time.time() - inizio_parlato) > max_speech_seconds:
                logger.info(f"[VAD] parlato oltre {max_speech_seconds:.0f}s: chiudo la frase")
                break
            if pending_chunks:
                chunk = pending_chunks.popleft()
            else:
                try:
                    chunk = state.audio_queue.get(timeout=0.1)
                except queue.Empty:
                    if state.mic_off:
                        break
                    if not is_speaking and interrompi is not None and interrompi():
                        break
                    if not is_speaking and (time.time() - start_time) > max_wait_seconds:
                        break
                    continue
            chunk_i16 = np.clip(np.round(chunk * 32768.0), -32768, 32767).astype(np.int16)
            score = _vad_score(chunk)
            if score > config.VAD_CONFIDENCE_THRESHOLD:
                if not is_speaking:
                    is_speaking = True
                    inizio_parlato = time.time()
                    for pb in pre_buffer:
                        on_chunk(pb)
                    pre_buffer.clear()
                silence_chunks = 0
                speech_chunks += 1
                on_chunk(chunk_i16)
            else:
                if is_speaking:
                    silence_chunks += 1
                    on_chunk(chunk_i16)
                    if silence_chunks > (chunks_breve if speech_chunks < soglia_breve else chunks_lunga):
                        break
                else:
                    pre_buffer.append(chunk_i16)
    finally:
        _capturing.clear()

    return is_speaking


def ascolta_inizio_voce(max_wait_seconds: float, interrompi=None) -> np.ndarray | None:
    """Attende fino a `max_wait_seconds` col solo Silero VAD locale (0 token Live).

    Ritorna il prebuffer PCM int16 se rileva parlato, None su silenzio o stop."""
    global _barge_coda
    if max_wait_seconds <= 0 or state.mic_off or state.mic_assente:
        return None
    _vad_reset()
    pre_buffer: deque[np.ndarray] = deque(maxlen=5)
    while not state.audio_queue.empty():
        try:
            state.audio_queue.get_nowait()
        except queue.Empty:
            break

    start = time.monotonic()
    _capturing.set()
    try:
        while not state.stop_event.is_set() and not state.mic_off and not state.mic_assente:
            if interrompi is not None and interrompi():
                return None
            if (time.monotonic() - start) > max_wait_seconds:
                return None
            try:
                chunk = state.audio_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            chunk_i16 = np.clip(np.round(chunk * 32768.0), -32768, 32767).astype(np.int16)
            if _vad_score(chunk) > config.VAD_CONFIDENCE_THRESHOLD:
                with _coda_lock:
                    _barge_coda = []
                return np.concatenate([*pre_buffer, chunk_i16])
            pre_buffer.append(chunk_i16)
    finally:
        _capturing.clear()
    return None
