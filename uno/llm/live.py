"""Motore voce Gemini 4 Live: un solo modello ascolta l'audio e risponde a voce.

La sessione resta aperta fra un turno e l'altro (aprirla costa ~0,6-1 s) e si
riapre da sola se cade; una sessione nuova riceve gli ultimi turni della
history condivisa.

Uso: avvia(audio16=...) o avvia(testo=...) o avvia_stream(chunk_queue=...) -> iteratore di eventi
  ("utente", trascrizione finora) | ("testo", pezzo detto) | ("audio", PCM int16 24 kHz con effetto)
Solleva LiveGiu se fallisce prima del primo audio."""
import asyncio
import hashlib
import os
import random
import json
import queue
import threading
import time
from datetime import datetime

import numpy as np

from .. import config
from ..audio import tts
from ..core import state
from ..logging_setup import conv_logger, logger
from ..tools.dispatcher import ATTESA as _ATTESA, GIORNI as _GIORNI, esegui_tool_strutturato as _esegui_tool
from ..tools.tools import AVAILABLE_TOOLS, TOOLS_SCHEMA, memoria_prompt
from . import apprendimento, pensa
from .history import ConversationManager

history = ConversationManager(config.SYSTEM_PROMPT)

AVAILABLE_TOOLS["pensaci_bene"] = pensa.pensaci_bene  # solo Live lo dichiara al modello
_ATTESA_PRIMO_AUDIO = 40.0   # oltre, il turno e' considerato perso (turni normali)
_ATTESA_TOOL_LENTO = 120.0   # soglia estesa mentre ci sono tool lenti pendenti (es. pensaci_bene)
_PAUSA_GRUPPO = 0.3          # se manca turn_complete, quanto aspettare altre tool call
_MAX_IN_PROGRESS = 90.0      # col thinking il modello puo' dire "riprovo" all'infinito senza chiudere
# Battute d'attesa dette con la voce di Live: generate una volta e salvate, perche'
# mentre un tool lavora il modello tace (con Hydrogen anche 20 s).
_DIR_ATTESE = os.path.join(config.DATA_DIR, "attese_live")
_generazione = None  # Future della generazione in corso, o None

_loop = asyncio.new_event_loop()
threading.Thread(target=_loop.run_forever, daemon=True, name="uno-live").start()
_sessione = None   # sessione Live aperta, o None
_apertura = None   # context manager di connect(), per chiuderla
_turno_lock = None  # asyncio.Lock creato nel loop: un turno alla volta sulla sessione
_ultimo_uso = 0.0  # timestamp monotono dell'ultimo utilizzo della sessione Live
_resume_handle = None  # handle di session_resumption per riconnessioni trasparenti


class LiveGiu(Exception):
    """Live non ha dato audio: il turno va rifatto col motore classico."""


def disponibile():
    return bool(config.GEMINI_API_KEY)


def _config(resume_handle=None):
    dichiarazioni = [
        {"name": f["name"], "description": f.get("description", ""), "behavior": "NON_BLOCKING",
         **({"parameters": f["parameters"]} if f.get("parameters", {}).get("properties") else {})}
        for f in (t["function"] for t in TOOLS_SCHEMA)] + [{**pensa.DICHIARAZIONE, "behavior": "NON_BLOCKING"}]
    input_transcription = (
        {"custom_vocabulary": list(config.LIVE_CUSTOM_VOCABULARY)}
        if config.LIVE_CUSTOM_VOCABULARY
        else {}
    )
    cfg = {"response_modalities": ["AUDIO"],
           "system_instruction": config.SYSTEM_PROMPT + memoria_prompt(),
           "tools": [{"function_declarations": dichiarazioni}],
           "speech_config": {"voice_config": {"prebuilt_voice_config": {"voice_name": config.LIVE_VOCE}}},
           "input_audio_transcription": input_transcription, "output_audio_transcription": {},
           # Finestra scorrevole: la sessione non muore quando il contesto si riempie.
           "context_window_compression": {"sliding_window": {}},
           # Session resumption: mantiene stato e contesto fra riconnessioni / GoAway.
           "session_resumption": {"handle": resume_handle} if resume_handle else {},
           # La fine della frase la decide UNO (Silero VAD) e l'audio arriva senza silenzio finale.
           "realtime_input_config": {"automatic_activity_detection": {"disabled": True}}}
    # Su gemini-4-live history_config fa prendere il primo messaggio testuale per storia: nessuna risposta.
    if not resume_handle and "gemini-4-live" not in config.LIVE_MODEL:
        cfg["history_config"] = {"initial_history_in_client_content": True}
    if config.LIVE_THINKING and ("gemini-4-live" in config.LIVE_MODEL or "extended-thinking" in config.LIVE_MODEL):
        cfg["thinking_config"] = {"thinking_level": config.LIVE_THINKING}
    return cfg


