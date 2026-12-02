"""Motore voce Gemini Live: un solo modello ascolta l'audio e risponde a voce,
al posto di Whisper -> DeepSeek -> Edge (config.MOTORE_VOCE).

La sessione resta aperta fra un turno e l'altro (aprirla costa ~0,6-1 s) e si
riapre da sola se cade; una sessione nuova riceve gli ultimi turni della
history condivisa, cosi' Live e pipeline classica si passano il filo del
discorso. Tool, memoria ed effetto PDA sono gli stessi del motore classico.

Uso: avvia(audio16=...) o avvia(testo=...) -> iteratore di eventi
  ("utente", trascrizione finora) | ("testo", pezzo detto) | ("audio", PCM int16 24 kHz con effetto)
Solleva LiveGiu se fallisce prima del primo audio: chi chiama ripiega sul classico."""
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
from ..tools.dispatcher import ATTESA as _ATTESA, GIORNI as _GIORNI, esegui_tool as _esegui_tool
from ..tools.tools import AVAILABLE_TOOLS, TOOLS_SCHEMA, memoria_prompt
from . import apprendimento, pensa
from .history import ConversationManager

history = ConversationManager(config.SYSTEM_PROMPT)

AVAILABLE_TOOLS["pensaci_bene"] = pensa.pensaci_bene  # solo Live lo dichiara al modello
_ATTESA_PRIMO_AUDIO = 40.0   # oltre, il turno e' considerato perso (pensaci_bene compreso)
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
    cfg = {"response_modalities": ["AUDIO"],
           "system_instruction": config.SYSTEM_PROMPT + memoria_prompt(),
           "tools": [{"function_declarations": dichiarazioni}],
           "speech_config": {"voice_config": {"prebuilt_voice_config": {"voice_name": config.LIVE_VOCE}}},
           "input_audio_transcription": {}, "output_audio_transcription": {},
           # Finestra scorrevole: la sessione non muore quando il contesto si riempie.
           "context_window_compression": {"sliding_window": {}},
           # Session resumption: mantiene stato e contesto fra riconnessioni / GoAway.
           "session_resumption": {"handle": resume_handle} if resume_handle else {},
           # La fine della frase la decide UNO (Silero VAD) e l'audio arriva senza silenzio finale.
           "realtime_input_config": {"automatic_activity_detection": {"disabled": True}}}
    if not resume_handle:
        cfg["history_config"] = {"initial_history_in_client_content": True}
    if "extended-thinking" in config.LIVE_MODEL:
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
        turni = [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                 for m in history.messages[1:]
                 if m["role"] in ("user", "assistant") and m.get("content") and not m.get("tool_calls")]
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


async def _turno(audio16, testo, eventi):
    """Un turno sulla sessione: eventi in coda, ('fine', (sentito, detto)) alla fine."""
    global _turno_lock, _ultimo_uso
    _turno_lock = _turno_lock or asyncio.Lock()
    async with _turno_lock:
        _ultimo_uso = time.monotonic()
        for tentativo in (1, 2):  # sessione scaduta fra un turno e l'altro: si riapre una volta
            try:
                if _sessione is None:
                    await _apri()
                await _manda(audio16, testo)
                break
            except Exception:
                await _chiudi()
                if tentativo == 2:
                    raise
        from google.genai import types
        fx, sentito, detto, attesi, parlato = tts._EffettoVoce(), [], [], 1, False
        pending_tools: dict[str, asyncio.Task] = {}

        async def _esegui_e_rispondi(fc):
            tc = {"function": {"name": fc.name, "arguments": json.dumps(fc.args or {})}}
            risultato = await asyncio.to_thread(_esegui_tool, tc)
            if _sessione is not None:
                await _sessione.send_tool_response(
                    function_responses=[
                        types.FunctionResponse(
                            id=fc.id,
                            name=fc.name,
                            response={"result": risultato},
                            scheduling=types.FunctionResponseScheduling.WHEN_IDLE,
                        )
                    ]
                )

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
                            if t is not None and not t.done():
                                t.cancel()
                                attesi = max(0, attesi - 1)
                    if r.tool_call:
                        if not parlato:  # tool lento e ancora nessuna parola: battuta d'attesa
                            for fc in r.tool_call.function_calls:
                                battuta = _battuta(fc.name)
                                if battuta is not None:
                                    eventi.put(("audio", fx.processa(battuta)))
                                    parlato = True
                                    break
                        for fc in r.tool_call.function_calls:
                            attesi += 1
                            task = asyncio.create_task(_esegui_e_rispondi(fc))
                            pending_tools[fc.id] = task
                            task.add_done_callback(lambda _t, fid=fc.id: pending_tools.pop(fid, None))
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
                        attesi = max(0, attesi - 1)
                        break
                else:
                    raise ConnectionError("sessione Live chiusa a meta' turno")
        except BaseException:
            await _chiudi()  # interrotto o rotto: la prossima volta si riparte da una sessione pulita
            raise
        finally:
            for t in list(pending_tools.values()):
                if not t.done():
                    t.cancel()
            pending_tools.clear()
        eventi.put(("audio", fx.processa(np.zeros(0, np.int16), fine=True)))
        eventi.put(("fine", ("".join(sentito).strip() or (testo or ""), "".join(detto).strip())))


