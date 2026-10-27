"""Client LLM: routing tra provider (Groq/DeepSeek), streaming a frasi TTS-ready e loop tool-call."""
import json
import queue
import threading
import time

from openai import APIError, APITimeoutError

from .. import config, providers
from ..audio import earcon
from ..core import state
from ..logging_setup import conv_logger, logger, tools_logger
from ..text_processing import clean_text_for_tts, split_ready
from ..tools.tools import AVAILABLE_TOOLS, TOOLS_SCHEMA, memoria_prompt

from . import apprendimento
from .history import ConversationManager

history = ConversationManager(config.SYSTEM_PROMPT)


# --- Selezione provider ---------------------------------------------------
_GROQ_EXTRA = {"reasoning_effort": config.GROQ_REASONING_EFFORT, "reasoning_format": config.GROQ_REASONING_FORMAT}
# deepseek-flash ragiona di default: spento, la prima frase passa da ~1,8 a ~1,1 s a
# parita' di qualita' (27/10/2026). Col ragionamento attivo, poi, le richieste con
# tool vogliono indietro il reasoning_content dei turni prima (che non teniamo) e
# la temperatura viene ignorata.
_DEEPSEEK_EXTRA = {"thinking": {"type": "disabled"}}


def _select_provider(user_text):
    """Modello principale da config.LLM_PROVIDER; Groq se DeepSeek non e' configurato."""
    if config.LLM_PROVIDER == "deepseek" and providers.deepseek is not None:
        return providers.deepseek, config.DEEPSEEK_MODEL, _DEEPSEEK_EXTRA
    return providers.groq, config.GROQ_MODEL, _GROQ_EXTRA


def _ripiega_su_groq(err, kwargs):
    """DeepSeek giu' o senza credito: la stessa richiesta va a Groq invece di fallire."""
    logger.warning(f"DeepSeek non disponibile ({err!r}): ripiego su Groq")
    kwargs["model"] = config.GROQ_MODEL
    return _create_completion(client=providers.groq, extra_body=_GROQ_EXTRA, **kwargs)


# --- Completion con retry/fallback ----------------------------------------
def _create_completion(client, extra_body, **kwargs):
    """Chiamata non-streaming/streaming con retry su errori transitori,
    fallback reattivo Groq -> modello di riserva su 429 e DeepSeek -> Groq."""
    last_err = None
    for attempt in range(config.MAX_RETRIES + 1):
        try:
            return client.chat.completions.create(extra_body=extra_body or None, **kwargs)
        except APITimeoutError as e:
            # Gia' atteso REQUEST_TIMEOUT: ritentare raddoppia solo il silenzio.
            if client is providers.deepseek:
                return _ripiega_su_groq(e, kwargs)
            raise
        except APIError as e:
            last_err = e
            status = getattr(e, "status_code", None)
            # 429: inutile attendere il backoff (gestito dal fallback piu' sotto).
            if status == 429:
                break
            # 4xx non-429: il client ha sbagliato, ritentare non aiuta
            # (es. 'Parsing failed' di gpt-oss-120b, gestito dal retry senza tool).
            if isinstance(status, int) and 400 <= status < 500:
                break
            if attempt < config.MAX_RETRIES:
                time.sleep(0.5 * (attempt + 1))

    # Fallback reattivo su Groq: se gpt-oss-120b va in 429, passa a GROQ_MODEL_FALLBACK (bucket separato)
    if (getattr(last_err, "status_code", None) == 429
            and client == providers.groq
            and config.GROQ_MODEL_FALLBACK
            and kwargs.get("model") != config.GROQ_MODEL_FALLBACK):
        fallback_model = config.GROQ_MODEL_FALLBACK
        logger.warning(
            f"Rate limit 429 su {kwargs.get('model')}. Fallback reattivo a {fallback_model}"
        )
        kwargs["model"] = fallback_model
        return client.chat.completions.create(extra_body=_GROQ_EXTRA, **kwargs)

    # DeepSeek: credito finito (402), rete, 5xx dopo i retry -> Groq.
    if client is providers.deepseek:
        return _ripiega_su_groq(last_err, kwargs)
    raise last_err


# --- Richiesta di riserva contro le code di Groq ------------------------------
_FINE = object()


def _utile(chunk):
    """True se il chunk porta testo o tool-call (i primi chunk di solo 'role' no)."""
    if not chunk.choices or chunk.choices[0].delta is None:
        return False
    d = chunk.choices[0].delta
    return bool(d.content or d.tool_calls)


