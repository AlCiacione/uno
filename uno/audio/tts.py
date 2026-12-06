"""Sintesi vocale: coda TTS asincrona con voce Edge online (in streaming: si
suona mentre l'mp3 arriva) e fallback SAPI offline, effetto DSP "PDA"."""
import asyncio
import concurrent.futures
import os
import queue
import subprocess
import tempfile
import threading
import time
import wave

import edge_tts
from edge_tts.exceptions import NoAudioReceived
import miniaudio
import numpy as np
import sounddevice as sd

from .. import config
from ..core import state
from ..logging_setup import logger
from .aec import aec
from .pcm import to_pcm16

# --- Event loop dedicato per le chiamate async a Edge --------------------
# Il worker TTS e' un thread sincrono (coda + sounddevice); le chiamate di
# rete a Edge girano su questo loop separato e il worker ne attende il
# risultato.
#
# NIENTE connector condiviso: edge_tts apre la ClientSession con
# `async with ... connector=self.connector` e, non passando connector_owner=
# False, alla fine della sintesi CHIUDE il connettore. Con piu' sintesi in
# parallelo (streaming multi-chunk + prewarm) la prima che finisce chiude il
# connettore sotto le altre, che falliscono con "Connector is closed" (e spesso
# "No audio received", connessione strappata a meta'): due voci e chunk saltati.
# Ogni sintesi apre percio' la propria connessione, che possiede e chiude solo lei.
_loop = asyncio.new_event_loop()
_fallback_warned = False
# Voce agganciata a SAPI per il turno corrente: appena un chunk ripiega su
# SAPI (Edge intermittente), il resto della risposta resta SAPI, cosi' non si
# alternano due voci diverse sui chunk della stessa risposta. Si azzera a
# inizio turno in drain_pending().
_sapi_latched = False


def _run_loop():
    """Corpo del thread daemon che manda avanti _loop all'infinito."""
    asyncio.set_event_loop(_loop)
    _loop.run_forever()


threading.Thread(target=_run_loop, daemon=True).start()


# --- Sintesi Edge (online) -----------------------------------------------
async def _synth_coro(text, sink=None):
    """Chiama Edge TTS: ogni pezzo di mp3 va subito in `sink` (queue.Queue, None
    = fine, sempre inviato) e a fine sintesi ritorna l'mp3 completo."""
    buf = bytearray()
    try:
        # Dentro il try: con una voce scritta male Communicate solleva subito, e senza
        # il None finale chi aspetta su sink restava bloccato per sempre.
        comm = edge_tts.Communicate(text, config.EDGE_VOICE, rate=config.EDGE_RATE,
                                    volume=config.EDGE_VOLUME, pitch=config.EDGE_PITCH,
                                    connect_timeout=config.EDGE_CONNECT_TIMEOUT,
                                    receive_timeout=config.EDGE_RECEIVE_TIMEOUT)
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                buf += chunk["data"]
                if sink is not None:
                    sink.put(chunk["data"])
    finally:
        if sink is not None:
            sink.put(None)
    return bytes(buf)


# --- Fallback SAPI (offline) ----------------------------------------------
# Voce SAPI it-IT se installata; testo e percorso passano via variabili
# d'ambiente, mai interpolati nel comando.
_PS_BASE = ["powershell", "-NonInteractive", "-NoProfile", "-Command"]
_SAPI_SCRIPT = (
    "Add-Type -AssemblyName System.Speech; "
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "$v = $s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq 'it-IT' } "
    "| Select-Object -First 1; "
    "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
    "$s.SetOutputToWaveFile($env:UNO_TTS_WAV, "
    "[System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(24000, 'Sixteen', 'Mono')); "
    "$s.Speak($env:UNO_TTS_TEXT); $s.Dispose()"
)