async def _apri():
    global _sessione, _apertura, _ultimo_uso, _resume_handle
    from google import genai
    t0 = time.perf_counter()
    # Live sta solo su v1beta: col default dell'SDK 3.x la connessione da' 404.
    client = genai.Client(api_key=config.GEMINI_API_KEY, http_options={"api_version": "v1beta"})
    resuming = bool(_resume_handle)
    try:
        _apertura = client.aio.live.connect(model=config.LIVE_MODEL, config=_config(_resume_handle))
        _sessione = await _apertura.__aenter__()
    except Exception:
        if not resuming:
            raise
        logger.info("[LIVE] handle session_resumption scaduto: apro sessione nuova")
        _resume_handle = None
        resuming = False
        _apertura = client.aio.live.connect(model=config.LIVE_MODEL, config=_config(None))
        _sessione = await _apertura.__aenter__()
    _ultimo_uso = time.monotonic()
    if not resuming:
        state.reset_taint()
        turni = [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                 for m in history.messages[1:]
                 if m["role"] in ("user", "assistant") and m.get("content")]
        if turni[-config.LIVE_STORIA_MESSAGGI:]:
            await _sessione.send_client_content(turns=turni[-config.LIVE_STORIA_MESSAGGI:], turn_complete=False)
    logger.info(f"[LIVE] sessione {'ripresa' if resuming else 'aperta'} in {time.perf_counter() - t0:.2f}s ({config.LIVE_MODEL})")


async def _chiudi():
    global _sessione, _apertura
    a = _apertura
    _sessione = _apertura = None
    if a is not None:
        try:
            await a.__aexit__(None, None, None)
        except Exception:
            pass


async def _manda(audio16, testo):
    ora = datetime.now()
    quando = f"[{_GIORNI[ora.weekday()]} {ora:%d/%m/%Y}, ore {ora:%H:%M}]"
    if testo:
        await _sessione.send_client_content(
            turns=[{"role": "user", "parts": [{"text": f"{testo}\n{quando}"}]}], turn_complete=True)
        return
    await _sessione.send_client_content(turns=[{"role": "user", "parts": [{"text": quando}]}],
                                        turn_complete=False)
    from google.genai import types
    await _sessione.send_realtime_input(activity_start={})
    for i in range(0, len(audio16), 8000):  # registrazione gia' completa: blocchi da 0,5 s senza pause
        await _sessione.send_realtime_input(
            audio=types.Blob(data=audio16[i:i + 8000].tobytes(), mime_type="audio/pcm;rate=16000"))
    await _sessione.send_realtime_input(activity_end={})