def _stream_con_riserva(crea, crea_riserva):
    """Stream LLM con richiesta di riserva. Groq a volte tiene in coda
    gpt-oss-120b per 2-4 s prima del primo token (mediana ~0,45 s, misurato il
    26/10/2026): se dopo LLM_RISERVA_DOPO non e' arrivato nulla di utile parte
    la stessa richiesta sul modello di riserva, e vince chi scrive per primo.
    L'altra viene chiusa. Un errore prima della scelta risale solo se non c'e'
    un'altra richiesta ancora in corsa."""
    q = queue.Queue()
    aperti, scelto = {}, []

    def corri(nome, f):
        """Thread: inoltra i chunk di una richiesta finche' non perde la gara."""
        try:
            s = f()
            aperti[nome] = s
            for ch in s:
                if scelto and scelto[0] != nome:
                    s.close()
                    return
                q.put((nome, ch))
            q.put((nome, _FINE))
        except Exception as e:
            q.put((nome, e))

    threading.Thread(target=corri, args=("principale", crea), daemon=True).start()
    in_corsa, t0 = 1, time.perf_counter()
    while True:
        attesa = None
        if not scelto and in_corsa == 1 and "riserva" not in aperti and crea_riserva:
            attesa = max(0.0, config.LLM_RISERVA_DOPO - (time.perf_counter() - t0))
        try:
            nome, x = q.get(timeout=attesa)
        except queue.Empty:
            logger.info(f"LLM: nessun token dopo {config.LLM_RISERVA_DOPO}s, parte la riserva")
            aperti["riserva"] = None  # segna la partenza anche prima che la richiesta si apra
            in_corsa += 1
            threading.Thread(target=corri, args=("riserva", crea_riserva), daemon=True).start()
            continue
        if not scelto:
            if isinstance(x, Exception) or x is _FINE:
                in_corsa -= 1
                if in_corsa > 0:
                    continue  # l'altra richiesta e' ancora viva
                if isinstance(x, Exception):
                    raise x
                return
            if not _utile(x):
                continue
            scelto.append(nome)
            if nome == "riserva":
                logger.info("LLM: ha risposto prima la riserva")
            perdente = aperti.get("riserva" if nome == "principale" else "principale")
            if perdente is not None:
                perdente.close()
        if nome != scelto[0]:
            continue
        if x is _FINE:
            return
        if isinstance(x, Exception):
            raise x
        yield x


# --- Parsing argomenti tool-call -------------------------------------------
def _parse_tool_args(raw_args):
    """Argomenti di una tool_call: JSON-decodificati se arrivano come stringa,
    altrimenti passati cosi' come sono; mai un'eccezione verso il chiamante."""
    if isinstance(raw_args, str):
        try:
            return json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError:
            return {}
    return raw_args if isinstance(raw_args, dict) else {}


# --- Streaming verso il TTS -------------------------------------------------
def _stream_and_speak(client, model, extra, use_tools, pulisci=clean_text_for_tts):
    """Una chiamata in streaming: yield di ogni frase passata da 'pulisci' (di
    default pronta per il TTS), restituisce (via StopIteration) la coppia
    (tool_calls, full_reply).

    Gli errori che Groq solleva *durante* lo stream (es. 'Parsing failed' di
    gpt-oss-120b, quando il modello emette una tool-call che il parser harmony
    non riesce a leggere) non passano da _create_completion: si ritenta qui, ma
    solo se non e' ancora uscito audio, altrimenti si duplicherebbe. Il retry
    disattiva i tool, cosi' l'errore di parsing non puo' ripetersi."""
    for attempt in range(config.MAX_RETRIES + 1):
        full_reply, sentence = "", ""
        tool_calls_acc = {}
        first_token = first_chunk = True
        spoken = False

        try:
            kwargs = dict(client=client, extra_body=extra, messages=history.messages,
                          tools=TOOLS_SCHEMA if use_tools else None,
                          temperature=config.LLM_TEMPERATURE, top_p=config.LLM_TOP_P,
                          max_tokens=config.LLM_MAX_TOKENS, stream=True)
            stream = _create_completion(model=model, **kwargs) if not (
                client is providers.groq and model == config.GROQ_MODEL and config.GROQ_MODEL_RISERVA
            ) else _stream_con_riserva(
                lambda: _create_completion(model=model, **kwargs),
                lambda: _create_completion(model=config.GROQ_MODEL_RISERVA, **kwargs))

            for chunk in stream:
                if state.stop_event.is_set():
                    break
                # L'ultimo chunk di molti provider porta solo le statistiche d'uso,
                # con 'choices' vuoto: va ignorato, non fatto esplodere.
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta is None:
                    continue

                if delta.tool_calls:
                    for tc in delta.tool_calls:
                        slot = tool_calls_acc.setdefault(tc.index,
                                                        {"id": tc.id, "name": "", "arguments": ""})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function and tc.function.name:
                            slot["name"] += tc.function.name
                        if tc.function and tc.function.arguments:
                            slot["arguments"] += tc.function.arguments
                    continue

                token = delta.content or ""
                if not token:
                    continue
                if first_token:
                    state.set_status(config.UI_COLOR_SPEAK)
                    first_token = False

                full_reply += token
                sentence += token
                while True:  # un token puo' completare piu' di un chunk
                    ready, sentence = split_ready(sentence, first_chunk)
                    if ready is None:
                        break
                    cleaned = pulisci(ready)
                    if cleaned:
                        first_chunk = False
                        spoken = True
                        yield cleaned

        except APIError as e:
            # Errore a meta' stream: ritenta solo se nulla e' ancora stato detto.
            if spoken or state.stop_event.is_set() or attempt >= config.MAX_RETRIES:
                raise
            logger.warning(f"Stream LLM interrotto ({e}); ritento senza tool "
                           f"({attempt + 1}/{config.MAX_RETRIES})")
            use_tools = False
            time.sleep(0.5 * (attempt + 1))
            continue

        if not tool_calls_acc and sentence.strip() and not state.stop_event.is_set():
            cleaned = pulisci(sentence)
            if cleaned:
                yield cleaned

        tool_calls = [
            {"id": v["id"] or f"call_{i}", "type": "function",
             "function": {"name": v["name"], "arguments": v["arguments"]}}
            for i, v in tool_calls_acc.items()
        ] or None
        return tool_calls, full_reply

    raise RuntimeError("stream LLM: retry esauriti")  # irraggiungibile


