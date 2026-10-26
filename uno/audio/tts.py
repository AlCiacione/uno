"""Sintesi vocale: coda TTS asincrona con voce Edge online e fallback SAPI
offline, effetto DSP "PDA" applicato prima della riproduzione."""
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
async def _synth_coro(text):
    """Chiama Edge TTS e restituisce l'mp3 completo in memoria (nessuno streaming a valle)."""
    comm = edge_tts.Communicate(text, config.EDGE_VOICE, rate=config.EDGE_RATE,
                                volume=config.EDGE_VOLUME, pitch=config.EDGE_PITCH,
                                connect_timeout=config.EDGE_CONNECT_TIMEOUT,
                                receive_timeout=config.EDGE_RECEIVE_TIMEOUT)
    buf = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            buf += chunk["data"]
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


def prewarm():
    """Fire-and-forget: fa una sintesi a vuoto all'inizio del ciclo, mentre
    l'utente parla, cosi' la prima frase trova gia' calda la cache DNS del SO e
    i ticket TLS di sessione (la connessione non e' condivisa: ognuno apre la
    sua, ma DNS e handshake ripartono da caldo)."""
    # ponytail: rimuovere se i log LATENZA non mostrano guadagno su primo_audio
    t0 = time.perf_counter()
    fut = asyncio.run_coroutine_threadsafe(_synth_coro("Ok."), _loop)
    fut.add_done_callback(lambda f: _log_prewarm(f, t0))


def _log_prewarm(fut, t0):
    """Callback del prewarm: logga solo, non alimenta la coda TTS."""
    exc = fut.exception()
    if exc:
        logger.debug(f"Prewarm TTS fallito: {exc}")
    else:
        logger.debug(f"Prewarm TTS in {time.perf_counter() - t0:.2f}s")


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


def _apply_voice_effect(audio, sample_rate=config.EDGE_SAMPLE_RATE):
    """Comb a feedback (risonatore metallico) + EQ al PCM int16; ritorna PCM int16."""
    if len(audio) == 0:
        return audio
    x = audio.astype(np.float32) / 32768.0
    # y[n] = x[n] + g*y[n-d], a blocchi di d campioni: ogni blocco dipende solo
    # dal precedente, cosi' il ciclo Python fa len/d giri invece di len.
    d = max(1, round(config.DSP_COMB_MS * sample_rate / 1000))
    g = config.DSP_COMB_FEEDBACK
    y = np.zeros(len(x) + d, np.float32)
    for i in range(0, len(x), d):
        seg = x[i:i + d]
        y[i + d:i + d + len(seg)] = seg + g * y[i:i + len(seg)]
    y = y[d:]
    # EQ via FFT ('same': si scarta il ritardo di gruppo del FIR); lunghezza a
    # potenza di 2, con lunghezze "storte" la FFT costa quasi il doppio.
    n = 1 << (len(y) + len(_EQ_FIR) - 2).bit_length()
    y = np.fft.irfft(np.fft.rfft(y, n) * np.fft.rfft(_EQ_FIR, n), n)
    y = y[len(_EQ_FIR) // 2:len(_EQ_FIR) // 2 + len(x)] * _VOICE_GAIN
    peak = np.max(np.abs(y))
    if peak > 1.0:
        y = y / peak
    return to_pcm16(y)


# --- Attesa sintesi + effetto (usato dal worker) ---------------------------
def _edge_pcm(fut):
    """Attende una sintesi Edge gia' avviata e ne decodifica l'mp3 in PCM
    int16. Ritorna None se il turno viene interrotto; rilancia l'eccezione di
    Edge (NoAudioReceived, errori di rete...) al chiamante."""
    while not concurrent.futures.wait([fut], timeout=0.05).done:
        if state.stop_event.is_set():
            return None
    mp3 = fut.result()
    decoded = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16,
                               nchannels=1, sample_rate=config.EDGE_SAMPLE_RATE)
    return np.array(decoded.samples, dtype=np.int16)


def _fallback_sapi(text, e):
    """Passa alla voce SAPI e la aggancia per il resto della risposta, cosi'
    non si alternano due voci sui chunk. Avvisa una volta sola per turno."""
    global _fallback_warned, _sapi_latched
    if not _fallback_warned:
        logger.warning(f"Edge TTS non disponibile ({e!r}): uso la voce SAPI di riserva")
        _fallback_warned = True
    _sapi_latched = True
    return _sapi_pcm(text)