async def _turno(eventi, audio16=None, testo=None, chunk_queue=None, tools_attivi=None):
    """Un turno sulla sessione (buffer o streaming): eventi in coda, ('fine', (sentito, detto)) alla fine."""
    global _turno_lock, _ultimo_uso
    _turno_lock = _turno_lock or asyncio.Lock()
    async with _turno_lock:
        _ultimo_uso = time.monotonic()
        for tentativo in (1, 2):  # sessione scaduta fra un turno e l'altro: si riapre una volta
            try:
                if _sessione is None:
                    await _apri()
                if chunk_queue is not None:
                    ora = datetime.now()
                    quando = f"[{_GIORNI[ora.weekday()]} {ora:%d/%m/%Y}, ore {ora:%H:%M}]"
                    await _sessione.send_client_content(
                        turns=[{"role": "user", "parts": [{"text": quando}]}],
                        turn_complete=False,
                    )
                    await _sessione.send_realtime_input(activity_start={})
                else:
                    await _manda(audio16, testo)
                break
            except Exception:
                await _chiudi()
                if tentativo == 2:
                    raise

        from google.genai import types
        fx, sentito, detto, attesi, parlato = tts._EffettoVoce(), [], [], 1, False
        pending_tools: dict[str, asyncio.Task] = {}  # id -> esecuzione, finche' la risposta non parte
        nomi: dict[str, str] = {}
        gruppo_chiuso = asyncio.Event()  # turn_complete dopo le tool call: il gruppo e' completo
        invio = None
        inizio = time.monotonic()

        async def _invia_stream():
            while not state.stop_event.is_set():
                try:
                    chunk = await asyncio.to_thread(chunk_queue.get, True, 0.05)
                except queue.Empty:
                    continue
                if chunk is None:
                    break
                pcm = np.asarray(chunk, dtype=np.int16).reshape(-1)
                if len(pcm) > 0 and _sessione is not None:
                    await _sessione.send_realtime_input(
                        audio=types.Blob(data=pcm.tobytes(), mime_type="audio/pcm;rate=16000")
                    )
            if _sessione is not None:
                await _sessione.send_realtime_input(activity_end={})

        # shortcut: un tool veloce aspetta il piu' lento del gruppo; da rifare (vedi HANDOFF.md, 'Toppe e debiti').
        async def _rispondi():
            """Un'unica risposta per le tool call chiamate insieme: mandate una a una, il modello
            risponde alla prima inventando le altre e poi ripete tutto."""
            nonlocal attesi
            while pending_tools:
                await asyncio.wait(list(pending_tools.values()))
                try:
                    await asyncio.wait_for(gruppo_chiuso.wait(), _PAUSA_GRUPPO)
                except TimeoutError:
                    pass
                if not all(t.done() for t in pending_tools.values()):
                    continue
                gruppo = list(pending_tools.items())
                if not gruppo or _sessione is None:
                    return
                # niente 'scheduling': col thinking attivo il server lo rifiuta
                def _payload(res):
                    return res if isinstance(res, dict) else {"status": "ok", "retryable": False, "result": str(res)}

                risposte = [types.FunctionResponse(
                    id=fid, name=nomi[fid],
                    response={"status": "error", "retryable": False, "result": f"Errore: {t.exception()}"}
                    if t.exception()
                    else _payload(t.result()))
                    for fid, t in gruppo]
                attesi += 1  # prima di togliere le pendenti: il turno non deve chiudersi nel mezzo
                await _sessione.send_tool_response(function_responses=risposte)
                for fid, _ in gruppo:
                    pending_tools.pop(fid, None)
                if not pending_tools and tools_attivi is not None:
                    tools_attivi.clear()

        sender_task = asyncio.create_task(_invia_stream()) if chunk_queue is not None else None
        try:
            while attesi > 0 or pending_tools:
                async for r in _sessione.receive():
                    if getattr(r, "session_resumption_update", None):
                        upd = r.session_resumption_update
                        if getattr(upd, "resumable", False) and getattr(upd, "new_handle", None):
                            global _resume_handle
                            _resume_handle = upd.new_handle
                    if getattr(r, "tool_call_cancellation", None):
                        for cid in (r.tool_call_cancellation.ids or ()):
                            t = pending_tools.pop(cid, None)
                            if t is not None:
                                t.cancel()
                        if not pending_tools and tools_attivi is not None:
                            tools_attivi.clear()
                    if r.tool_call:
                        if not parlato:  # tool lento e ancora nessuna parola: battuta d'attesa
                            for fc in r.tool_call.function_calls:
                                battuta = _battuta(fc.name)
                                if battuta is not None:
                                    eventi.put(("audio", fx.processa(battuta)))
                                    parlato = True
                                    break
                        gruppo_chiuso.clear()
                        for fc in r.tool_call.function_calls:
                            tc = {"function": {"name": fc.name, "arguments": json.dumps(fc.args or {})}}
                            nomi[fc.id] = fc.name
                            pending_tools[fc.id] = asyncio.create_task(asyncio.to_thread(_esegui_tool, tc))
                        if pending_tools and tools_attivi is not None:
                            tools_attivi.set()
                        if invio is None or invio.done():
                            invio = asyncio.create_task(_rispondi())
                        continue
                    if r.go_away:
                        logger.info("[LIVE] il server chiude presto la sessione: si riprendera' con session_resumption")
                    sc = r.server_content
                    if sc is None:
                        continue
                    if sc.input_transcription and sc.input_transcription.text:
                        sentito.append(sc.input_transcription.text)
                        state.testo_utente = "".join(sentito).strip()  # per il tool 'conferma'
                        eventi.put(("utente", state.testo_utente))
                    if sc.model_turn:
                        for p in sc.model_turn.parts:
                            if p.inline_data and p.inline_data.data:
                                eventi.put(("audio", fx.processa(np.frombuffer(p.inline_data.data, np.int16))))
                                parlato = True
                    if sc.output_transcription and sc.output_transcription.text:
                        detto.append(sc.output_transcription.text)
                        eventi.put(("testo", sc.output_transcription.text))
                    if sc.turn_complete:
                        gruppo_chiuso.set()
                    # Col thinking turn_complete chiude solo la singola frase: la fine vera e' IDLE.
                    stato = getattr(sc, "interaction_status", None)
                    stato = getattr(stato, "value", stato)
                    if stato == "IDLE":
                        attesi = 0
                        break
                    if stato == "IN_PROGRESS":
                        if sc.turn_complete and time.monotonic() - inizio > _MAX_IN_PROGRESS:
                            raise TimeoutError("Live resta IN_PROGRESS")
                        continue
                    if sc.turn_complete:
                        attesi = max(0, attesi - 1)
                        break
                else:
                    raise ConnectionError("sessione Live chiusa a meta' turno")
        except BaseException:
            await _chiudi()  # interrotto o rotto: la prossima volta si riparte da una sessione pulita
            raise
        finally:
            if tools_attivi is not None:
                tools_attivi.clear()
            if sender_task is not None:
                if not sender_task.done():
                    sender_task.cancel()
                await asyncio.gather(sender_task, return_exceptions=True)
            for t in [invio, *pending_tools.values()]:
                if t is not None and not t.done():
                    t.cancel()
            pending_tools.clear()
            _ultimo_uso = time.monotonic()
        eventi.put(("audio", fx.processa(np.zeros(0, np.int16), fine=True)))
        eventi.put(("fine", ("".join(sentito).strip() or (testo or ""), "".join(detto).strip())))