# --- Esecuzione tool-call ----------------------------------------------------
def _run_tool_calls(tool_calls, content):
    """Esegue in sequenza le tool_calls richieste dal modello e accoda
    ciascun risultato in history (mai un errore Python nudo verso il modello)."""
    history.add_assistant(content, tool_calls)
    for i, tc in enumerate(tool_calls):
        if state.stop_event.is_set():
            # Ogni tool_call deve avere la sua risposta, altrimenti la prossima
            # richiesta riceve 400: chiudi quelle rimaste prima di uscire.
            for pending in tool_calls[i:]:
                history.add_tool_result("Operazione annullata.", pending["id"])
            return
        fn_name = tc["function"]["name"]
        fn_args = _parse_tool_args(tc["function"]["arguments"])
        tools_logger.info(f"CHIAMATA: {fn_name} args={fn_args}")
        if fn_name in config.SLOW_TOOLS:
            earcon.play("tool")
        fn = AVAILABLE_TOOLS.get(fn_name)
        try:
            tool_result = fn(**fn_args) if fn else f"Strumento '{fn_name}' sconosciuto."
        except Exception as e:
            tool_result = f"Errore in {fn_name}: {e}"
        tool_result = str(tool_result)[:config.MAX_TOOL_OUTPUT_CHARS]
        tools_logger.info(f"RISULTATO {fn_name}: {tool_result}")
        history.add_tool_result(tool_result, tc["id"])


def _finalize_reply(user_text, full_reply):
    """Chiude un turno senza altre tool-call: salva la risposta in history/log,
    trimma e lo passa all'apprendimento in background."""
    if full_reply.strip():
        history.add_assistant(full_reply.strip())
        conv_logger.info(f"UNO: {full_reply.strip()}")
        apprendimento.registra_turno(user_text, full_reply.strip())
    history.trim()


# --- Orchestrazione: routing + loop tool-call --------------------------------
def query_llm_stream(user_text, pulisci=clean_text_for_tts):
    """Routing provider + loop tool-call: generator di frasi TTS-ready
    (o come le lascia 'pulisci': str.strip per mostrarle come testo)."""
    client, model, extra = _select_provider(user_text)
    # Memoria a lungo termine riletta a ogni turno: un 'ricorda' vale dal turno dopo.
    history.messages[0]["content"] = config.SYSTEM_PROMPT + memoria_prompt()
    history.compact_tool_results()  # stubba i tool-result vecchi (turno di grazia)
    history.add_user(user_text)
    # Per il tool 'conferma': esegue solo se l'ultimo messaggio VERO di Giacomo dice si'.
    state.turno_utente += 1
    state.testo_utente = user_text
    conv_logger.info(f"UTENTE: {user_text} (modello={model})")

    try:
        for _ in range(config.MAX_TOOL_HOPS):
            if state.stop_event.is_set():
                return
            tool_calls, full_reply = yield from _stream_and_speak(client, model, extra, use_tools=True, pulisci=pulisci)
            if state.stop_event.is_set():
                return

            if not tool_calls:
                _finalize_reply(user_text, full_reply)
                return
            _run_tool_calls(tool_calls, full_reply)
            if state.stop_event.is_set():
                return

        # Un turno utente e' sempre una posizione valida in history: evita il
        # messaggio 'tool' orfano (senza tool_call_id) che alcune API rifiutano.
        history.add_user("Limite di chiamate strumenti raggiunto: "
                         "rispondi ora con le informazioni che hai gia'.")
        _, full_reply = yield from _stream_and_speak(client, model, extra, use_tools=False, pulisci=pulisci)
        if state.stop_event.is_set():
            return
        _finalize_reply(user_text, full_reply)

    except Exception as e:
        logger.error(f"Errore LLM: {e}")
        state.set_status(config.UI_COLOR_ERROR)
        history.drop_last_if_user()
