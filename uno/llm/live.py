"""Motore voce Gemini 4 Live: un solo modello ascolta l'audio e risponde a voce.

La sessione resta aperta fra un turno e l'altro (aprirla costa ~0,6-1 s) e si
riapre da sola se cade; una sessione nuova riceve gli ultimi turni della
history.

Uso: avvia_stream(chunk_queue) -> iteratore di eventi
  ("utente", trascrizione finora) | ("testo", pezzo detto) | ("audio", PCM int16 24 kHz con effetto)
Solleva LiveGiu se fallisce prima del primo audio."""
import asyncio
from collections import deque
import hashlib
import os
import random
import json
import queue
import socket
import threading
import time
from datetime import datetime

import numpy as np

from .. import config, costi
from ..agent.worker import worker
from ..audio import tts
from ..core import state
from ..logging_setup import conv_logger, logger, metrica
from ..tools.dispatcher import (
    ATTESA as _ATTESA,
    GIORNI as _GIORNI,
    esegui_tool_strutturato as _esegui_tool,
    is_parallel_safe as _is_parallel_safe,
)
from ..tools.tools import AVAILABLE_TOOLS, TOOLS_SCHEMA, memoria_prompt
from . import apprendimento, pensa

history = deque(maxlen=config.LIVE_STORIA_MESSAGGI)  # ultimi messaggi {role, content}

AVAILABLE_TOOLS["pensaci_bene"] = pensa.pensaci_bene  # solo Live lo dichiara al modello
_ATTESA_PRIMO_AUDIO = 15.0   # oltre, il turno e' considerato perso (turni normali)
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
_chiave_errata = False  # la chiave Gemini e' stata rifiutata: inutile ritentare fino al riavvio
_contesto_lock = threading.Lock()
_contesto_pendente: list[str] = []


def accoda_contesto(testo: str) -> None:
    """Accoda contesto passivo da allegare al turno successivo senza interrompere Live."""
    t = str(testo or "").strip()
    if not t:
        return
    with _contesto_lock:
        _contesto_pendente.append(t)
        if len(_contesto_pendente) > 5:
            del _contesto_pendente[:-5]


def _consuma_contesto() -> str:
    with _contesto_lock:
        if not _contesto_pendente:
            return ""
        items = _contesto_pendente[:]
        _contesto_pendente.clear()
    return "\n".join(items)


class LiveGiu(Exception):
    """Live non ha dato audio: il turno va rifatto col motore classico."""


class ChiaveErrata(Exception):
    """Google ha rifiutato la chiave Gemini: ritentare non serve."""


_quota_fino_a = 0.0
_sessione_aperta_a = 0.0
_sessione_token = 0
_ultimo_contesto_inviato: str | None = None


def _contesto_pc_se_cambiato() -> str:
    """Ritorna '[CONTESTO PC] ...' solo se abilitato, popolato e diverso dall'ultimo inviato."""
    global _ultimo_contesto_inviato
    if not config.CONTEXT_TO_LIVE:
        return ""
    from ..daemon.context_watcher import contesto_breve

    riga = contesto_breve(state.pc_state)
    if not riga or riga == _ultimo_contesto_inviato:
        return ""
    _ultimo_contesto_inviato = riga
    return riga


def _componi_meta_turno(sistema: bool = False) -> str:
    """Compone il blocco metadati del turno (contesto PC se cambiato, coda live, timestamp)."""
    parts = []
    if not sistema:
        pc_ctx = _contesto_pc_se_cambiato()
        if pc_ctx:
            parts.append(pc_ctx)
    extra_ctx = _consuma_contesto()
    if extra_ctx:
        parts.append(extra_ctx)
    parts.append(_quando())
    return "\n".join(parts)


def disponibile():
    return bool(config.GEMINI_API_KEY) and not _chiave_errata and time.monotonic() >= _quota_fino_a and costi.sotto_tetto("live_tokens")


def motivo_non_disponibile():
    """Frase da dire a Giacomo quando Live non si puo' usare."""
    if not config.GEMINI_API_KEY:
        return "Chiave Gemini mancante: impossibile avviare Live."
    if _chiave_errata:
        return "La chiave Gemini non è valida: controlla GEMINI_API_KEY nel file .env e riavviami."
    if not state.rete_ok:
        return "Sono senza rete."
    if time.monotonic() < _quota_fino_a:
        return "Ho finito la quota di Gemini per ora."
    if not costi.sotto_tetto("live_tokens"):
        return "Tetto giornaliero dei token di Live raggiunto."
    return ""