async def _turno_stream(chunk_queue, eventi):
    """Turno in streaming reale: invia i chunk PCM da chunk_queue mentre Live gia' riceve."""
    global _turno_lock, _ultimo_uso
    _turno_lock = _turno_lock or asyncio.Lock()
    async with _turno_lock:
        _ultimo_uso = time.monotonic()
        for tentativo in (1, 2):
            try:
                if _sessione is None:
                    await _apri()
                ora = datetime.now()
                quando = f"[{_GIORNI[ora.weekday()]} {ora:%d/%m/%Y}, ore {ora:%H:%M}]"
                await _sessione.send_client_content(
                    turns=[{"role": "user", "parts": [{"text": quando}]}],
                    turn_complete=False,
                )
                await _sessione.send_realtime_input(activity_start={})
                break
            except Exception:
                await _chiudi()
                if tentativo == 2:
                    raise

        from google.genai import types
        fx, sentito, detto, attesi, parlato = tts._EffettoVoce(), [], [], 1, False
        pending_tools: dict[str, asyncio.Task] = {}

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

        async def _esegui_e_rispondi(fc):
            tc = {"function": {"name": fc.name, "arguments": json.dumps(fc.args or {})}}
            risultato = await asyncio.to_thread(_esegui_tool, tc)
            if _sessione is not None:
                await _sessione.send_tool_response(
                    function_responses=[
                        types.FunctionResponse(
                            id=fc.id,
                            name=fc.name,
                            response={"result": risultato},
                            scheduling=types.FunctionResponseScheduling.WHEN_IDLE,
                        )
                    ]
                )

        sender_task = asyncio.create_task(_invia_stream())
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
                            if t is not None and not t.done():
                                t.cancel()
                                attesi = max(0, attesi - 1)
                    if r.tool_call:
                        if not parlato:
                            for fc in r.tool_call.function_calls:
                                battuta = _battuta(fc.name)
                                if battuta is not None:
                                    eventi.put(("audio", fx.processa(battuta)))
                                    parlato = True
                                    break
                        for fc in r.tool_call.function_calls:
                            attesi += 1
                            task = asyncio.create_task(_esegui_e_rispondi(fc))
                            pending_tools[fc.id] = task
                            task.add_done_callback(lambda _t, fid=fc.id: pending_tools.pop(fid, None))
                        continue
                    if r.go_away:
                        logger.info("[LIVE] il server chiude presto la sessione: si riprendera' con session_resumption")
                    sc = r.server_content
                    if sc is None:
                        continue
                    if sc.input_transcription and sc.input_transcription.text:
                        sentito.append(sc.input_transcription.text)
                        state.testo_utente = "".join(sentito).strip()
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
                        attesi = max(0, attesi - 1)
                        break
                else:
                    raise ConnectionError("sessione Live chiusa a meta' turno")
        except BaseException:
            await _chiudi()
            raise
        finally:
            if not sender_task.done():
                sender_task.cancel()
            await asyncio.gather(sender_task, return_exceptions=True)
            for t in list(pending_tools.values()):
                if not t.done():
                    t.cancel()
            pending_tools.clear()
        eventi.put(("audio", fx.processa(np.zeros(0, np.int16), fine=True)))
        eventi.put(("fine", ("".join(sentito).strip(), "".join(detto).strip())))