def _wait_pcm(text, fut):
    """Attende la sintesi gia' avviata da say(); None se interrotta. Se Edge
    fallisce ripiega su SAPI. Aggiorna state.timing['attesa_sintesi_max'].
    Ritorna il PCM gia' passato dall'effetto DSP."""
    t0 = time.perf_counter()
    if _sapi_latched:
        # Un chunk precedente di questo turno e' gia' ripiegato su SAPI: non
        # ritentiamo Edge, cosi' l'intera risposta esce con una voce sola.
        fut.cancel()
        pcm = _sapi_pcm(text)
    else:
        try:
            pcm = _edge_pcm(fut)
        except concurrent.futures.CancelledError:
            return None
        except NoAudioReceived:
            # Edge e' raggiungibile ma QUESTA richiesta e' tornata senza audio
            # (capita a volte con piu' sintesi in parallelo). Non e' un guasto di
            # rete: ritentiamo una volta con una richiesta fresca prima di
            # cambiare voce, cosi' un vuoto transitorio non fa uscire un chunk
            # con la voce di riserva mentre i vicini no.
            try:
                pcm = _edge_pcm(asyncio.run_coroutine_threadsafe(_synth_coro(text), _loop))
            except concurrent.futures.CancelledError:
                return None
            except Exception as e:
                pcm = _fallback_sapi(text, e)
            else:
                if pcm is None:
                    return None  # turno interrotto durante il retry
                if len(pcm) == 0:
                    pcm = _fallback_sapi(text, NoAudioReceived())  # vuoto anche al retry
                else:
                    logger.debug("Edge vuoto al primo colpo, recuperato al retry")
        except Exception as e:
            pcm = _fallback_sapi(text, e)
        if pcm is None:
            return None
    # La prima frase del ciclo e' gia' misurata da primo_audio: qui conta la
    # pausa tra una frase e l'altra.
    if "primo_audio" in state.timing:
        wait = time.perf_counter() - t0
        state.timing["attesa_sintesi_max"] = max(wait, state.timing.get("attesa_sintesi_max", 0.0))
    if len(pcm) == 0:
        return None
    return _apply_voice_effect(pcm)


# --- API pubblica della coda TTS -------------------------------------------
def avvia_sintesi(text):
    """Avvia subito la sintesi Edge in background; il PCM si ritira con pcm_sintesi()."""
    return asyncio.run_coroutine_threadsafe(_synth_coro(text), _loop)


def pcm_sintesi(text, fut):
    """PCM int16 (con effetto voce) della sintesi avviata, None se interrotta.
    Per chi non suona sugli altoparlanti del PC (il server web)."""
    return _wait_pcm(text, fut)


def say(text, done=None, timeout=None):
    """Avvia subito la sintesi e accoda la frase; blocca solo se la coda e' piena."""
    fut = avvia_sintesi(text)
    try:
        state.tts_queue.put((text, fut, done), timeout=timeout)
    except queue.Full:
        fut.cancel()
        raise


def speak_blocking(text):
    """Accoda una frase e ATTENDE che sia pronunciata (usato dalle conferme vocali)."""
    done = threading.Event()
    try:
        say(text, done, timeout=5.0)
        done.wait(timeout=60.0)
    except Exception as e:
        logger.error(f"Errore riproduzione conferma vocale: {e}", exc_info=True)


def drain_pending():
    """Scarta il TTS non ancora pronunciato (es. dopo un barge-in). Chiamata a
    inizio di ogni ciclo: qui si azzera anche l'aggancio della voce, cosi' il
    turno nuovo riparte provando Edge."""
    global _fallback_warned, _sapi_latched
    _sapi_latched = False
    _fallback_warned = False
    while True:
        try:
            _text, fut, done = state.tts_queue.get_nowait()
        except queue.Empty:
            return
        if fut is not None:
            fut.cancel()
        if done is not None:
            done.set()


# --- Worker persistente e avvio ---------------------------------------------
def _worker(stream):
    """Loop del thread TTS: pesca dalla coda, sintetizza/attende e scrive sullo
    stream audio. Coda: (testo, future della sintesi, evento done);
    (None, None, done) = flush (nessuna sintesi, solo sblocca done)."""
    block = config.EDGE_SAMPLE_RATE // 10
    try:
        while True:
            try:
                text, fut, done = state.tts_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if text is None or state.stop_event.is_set():
                    continue
                chunk = _wait_pcm(text, fut)
                if chunk is None or state.stop_event.is_set():
                    continue
                state.timing.setdefault("primo_audio", time.perf_counter())
                if state.muted:
                    continue
                # Scrittura a blocchi da 0.1 s: barge-in reattivo anche a
                # meta' frase (stream.write blocca tutto il buffer).
                for i in range(0, len(chunk), block):
                    if state.stop_event.is_set() or state.muted:
                        break
                    b = chunk[i:i + block]
                    state.tts_level = float(np.sqrt(np.mean((b.astype(np.float32) / 32768.0) ** 2)))
                    stream.write(b)
            except Exception as e:
                logger.error(f"Errore TTS: {e}")
            finally:
                if fut is not None:
                    fut.cancel()  # no-op se gia' conclusa
                state.tts_level = 0.0
                if done is not None:
                    done.set()
    finally:
        try:
            stream.close()
        except Exception:
            pass


def start_worker():
    """Apre lo stream di uscita e avvia il worker TTS persistente (una volta, da main())."""
    stream = sd.OutputStream(samplerate=config.EDGE_SAMPLE_RATE, channels=1, dtype='int16')
    stream.start()  # fallisce subito, invece di appendere ogni ciclo, se manca l'audio
    threading.Thread(target=_worker, args=(stream,), daemon=True).start()