def _e_errore_chiave(e: BaseException) -> bool:
    testo = str(e).lower()
    return any(k in testo for k in ("api key not valid", "api_key_invalid", "api key expired", "invalid api key"))


ERRORI_LIVE = {
    "rete": ("Sono senza rete.", "Senza rete", "avviso", True),
    "chiave": ("La chiave di Gemini non funziona.", "Chiave Gemini non valida", "errore", False),
    "quota": ("Ho finito la quota di Gemini per ora.", "Quota Gemini finita", "errore", False),
    "server": ("Google non risponde, riprovo.", "Google non risponde", "avviso", False),
    "altro": ("Qualcosa non va con Live, guarda il log.", "Errore Live", "errore", False),
}


def classifica_errore(e: BaseException) -> str:
    """Classifica un errore Live/WebSocket/HTTP in rete | chiave | quota | server | altro."""
    visti: set[int] = set()
    coda: list[BaseException] = [e]
    while coda:
        cur = coda.pop(0)
        if id(cur) in visti:
            continue
        visti.add(id(cur))
        for nxt in (getattr(cur, "__cause__", None), getattr(cur, "__context__", None)):
            if nxt is not None:
                coda.append(nxt)

        if _e_errore_chiave(cur):
            return "chiave"
        code = getattr(cur, "code", None) or getattr(cur, "status_code", None)
        if code is None:
            resp = getattr(cur, "response", None)
            code = getattr(resp, "status_code", None) if resp is not None else None
        if code in (401, 403, 1008):
            return "chiave"
        if code == 429:
            return "quota"
        if code == 1011 or (isinstance(code, int) and 500 <= code < 600):
            return "server"

        msg = str(cur).lower()
        if any(k in msg for k in ("resource_exhausted", "quota", "429", "rate limit")):
            return "quota"
        if any(k in msg for k in ("401", "403", "1008", "permission_denied", "unauthorized")):
            return "chiave"
        if any(k in msg for k in ("503", "500", "502", "504", "1011", "unavailable", "internal error", "overloaded", "live non risponde", "live resta in_progress")):
            return "server"
        if isinstance(cur, (ConnectionError, socket.gaierror, TimeoutError)) or any(
            k in msg for k in ("getaddrinfo", "network", "connection", "timed out", "unreachable", "dns", "offline")
        ):
            return "rete"
    return "altro"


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
    if config.LIVE_TEMPERATURE is not None:
        cfg["temperature"] = config.LIVE_TEMPERATURE
    if config.LIVE_THINKING:
        cfg["thinking_config"] = {"thinking_level": config.LIVE_THINKING}
    return cfg


async def _apri():
    global _sessione, _apertura, _ultimo_uso, _resume_handle, _sessione_aperta_a, _sessione_token
    from google import genai
    t0 = time.perf_counter()
    # Live sta solo su v1beta: col default dell'SDK 3.x la connessione da' 404.
    client = genai.Client(api_key=config.GEMINI_API_KEY, http_options={"api_version": "v1beta"})
    global _chiave_errata
    if _chiave_errata:
        raise ChiaveErrata("chiave Gemini rifiutata in precedenza")
    resuming = bool(_resume_handle)
    try:
        _apertura = client.aio.live.connect(model=config.LIVE_MODEL, config=_config(_resume_handle))
        _sessione = await _apertura.__aenter__()
    except Exception as e:
        if _e_errore_chiave(e):
            _chiave_errata = True
            logger.error(f"[LIVE] chiave Gemini rifiutata: {e}")
            raise ChiaveErrata(str(e)) from e
        if not resuming:
            raise
        logger.info("[LIVE] handle session_resumption scaduto: apro sessione nuova")
        _resume_handle = None
        resuming = False
        _apertura = client.aio.live.connect(model=config.LIVE_MODEL, config=_config(None))
        _sessione = await _apertura.__aenter__()
    _ultimo_uso = time.monotonic()
    _sessione_aperta_a = _ultimo_uso
    _sessione_token = 0
    if not resuming:
        # La contaminazione si azzera solo se la sessione parte davvero vuota: dopo
        # un'interruzione si rimanda la history, che puo' contenere dati esterni letti.
        # Il reset vero (azzera()) svuota la history e azzera la contaminazione a parte.
        if not history:
            state.reset_taint()
        turni = [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                 for m in list(history)]  # copia: _registra scrive da un altro thread
        if turni:
            await _sessione.send_client_content(turns=turni, turn_complete=False)
    logger.info(f"[LIVE] sessione {'ripresa' if resuming else 'aperta'} in {time.perf_counter() - t0:.2f}s ({config.LIVE_MODEL})")