def _eventi(audio16, testo):
    """Generatore sincrono sugli eventi del turno; chiuderlo (o lo stop) annulla il turno."""
    q = queue.Queue()
    state.turno_utente += 1
    state.turno_tainted = False
    if testo:
        state.testo_utente = testo
    fut = asyncio.run_coroutine_threadsafe(_turno(audio16, testo, q), _loop)
    limite = time.monotonic() + _ATTESA_PRIMO_AUDIO
    try:
        while True:
            try:
                tipo, dato = q.get(timeout=0.05)
            except queue.Empty:
                if state.stop_event.is_set():
                    return
                if fut.done() and q.empty():
                    fut.result()  # rilancia l'errore del turno
                    raise ConnectionError("turno Live finito senza 'fine'")
                if time.monotonic() > limite:
                    raise TimeoutError("Live non risponde")
                continue
            if tipo == "fine":
                _registra(*dato)
                return
            limite = time.monotonic() + _ATTESA_PRIMO_AUDIO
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


def avvia(audio16=None, testo=None):
    """Iteratore degli eventi del turno, col primo audio gia' arrivato; LiveGiu se non arriva."""
    gen = _eventi(audio16, testo)
    prima = []
    try:
        for ev in gen:
            prima.append(ev)
            if ev[0] == "audio":
                return _riprendi(prima, gen)
    except Exception as e:
        logger.warning(f"[LIVE] turno fallito prima dell'audio ({e!r}): ripiego")
        raise LiveGiu(str(e)) from e
    if state.stop_event.is_set():
        return iter(prima)
    raise LiveGiu("nessun audio")


def _eventi_stream(chunk_queue):
    """Generatore sincrono sugli eventi del turno in streaming reale."""
    q = queue.Queue()
    state.turno_utente += 1
    state.turno_tainted = False
    fut = asyncio.run_coroutine_threadsafe(_turno_stream(chunk_queue, q), _loop)
    limite = time.monotonic() + _ATTESA_PRIMO_AUDIO
    try:
        while True:
            try:
                tipo, dato = q.get(timeout=0.05)
            except queue.Empty:
                if state.stop_event.is_set():
                    return
                if fut.done() and q.empty():
                    fut.result()
                    raise ConnectionError("turno Live stream finito senza 'fine'")
                if time.monotonic() > limite:
                    raise TimeoutError("Live stream non risponde")
                continue
            if tipo == "fine":
                _registra(*dato)
                return
            limite = time.monotonic() + _ATTESA_PRIMO_AUDIO
            yield tipo, dato
    finally:
        if not fut.done():
            fut.cancel()


def avvia_stream(chunk_queue):
    """Avvia un turno Live in streaming audio continuo da chunk_queue (int16 @ 16 kHz, None=fine)."""
    gen = _eventi_stream(chunk_queue)
    prima = []
    try:
        for ev in gen:
            prima.append(ev)
            if ev[0] == "audio":
                return _riprendi(prima, gen)
    except Exception as e:
        logger.warning(f"[LIVE] turno stream fallito prima dell'audio ({e!r})")
        raise LiveGiu(str(e)) from e
    if state.stop_event.is_set():
        return iter(prima)
    raise LiveGiu("nessun audio")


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
        await _sessione.send_realtime_input(
            video=types.Blob(data=jpeg_bytes, mime_type=mime_type)
        )
        return True

    try:
        fut = asyncio.run_coroutine_threadsafe(_send(), _loop)
        return bool(fut.result(timeout=timeout))
    except Exception as e:
        logger.warning(f"[LIVE] invio frame immagine fallito: {e}")
        return False