def _eventi(audio16=None, testo=None, chunk_queue=None):
    """Generatore sincrono sugli eventi del turno; chiuderlo (o lo stop) annulla il turno."""
    q = queue.Queue()
    state.turno_utente += 1
    mio_turno = state.turno_utente
    state.testo_utente = testo or ""
    state.tainted_outbound_count = 0
    tools_attivi = threading.Event()
    fut = asyncio.run_coroutine_threadsafe(
        _turno(q, audio16=audio16, testo=testo, chunk_queue=chunk_queue, tools_attivi=tools_attivi), _loop
    )
    ultimo_ev = time.monotonic()
    try:
        while True:
            try:
                tipo, dato = q.get(timeout=0.05)
            except queue.Empty:
                if state.stop_event.is_set() or state.turno_utente != mio_turno:
                    return
                if fut.done() and q.empty():
                    fut.result()  # rilancia l'errore del turno
                    raise ConnectionError("turno Live finito senza 'fine'")
                attesa_max = _ATTESA_TOOL_LENTO if tools_attivi.is_set() else _ATTESA_PRIMO_AUDIO
                if time.monotonic() - ultimo_ev > attesa_max:
                    raise TimeoutError("Live non risponde")
                continue
            if state.stop_event.is_set() or state.turno_utente != mio_turno:
                return
            if tipo == "fine":
                _registra(*dato)
                return
            ultimo_ev = time.monotonic()
            yield tipo, dato
    finally:
        if not fut.done():
            fut.cancel()