async def _chiudi(dimentica=False):
    """Chiude la sessione; con dimentica=True scarta anche l'handle di ripresa, cosi' la
    prossima sessione e' nuova davvero (dopo un'interruzione o un reset)."""
    global _sessione, _apertura, _resume_handle, _sessione_aperta_a, _sessione_token, _ultimo_contesto_inviato
    a = _apertura
    _sessione = _apertura = None
    _ultimo_contesto_inviato = None
    if dimentica:
        _resume_handle = None
    if _sessione_aperta_a > 0:
        metrica(
            "live_sessione",
            durata=round(time.monotonic() - _sessione_aperta_a, 1),
            token_totali=_sessione_token,
        )
        _sessione_aperta_a = 0.0
        _sessione_token = 0
    if a is not None:
        try:
            await a.__aexit__(None, None, None)
        except Exception:
            pass


def _quando():
    ora = datetime.now()
    return f"[{_GIORNI[ora.weekday()]} {ora:%d/%m/%Y}, ore {ora:%H:%M}]"


async def _turno(eventi, testo=None, chunk_queue=None, tools_attivi=None, sistema=False, fine_parlato=None):
    """Un turno sulla sessione (testo/sistema o audio in streaming): eventi in coda, ('fine', (sentito, detto)) alla fine.

    In streaming il turno sul server parte solo col primo blocco di parlato: un ciclo
    di ascolto senza parole non apre nulla e non lascia tracce nel contesto."""
    global _turno_lock, _ultimo_uso, _sessione_token
    _turno_lock = _turno_lock or asyncio.Lock()
    async with _turno_lock:
        _ultimo_uso = time.monotonic()
        for tentativo in (1, 2):  # sessione scaduta fra un turno e l'altro: si riapre una volta
            try:
                if _sessione is None:
                    saved_outbound = state.tainted_outbound_count
                    await _apri()
                    if sistema:
                        state.tainted_outbound_count = saved_outbound
                if sistema:
                    state.mark_tainted("wyhiwr_result")
                if chunk_queue is None:
                    meta_quando = _componi_meta_turno(sistema=sistema)
                    await _sessione.send_client_content(
                        turns=[{"role": "user", "parts": [{"text": f"{testo}\n{meta_quando}"}]}], turn_complete=True)
                break
            except Exception as e:
                await _chiudi()
                if tentativo == 2 or isinstance(e, ChiaveErrata) or classifica_errore(e) in ("chiave", "quota"):
                    raise

        from google.genai import types
        fx, sentito, detto, attesi, parlato = tts._EffettoVoce(), [], [], 1, False
        turn_tokens = 0
        pending_tools: dict[str, asyncio.Task] = {}  # id -> esecuzione, finche' la risposta non parte
        nomi: dict[str, str] = {}
        gruppo_chiuso = asyncio.Event()  # turn_complete dopo le tool call: il gruppo e' completo
        invio = None
        inizio = time.monotonic()
        avviato = asyncio.Event()  # primo blocco di parlato inviato: il turno sul server e' aperto

        async def _invia_stream():
            try:
                while not state.stop_event.is_set():
                    try:
                        chunk = await asyncio.to_thread(chunk_queue.get, True, 0.05)
                    except queue.Empty:
                        continue
                    if chunk is None:
                        break
                    pcm = np.asarray(chunk, dtype=np.int16).reshape(-1)
                    if len(pcm) == 0 or _sessione is None:
                        continue
                    if not avviato.is_set():
                        meta_quando = _componi_meta_turno(sistema=sistema)
                        await _sessione.send_client_content(
                            turns=[{"role": "user", "parts": [{"text": meta_quando}]}], turn_complete=False)
                        await _sessione.send_realtime_input(activity_start={})
                        avviato.set()
                    for i in range(0, len(pcm), 512):
                        await _sessione.send_realtime_input(
                            audio=types.Blob(data=pcm[i:i + 512].tobytes(), mime_type="audio/pcm;rate=16000")
                        )
                if avviato.is_set() and _sessione is not None:
                    await _sessione.send_realtime_input(activity_end={})
            finally:
                if fine_parlato is not None:
                    fine_parlato.set()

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
                if not pending_tools:
                    state.tool_in_corso = False
                    if tools_attivi is not None:
                        tools_attivi.clear()

        sender_task = asyncio.create_task(_invia_stream()) if chunk_queue is not None else None
        try:
            if sender_task is not None:
                attesa_avvio = asyncio.create_task(avviato.wait())
                try:
                    await asyncio.wait({attesa_avvio, sender_task}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    attesa_avvio.cancel()
                if not avviato.is_set():
                    sender_task.result()  # rilancia un eventuale errore d'invio
                    attesi = 0  # nessun parlato: nessun turno sul server, niente da ricevere
            while attesi > 0 or pending_tools:
                async for r in _sessione.receive():
                    um = getattr(r, "usage_metadata", None)
                    tot = getattr(um, "total_token_count", None) if um is not None else None
                    if isinstance(tot, int) and tot > turn_tokens:
                        turn_tokens = tot
                    if getattr(r, "session_resumption_update", None):
                        upd = r.session_resumption_update
                        if getattr(upd, "resumable", False) and getattr(upd, "new_handle", None):
                            global _resume_handle
                            _resume_handle = upd.new_handle
                    if getattr(r, "tool_call_cancellation", None):
                        for cid in (r.tool_call_cancellation.ids or ()):
                            worker.cancel_call(cid)
                            t = pending_tools.pop(cid, None)
                            if t is not None:
                                t.cancel()
                        if not pending_tools:
                            state.tool_in_corso = False
                            if tools_attivi is not None:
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
                        fcs = list(r.tool_call.function_calls)
                        sicuri = [fc for fc in fcs if _is_parallel_safe(fc.name)]
                        sequenziali = [fc for fc in fcs if not _is_parallel_safe(fc.name)]

                        def _esegui_con_id(call_id, tc_item):
                            with worker.bind_call(call_id):
                                return _esegui_tool(tc_item)

                        if len(fcs) <= 1 or not sequenziali:
                            for fc in fcs:
                                tc = {"function": {"name": fc.name, "arguments": json.dumps(fc.args or {})}}
                                nomi[fc.id] = fc.name
                                pending_tools[fc.id] = asyncio.create_task(asyncio.to_thread(_esegui_con_id, fc.id, tc))
                        else:
                            async def _esegui_dopo(call_id, tc_item, deps):
                                if deps:
                                    await asyncio.wait(deps)
                                return await asyncio.to_thread(_esegui_con_id, call_id, tc_item)

                            deps: list[asyncio.Task] = []
                            for fc in sicuri:
                                tc = {"function": {"name": fc.name, "arguments": json.dumps(fc.args or {})}}
                                nomi[fc.id] = fc.name
                                t = asyncio.create_task(asyncio.to_thread(_esegui_con_id, fc.id, tc))
                                pending_tools[fc.id] = t
                                deps.append(t)
                            for fc in sequenziali:
                                tc = {"function": {"name": fc.name, "arguments": json.dumps(fc.args or {})}}
                                nomi[fc.id] = fc.name
                                t = asyncio.create_task(_esegui_dopo(fc.id, tc, list(deps)))
                                pending_tools[fc.id] = t
                                deps = [t]
                        if pending_tools:
                            state.tool_in_corso = True
                            if tools_attivi is not None:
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
        except BaseException as e:
            # Interrotto (barge-in, F8, stop) o scaduto: la generazione resta a meta' sul server e
            # riprendere quella sessione farebbe ripartire l'avanzo della risposta vecchia. Si
            # riparte da una sessione nuova con la history, dove il turno troncato e' gia' scritto.
            interrotto = isinstance(e, (asyncio.CancelledError, TimeoutError))
            if interrotto and ("".join(sentito).strip() or "".join(detto).strip()):
                if "".join(sentito).strip():
                    history.append({"role": "user", "content": "".join(sentito).strip()})
                if "".join(detto).strip():
                    history.append({"role": "assistant", "content": "".join(detto).strip() + " [interrotto]"})
            await _chiudi(dimentica=interrotto)
            raise
        finally:
            state.tool_in_corso = False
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
            if turn_tokens > 0:
                _sessione_token += turn_tokens
                costi.conta("live_tokens", turn_tokens)
        if parlato:  # la coda dell'effetto solo se c'e' stata voce: un turno vuoto resta senza audio
            eventi.put(("audio", fx.processa(np.zeros(0, np.int16), fine=True)))
        eventi.put(("fine", ("".join(sentito).strip() or (testo or ""), "".join(detto).strip())))


def _eventi(testo=None, chunk_queue=None, sistema=False):
    """Generatore sincrono sugli eventi del turno; chiuderlo (o lo stop) annulla il turno.

    L'attesa massima della risposta si conta dalla fine del parlato: un dettato lungo non scade."""
    q = queue.Queue()
    fine_parlato = threading.Event()
    if not sistema:
        state.turno_utente += 1
        state.testo_utente = testo or ""
        state.tainted_outbound_count = 0
    mio_turno = state.turno_utente
    tools_attivi = threading.Event()
    fut = asyncio.run_coroutine_threadsafe(
        _turno(q, testo=testo, chunk_queue=chunk_queue, tools_attivi=tools_attivi, sistema=sistema,
               fine_parlato=fine_parlato), _loop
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
                if chunk_queue is not None and not fine_parlato.is_set():
                    ultimo_ev = time.monotonic()  # Giacomo sta ancora parlando
                if time.monotonic() - ultimo_ev > attesa_max:
                    raise TimeoutError("Live non risponde")
                continue
            if state.stop_event.is_set() or state.turno_utente != mio_turno:
                return
            if tipo == "fine":
                _registra(*dato, sistema=sistema)
                return
            ultimo_ev = time.monotonic()
            yield tipo, dato
    finally:
        if not fut.done():
            fut.cancel()


def _registra(sentito, detto, sistema=False):
    """Turno concluso: nella history, nei log e all'apprendimento (i messaggi di sistema restano fuori)."""
    if sistema:
        if detto:
            history.append({"role": "assistant", "content": detto})
            conv_logger.info(f"UNO: {detto}")
        return
    if not sentito:
        return
    history.append({"role": "user", "content": sentito})
    conv_logger.info(f"UTENTE: {sentito} (modello={config.LIVE_MODEL})")
    if detto:
        history.append({"role": "assistant", "content": detto})
        conv_logger.info(f"UNO: {detto}")
    if detto or state.turno_tainted:
        risposta = "" if state.turno_tainted else detto
        apprendimento.registra_turno(sentito, risposta, tainted=False)


def _avvia_gen(gen, label):
    """Consuma fino al primo chunk audio e restituisce l'iteratore; LiveGiu se non arriva."""
    prima = []
    try:
        for ev in gen:
            prima.append(ev)
            if ev[0] == "audio":
                return _riprendi(prima, gen)
    except Exception as e:
        global _chiave_errata, _quota_fino_a
        tipo = classifica_errore(e)
        if tipo == "chiave":
            _chiave_errata = True
        elif tipo == "quota":
            _quota_fino_a = time.monotonic() + 600.0
        logger.warning(f"[LIVE] {label} fallito prima dell'audio ({tipo}, {e!r}): ripiego")
        err = LiveGiu(str(e))
        err.tipo = tipo
        raise err from e
    if state.stop_event.is_set():
        return iter(prima)
    raise LiveGiu("nessun audio")


def avvia_stream(chunk_queue):
    """Avvia un turno Live in streaming audio continuo da chunk_queue (int16 @ 16 kHz, None=fine)."""
    return _avvia_gen(_eventi(chunk_queue=chunk_queue), "turno stream")


def avvia_sistema(testo: str):
    """Avvia un turno di sistema su Live senza toccare turno_utente/testo_utente/history utente."""
    return _avvia_gen(_eventi(testo=testo, sistema=True), "turno sistema")


def _riprendi(prima, gen):
    """Gli eventi gia' letti, poi il resto; chiuderlo chiude il turno (non come itertools.chain)."""
    try:
        yield from prima
        yield from gen
    finally:
        gen.close()


def solo_audio(eventi):
    """Solo i blocchi audio degli eventi; aggiorna state.sottotitolo e chiude il turno alla fine."""
    azzerato = False
    try:
        for tipo, dato in eventi:
            if tipo == "testo" and dato:
                pezzo = str(dato)
                if not azzerato:
                    state.sottotitolo = pezzo
                    azzerato = True
                else:
                    state.sottotitolo += pezzo
                state.sottotitolo_ts = time.monotonic()
            elif tipo == "audio":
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


async def _chiudi_sicuro(dimentica=False):
    global _turno_lock
    _turno_lock = _turno_lock or asyncio.Lock()
    async with _turno_lock:
        await _chiudi(dimentica=dimentica)


def chiudi(timeout=2.0):
    """Chiude la sessione Live aperta (thread-safe, per idle timeout o shutdown)."""
    if _sessione is None and _apertura is None:
        return
    try:
        fut = asyncio.run_coroutine_threadsafe(_chiudi_sicuro(), _loop)
        fut.result(timeout=timeout)
    except Exception:
        pass


def azzera(timeout=2.0):
    """Nuova sessione vera: chiude, scarta l'handle di ripresa, la history e il contesto in coda.

    Con il solo handle la sessione ripresa ricordava tutto (anche i dati esterni letti)."""
    global _resume_handle
    try:
        asyncio.run_coroutine_threadsafe(_chiudi_sicuro(dimentica=True), _loop).result(timeout=timeout)
    except Exception:
        _resume_handle = None
    history.clear()
    with _contesto_lock:
        _contesto_pendente.clear()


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