def _sapi_pcm(text):
    """Voce di riserva offline (Windows SAPI): PCM int16 mono a 24 kHz."""
    # ponytail: lento (~0,5-1 s di avvio PowerShell), ma solo quando Edge non risponde
    fd, path = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        subprocess.run(_PS_BASE + [_SAPI_SCRIPT],
                       env={**os.environ, "UNO_TTS_TEXT": text, "UNO_TTS_WAV": path},
                       capture_output=True, timeout=20, check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        with wave.open(path, "rb") as w:
            return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    finally:
        os.remove(path)


# --- Effetto DSP "PDA" ------------------------------------------------------
def _eq_fir(points, sample_rate, taps=511):
    """FIR a fase lineare dalla curva [(freq Hz, dB), ...], interpolata in log-frequenza."""
    f = np.fft.rfftfreq(taps + 1, 1 / sample_rate)
    freqs, gains = zip(*points)
    g = np.interp(np.log(np.maximum(f, 20)), np.log(freqs), gains)
    h = np.fft.irfft(10 ** (g / 20), taps + 1)
    return (np.roll(h, taps // 2)[:taps] * np.hanning(taps)).astype(np.float32)


_EQ_FIR = _eq_fir(config.DSP_EQ, config.EDGE_SAMPLE_RATE)
# Il risonatore alza il livello (fino a 1/(1-g) sulle sue armoniche): questa
# compensazione porta l'RMS della voce trattata a ~85% di Edge nudo (misurato),
# lasciando margine ai picchi prima del limitatore.
_VOICE_GAIN = 0.8


def _limita(y, soglia=0.8):
    """Limitatore morbido: sotto soglia invariato, sopra comprime verso 1 con tanh.
    In streaming non si conosce il picco della frase, quindi niente normalizzazione."""
    a = np.abs(y)
    sopra = a > soglia
    y[sopra] = np.sign(y[sopra]) * (soglia + (1 - soglia) * np.tanh((a[sopra] - soglia) / (1 - soglia)))
    return y


class _EffettoVoce:
    """Comb a feedback (risonatore metallico) + EQ, a blocchi e con stato: i
    blocchi di una frase escono identici a quelli calcolati in un colpo solo."""

    def __init__(self, sample_rate=config.EDGE_SAMPLE_RATE):
        """Stato vuoto per una frase nuova."""
        self.d = max(1, round(config.DSP_COMB_MS * sample_rate / 1000))
        self.g = config.DSP_COMB_FEEDBACK
        self.y_coda = np.zeros(self.d, np.float32)              # ultime d uscite del comb
        self.x_coda = np.zeros(len(_EQ_FIR) - 1, np.float32)    # ultimi ingressi dell'EQ
        self.ritardo = len(_EQ_FIR) // 2                        # ritardo di gruppo del FIR
        self.da_scartare = self.ritardo                         # quanto ne resta da scartare in testa

    def processa(self, audio, fine=False):
        """PCM int16 -> PCM int16. Con fine=True svuota anche la coda del FIR."""
        x = audio.astype(np.float32) / 32768.0
        # y[n] = x[n] + g*y[n-d], a blocchi di d campioni: ogni blocco dipende solo
        # dal precedente, cosi' il ciclo Python fa len/d giri invece di len.
        d = self.d
        y = np.concatenate([self.y_coda, np.zeros(len(x), np.float32)])
        for i in range(0, len(x), d):
            seg = x[i:i + d]
            y[i + d:i + d + len(seg)] = seg + self.g * y[i:i + len(seg)]
        self.y_coda = y[-d:].copy()
        y = y[d:]
        if fine:
            y = np.concatenate([y, np.zeros(self.ritardo, np.float32)])
        # EQ overlap-save via FFT; lunghezza a potenza di 2, con lunghezze
        # "storte" la FFT costa quasi il doppio.
        buf = np.concatenate([self.x_coda, y])
        self.x_coda = buf[len(buf) - len(self.x_coda):].copy()
        n = 1 << (len(buf) - 1).bit_length()
        z = np.fft.irfft(np.fft.rfft(buf, n) * np.fft.rfft(_EQ_FIR, n), n)[len(_EQ_FIR) - 1:len(buf)]
        k = min(self.da_scartare, len(z))
        self.da_scartare -= k
        return to_pcm16(_limita(z[k:] * _VOICE_GAIN))


# --- Attesa sintesi + effetto (usato dal worker e dal server) ----------------
def _decodifica(mp3):
    """mp3 (anche troncato: i frame incompleti in coda si scartano) -> PCM int16."""
    d = miniaudio.decode(bytes(mp3), output_format=miniaudio.SampleFormat.SIGNED16,
                         nchannels=1, sample_rate=config.EDGE_SAMPLE_RATE)
    return np.array(d.samples, dtype=np.int16)


def _edge_blocchi(fut):
    """PCM grezzo di una sintesi Edge gia' avviata, a blocchi man mano che
    arriva l'mp3: Edge manda i pezzi dopo ~0,75-0,9 s, il file completo solo
    dopo 1,0-1,4 s (misurato il 26/10/2026). Decodificare il prefisso dell'mp3
    da' esattamente l'inizio della decodifica completa. Esce senza altro se il
    turno viene interrotto; a fine sintesi rilancia l'errore di Edge."""
    mp3, usciti, decodificati = bytearray(), 0, 0
    while True:
        try:
            pezzo = fut.sink.get(timeout=0.05)
        except queue.Empty:
            if state.stop_event.is_set() or fut.cancelled():
                return
            continue
        if pezzo is None:
            break
        mp3 += pezzo
        # Il primo pezzo subito (latenza), poi a gruppi di ~0,5 s di audio:
        # ogni decodifica riparte dall'inizio dell'mp3.
        if usciti and len(mp3) - decodificati < 2880:
            continue
        decodificati = len(mp3)
        pcm = _decodifica(mp3)
        if len(pcm) > usciti:
            yield pcm[usciti:]
            usciti = len(pcm)
    fut.result()  # NoAudioReceived, errori di rete, CancelledError
    if len(mp3) > decodificati:
        pcm = _decodifica(mp3)
        if len(pcm) > usciti:
            yield pcm[usciti:]


def _fallback_sapi(text, e):
    """Passa alla voce SAPI e la aggancia per il resto della risposta, cosi'
    non si alternano due voci sui chunk. Avvisa una volta sola per turno."""
    global _fallback_warned, _sapi_latched
    if not _fallback_warned:
        logger.warning(f"Edge TTS non disponibile ({e!r}): uso la voce SAPI di riserva")
        _fallback_warned = True
    _sapi_latched = True
    return _sapi_pcm(text)


def _edge_o_sapi(text, fut):
    """PCM grezzo della frase: Edge in streaming; SAPI se Edge fallisce prima
    di aver dato audio. Una volta uscito audio Edge la voce non cambia piu':
    un errore a meta' frase la tronca e basta."""
    if _sapi_latched:
        # Un chunk precedente di questo turno e' gia' ripiegato su SAPI: non
        # ritentiamo Edge, cosi' l'intera risposta esce con una voce sola.
        fut.cancel()
        yield _sapi_pcm(text)
        return
    emesso = False
    for tentativo in (1, 2):
        try:
            for pcm in _edge_blocchi(fut):
                emesso = True
                yield pcm
            if emesso or state.stop_event.is_set():
                if emesso and tentativo == 2:
                    logger.debug("Edge vuoto al primo colpo, recuperato al retry")
                return
            raise NoAudioReceived()  # stream chiuso senza audio
        except concurrent.futures.CancelledError:
            return
        except NoAudioReceived as e:
            # Edge e' raggiungibile ma QUESTA richiesta e' tornata senza audio
            # (capita a volte con piu' sintesi in parallelo). Non e' un guasto di
            # rete: ritentiamo una volta con una richiesta fresca prima di
            # cambiare voce, cosi' un vuoto transitorio non fa uscire un chunk
            # con la voce di riserva mentre i vicini no.
            if tentativo == 2:
                yield _fallback_sapi(text, e)
                return
            fut = avvia_sintesi(text)
        except Exception as e:
            if emesso:
                logger.warning(f"Edge interrotto a meta' frase ({e!r}): frase troncata")
            else:
                yield _fallback_sapi(text, e)
            return


def _blocchi(text, fut):
    """PCM con effetto voce, a blocchi, della frase avviata da say(); si ferma
    se il turno viene interrotto. Aggiorna state.timing['attesa_sintesi_max']."""
    t0 = time.perf_counter()
    fx = _EffettoVoce()
    primo = True
    for pcm in _edge_o_sapi(text, fut):
        if len(pcm) == 0:
            continue
        if primo:
            primo = False
            # La prima frase del ciclo e' gia' misurata da primo_audio: qui conta
            # la pausa tra una frase e l'altra.
            if "primo_audio" in state.timing:
                wait = time.perf_counter() - t0
                state.timing["attesa_sintesi_max"] = max(wait, state.timing.get("attesa_sintesi_max", 0.0))
        yield fx.processa(pcm)
    if not primo and not state.stop_event.is_set():
        coda = fx.processa(np.zeros(0, np.int16), fine=True)
        if len(coda):
            yield coda


# --- API pubblica della coda TTS -------------------------------------------
class Flusso:
    """Audio gia' pronto (motore Live: PCM con effetto) da accodare come una frase.
    cancel() chiude il generatore, e con lui il turno Live che lo alimenta."""

    def __init__(self, blocchi):
        self.blocchi = blocchi

    def cancel(self):
        close = getattr(self.blocchi, "close", None)
        if close:
            close()


def avvia_sintesi(text):
    """Avvia subito la sintesi Edge in background."""
    sink = queue.Queue()
    fut = asyncio.run_coroutine_threadsafe(_synth_coro(text, sink), _loop)
    fut.sink = sink
    return fut


def say(text, done=None, timeout=None):
    """Avvia subito la sintesi e accoda la frase; blocca solo se la coda e' piena."""
    fut = avvia_sintesi(text)
    try:
        state.tts_queue.put((text, fut, done), timeout=timeout)
    except queue.Full:
        fut.cancel()
        raise


def drain_pending():
    """Scarta il TTS non ancora pronunciato (es. dopo un barge-in). Chiamata a
    inizio di ogni ciclo: qui si azzera anche l'aggancio della voce, cosi' il
    turno nuovo riparte provando Edge."""
    global _fallback_warned, _sapi_latched, _drain_gen
    _drain_gen += 1
    _sapi_latched = False
    _fallback_warned = False
    _ring_buffer.clear()
    while True:
        try:
            _text, fut, done = state.tts_queue.get_nowait()
        except queue.Empty:
            return
        if fut is not None:
            fut.cancel()
        if done is not None:
            done.set()


def wait_idle(timeout: float = 0.5) -> bool:
    """Attende che il worker TTS chiuda l'eventuale flusso interrotto prima di ripartire."""
    return _worker_idle.wait(timeout=timeout)


class _AudioRingBuffer:
    """Ring buffer thread-safe int16 per callback audio 10 ms @ 24 kHz."""

    def __init__(self, capacity: int = config.EDGE_SAMPLE_RATE * 4):
        self._buf = np.zeros(capacity, dtype=np.int16)
        self._cap = capacity
        self._r = 0
        self._w = 0
        self._size = 0
        self._lock = threading.Lock()

    def available(self) -> int:
        with self._lock:
            return self._size

    def clear(self) -> None:
        with self._lock:
            self._r = 0
            self._w = 0
            self._size = 0

    def write(self, samples: np.ndarray) -> int:
        arr = np.asarray(samples, dtype=np.int16).reshape(-1)
        if len(arr) == 0:
            return 0
        with self._lock:
            n = min(len(arr), self._cap - self._size)
            if n <= 0:
                return 0
            first = min(n, self._cap - self._w)
            self._buf[self._w:self._w + first] = arr[:first]
            rem = n - first
            if rem > 0:
                self._buf[:rem] = arr[first:first + rem]
            self._w = (self._w + n) % self._cap
            self._size += n
            return n

    def read(self, n: int) -> np.ndarray:
        out = np.zeros(n, dtype=np.int16)
        with self._lock:
            take = min(n, self._size)
            if take > 0:
                first = min(take, self._cap - self._r)
                out[:first] = self._buf[self._r:self._r + first]
                rem = take - first
                if rem > 0:
                    out[first:first + rem] = self._buf[:rem]
                self._r = (self._r + take) % self._cap
                self._size -= take
        return out


_ring_buffer = _AudioRingBuffer()
_earcon_buffer = _AudioRingBuffer(capacity=config.EDGE_SAMPLE_RATE * 2)
_output_stream = None
_worker_thread: threading.Thread | None = None
_worker_stop = threading.Event()
_worker_idle = threading.Event()
_worker_idle.set()
_drain_gen = 0
_last_out_cb_ts = 0.0


def trova_dispositivo(nome: str, *, ingresso: bool = True) -> int | None:
    """Cerca l'indice sounddevice il cui nome contiene `nome` (case-insensitive)."""
    chiave = (nome or "").strip().lower()
    if not chiave:
        return None
    campo = "max_input_channels" if ingresso else "max_output_channels"
    try:
        devs = sd.query_devices()
    except Exception:
        return None
    for idx, dev in enumerate(devs):
        if (dev.get(campo) or 0) > 0 and chiave in str(dev.get("name", "")).lower():
            return int(dev.get("index", idx))
    return None


def output_stalled(timeout_s: float = 2.0) -> bool:
    """True se OutputStream e' aperto ma il callback PortAudio non gira da oltre `timeout_s`."""
    if _output_stream is None:
        return False
    if not getattr(_output_stream, "active", True):
        return True
    return _last_out_cb_ts > 0.0 and (time.monotonic() - _last_out_cb_ts) > timeout_s


def play_raw_24k(samples_int16) -> bool:
    """Riproduce PCM int16 @ 24 kHz sul ring buffer earcon (stesso OutputStream e reverse AEC)."""
    if state.muted:
        return False
    arr = np.asarray(samples_int16, dtype=np.int16).reshape(-1)
    if len(arr) == 0:
        return False
    _earcon_buffer.clear()
    _earcon_buffer.write(arr)
    return _output_stream is not None


def _output_callback(outdata, frames, time_info, _status):
    """Callback PortAudio 10 ms (240 campioni @ 24 kHz): mixa voce+earcon e alimenta AEC reverse."""
    global _last_out_cb_ts
    _last_out_cb_ts = time.monotonic()
    if state.muted:
        _ring_buffer.clear()
        _earcon_buffer.clear()
        frame = np.zeros(frames, dtype=np.int16)
    else:
        if state.stop_event.is_set():
            _ring_buffer.clear()
            voice = np.zeros(frames, dtype=np.int16)
        else:
            voice = _ring_buffer.read(frames)
        ear = _earcon_buffer.read(frames)
        if np.any(ear):
            frame = np.clip(voice.astype(np.int32) + ear.astype(np.int32), -32768, 32767).astype(np.int16)
        else:
            frame = voice
    outdata[:, 0] = frame
    state.tts_level = float(np.sqrt(np.mean((frame.astype(np.float32) / 32768.0) ** 2)))
    dac_time = getattr(time_info, "outputBufferDacTime", None)
    aec.feed_reverse_24k(frame, dac_time=dac_time)


# --- Worker persistente e avvio ---------------------------------------------
def _worker():
    """Loop del thread TTS: pesca dalla coda, sintetizza e alimenta il ring buffer 10 ms."""
    while not _worker_stop.is_set():
        try:
            text, fut, done = state.tts_queue.get(timeout=0.2)
        except queue.Empty:
            continue
        my_gen = _drain_gen
        _worker_idle.clear()
        try:
            if text is None or state.stop_event.is_set() or _drain_gen != my_gen:
                continue
            for chunk in (fut.blocchi if isinstance(fut, Flusso) else _blocchi(text, fut)):
                if state.stop_event.is_set() or _worker_stop.is_set() or _drain_gen != my_gen:
                    break
                state.timing.setdefault("primo_audio", time.perf_counter())
                if state.muted:
                    continue
                pos = 0
                arr = np.asarray(chunk, dtype=np.int16).reshape(-1)
                while (
                    pos < len(arr)
                    and not state.stop_event.is_set()
                    and not state.muted
                    and not _worker_stop.is_set()
                    and _drain_gen == my_gen
                ):
                    if output_stalled():
                        logger.warning("[TTS] OutputStream fermo: interrompo attesa write playback")
                        _ring_buffer.clear()
                        break
                    written = _ring_buffer.write(arr[pos:])
                    if written == 0:
                        time.sleep(0.01)
                    else:
                        pos += written
            # Attendi fine playback residuo (se non interrotto) cosi' flush/done rispetta la coda.
            while (
                _ring_buffer.available() > 0
                and not state.stop_event.is_set()
                and not state.muted
                and not _worker_stop.is_set()
                and _drain_gen == my_gen
            ):
                if output_stalled():
                    logger.warning("[TTS] OutputStream fermo: interrompo attesa residuo playback")
                    _ring_buffer.clear()
                    break
                time.sleep(0.01)
        except Exception as e:
            logger.error(f"Errore TTS: {e}")
        finally:
            if fut is not None:
                fut.cancel()
            state.tts_level = 0.0
            if done is not None:
                done.set()
            _worker_idle.set()


def start_worker(device: str | int | None = None) -> bool:
    """Apre lo stream di uscita callback-driven (10 ms @ 24 kHz) e avvia il worker TTS."""
    global _output_stream, _worker_thread, _last_out_cb_ts
    if _output_stream is not None:
        return True
    _worker_stop.clear()
    dev = trova_dispositivo(device, ingresso=False) if isinstance(device, str) else device
    if dev is None and config.AUDIO_OUTPUT_DEVICE:
        dev = trova_dispositivo(config.AUDIO_OUTPUT_DEVICE, ingresso=False)
    try:
        stream = sd.OutputStream(
            samplerate=config.EDGE_SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=240,
            device=dev,
            callback=_output_callback,
        )
        stream.start()
    except Exception as e:
        logger.warning(f"[TTS] impossibile aprire OutputStream ({device or config.AUDIO_OUTPUT_DEVICE or 'default'}): {e}")
        return False
    _output_stream = stream
    _last_out_cb_ts = time.monotonic()
    if _worker_thread is None or not _worker_thread.is_alive():
        _worker_thread = threading.Thread(target=_worker, daemon=True, name="uno-tts")
        _worker_thread.start()
    return True


def stop_worker():
    """Chiude pulitamente lo stream di uscita e ferma il worker TTS."""
    global _output_stream, _worker_thread, _last_out_cb_ts
    _worker_stop.set()
    drain_pending()
    _ring_buffer.clear()
    _earcon_buffer.clear()
    _last_out_cb_ts = 0.0
    stream = _output_stream
    _output_stream = None
    if stream is not None:
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass
    t = _worker_thread
    _worker_thread = None
    if t is not None and t.is_alive() and t is not threading.current_thread():
        t.join(timeout=2.0)