def _registra(sentito, detto):
    """Turno concluso: nella history condivisa, nei log e all'apprendimento."""
    if not sentito:
        return
    history.add_user(sentito)
    conv_logger.info(f"UTENTE: {sentito} (modello={config.LIVE_MODEL})")
    if detto:
        history.add_assistant(detto)
        conv_logger.info(f"UNO: {detto}")
        apprendimento.registra_turno(sentito, detto, tainted=state.turno_tainted)
    history.trim()


def _avvia_gen(gen, label):
    """Consuma fino al primo chunk audio e restituisce l'iteratore; LiveGiu se non arriva."""
    prima = []
    try:
        for ev in gen:
            prima.append(ev)
            if ev[0] == "audio":
                return _riprendi(prima, gen)
    except Exception as e:
        logger.warning(f"[LIVE] {label} fallito prima dell'audio ({e!r}): ripiego")
        raise LiveGiu(str(e)) from e
    if state.stop_event.is_set():
        return iter(prima)
    raise LiveGiu("nessun audio")


def avvia(audio16=None, testo=None):
    """Iteratore degli eventi del turno, col primo audio gia' arrivato; LiveGiu se non arriva."""
    return _avvia_gen(_eventi(audio16=audio16, testo=testo), "turno")


def avvia_stream(chunk_queue):
    """Avvia un turno Live in streaming audio continuo da chunk_queue (int16 @ 16 kHz, None=fine)."""
    return _avvia_gen(_eventi(chunk_queue=chunk_queue), "turno stream")


def _riprendi(prima, gen):
    """Gli eventi gia' letti, poi il resto; chiuderlo chiude il turno (non come itertools.chain)."""
    try:
        yield from prima
        yield from gen
    finally:
        gen.close()


def solo_audio(eventi):
    """Solo i blocchi audio degli eventi; chiuderlo chiude anche il turno."""
    try:
        for tipo, dato in eventi:
            if tipo == "audio":
                yield dato
    finally:
        eventi.close()


def _file_battuta(frase):
    return os.path.join(_DIR_ATTESE, f"{config.LIVE_VOCE}_{hashlib.md5(frase.encode()).hexdigest()[:12]}.pcm")


def _battuta(tool):
    """PCM grezzo (24 kHz) di una battuta d'attesa gia' generata per 'tool', o None."""
    pronte = [f for f in map(_file_battuta, _ATTESA.get(tool, [])) if os.path.exists(f)]
    return np.fromfile(random.choice(pronte), np.int16) if pronte else None


async def _genera_battute():
    """Fa dire a Live, una per una, le battute che mancano, su una sessione a parte."""
    from google import genai
    mancanti = [f for frasi in _ATTESA.values() for f in frasi if not os.path.exists(_file_battuta(f))]
    if not mancanti:
        return
    os.makedirs(_DIR_ATTESE, exist_ok=True)
    client = genai.Client(api_key=config.GEMINI_API_KEY, http_options={"api_version": "v1beta"})
    cfg = {"response_modalities": ["AUDIO"],
           "speech_config": {"voice_config": {"prebuilt_voice_config": {"voice_name": config.LIVE_VOCE}}},
           "system_instruction": "Sei la voce di Uno, un'IA ironica e sicura di se'. Ripeti ESATTAMENTE il testo "
                                 "tra virgolette, con naturalezza e un filo di ironia, senza aggiungere altro."}
    async with client.aio.live.connect(model=config.LIVE_MODEL, config=cfg) as s:
        for frase in mancanti:
            await s.send_client_content(turns=[{"role": "user", "parts": [{"text": f"«{frase}»"}]}],
                                        turn_complete=True)
            pcm = []
            async for r in s.receive():
                sc = r.server_content
                if sc and sc.model_turn:
                    pcm += [p.inline_data.data for p in sc.model_turn.parts if p.inline_data and p.inline_data.data]
                if sc and sc.turn_complete:
                    break
            if pcm:
                with open(_file_battuta(frase), "wb") as f:
                    f.write(b"".join(pcm))
    logger.info(f"[LIVE] battute d'attesa generate: {len(mancanti)}")


def prepara():
    """Apre la sessione in anticipo (avvio, tocco del widget), se non c'e' gia';
    alla prima occasione genera in sottofondo le battute d'attesa che mancano."""
    global _generazione
    if not disponibile():
        return
    if _generazione is None:
        _generazione = asyncio.run_coroutine_threadsafe(_genera_battute(), _loop)
        _generazione.add_done_callback(
            lambda f: f.exception() and logger.warning(f"[LIVE] battute d'attesa non generate: {f.exception()!r}"))

    async def _p():
        global _turno_lock
        _turno_lock = _turno_lock or asyncio.Lock()
        async with _turno_lock:
            if _sessione is None:
                try:
                    await _apri()
                except Exception as e:
                    logger.warning(f"[LIVE] apertura anticipata fallita: {e!r}")
    asyncio.run_coroutine_threadsafe(_p(), _loop)


def chiudi(timeout=2.0):
    """Chiude la sessione Live aperta (thread-safe, per idle timeout o shutdown)."""
    if _sessione is None and _apertura is None:
        return
    try:
        fut = asyncio.run_coroutine_threadsafe(_chiudi(), _loop)
        fut.result(timeout=timeout)
    except Exception:
        pass


def chiudi_se_inattivo(max_idle_s):
    """Chiude la sessione Live se aperta e inattiva da almeno max_idle_s secondi."""
    if _sessione is None or max_idle_s <= 0:
        return False
    if _turno_lock is not None and _turno_lock.locked():
        return False
    if (time.monotonic() - _ultimo_uso) >= max_idle_s:
        logger.info(f"[LIVE] chiusura automatica dopo {max_idle_s}s di inattivita'")
        chiudi()
        return True
    return False


def sessione_attiva():
    """True se esiste una sessione Live aperta su cui inviare frame multimodali."""
    return _sessione is not None


def invia_immagine(jpeg_bytes, mime_type="image/jpeg", timeout=5.0):
    """Invia un frame JPEG direttamente nella sessione Live attiva (thread-safe)."""
    if _sessione is None or not jpeg_bytes:
        return False

    async def _send():
        from google.genai import types
        if _sessione is None:
            return False
        await _sessione.send_client_content(
            turns=[{"role": "user", "parts": [types.Part(inline_data=types.Blob(data=jpeg_bytes, mime_type=mime_type))]}],
            turn_complete=False,
        )
        return True

    try:
        fut = asyncio.run_coroutine_threadsafe(_send(), _loop)
        return bool(fut.result(timeout=timeout))
    except Exception as e:
        logger.warning(f"[LIVE] invio frame immagine fallito: {e}")
        return False
