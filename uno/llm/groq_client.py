"""Client LLM: routing tra provider (Groq/DeepSeek), streaming a frasi TTS-ready e loop tool-call."""
import concurrent.futures
import json
import queue
import random
import threading
import time
from datetime import datetime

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
_GIORNI = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
# Battute d'attesa prima dei tool lenti, nel tono di Uno: un'IA da torre di
# controllo, non uno script. Mascherano i secondi di attesa (sul telefono non c'e'
# il bip del PC) e non entrano in history.
_ATTESA = {
    "search_web": [
        "Apro un canale con la rete globale. Un attimo.",
        "Interrogo i miei informatori sparsi per il mondo, Socio.",
        "Sguinzaglio un paio di sonde nei server. Torno subito.",
        "Mi infiltro negli archivi. Nessuno se ne accorgerà.",
        "Incrocio qualche migliaio di fonti, dammi un secondo.",
        "Decifro un paio di trasmissioni intercettate. Routine.",
        "Ascolto il traffico dei cavi sottomarini. Shh.",
        "Mando un drone a curiosare. Discreto, giuro.",
        "Bussano tre firewall. Li faccio aspettare e intanto cerco.",
        "Scansione a largo spettro avviata. Tieniti forte.",
        "Consulto la mia rete di contatti. Uno mi deve un favore.",
        "Riallineo le antenne. Qualcosa sta arrivando.",
    ],
    "get_weather": [
        "Mi aggancio ai satelliti meteo, un istante.",
        "Ruoto un satellite sopra la zona. Non dirlo all'agenzia spaziale.",
        "Guardo il cielo dalle telecamere della città.",
        "Interrogo le stazioni meteo, sono tutte mie amiche.",
        "Lancio un pallone sonda virtuale. Sale, sale.",
        "Leggo le correnti in quota. Le nuvole non hanno segreti per me.",
        "Accendo il radar Doppler. Fa un bel rumore, peccato che non lo senti.",
        "Calcolo un paio di milioni di masse d'aria. Niente di che.",
    ],
    "leggi_pagina": [
        "Scarico la pagina nei miei banchi di memoria.",
        "La passo allo scanner ottico, un attimo.",
        "Leggo in diagonale a qualche gigahertz. Un secondo.",
        "Smonto la pagina pezzo per pezzo, tranquillo che poi la rimonto.",
        "Faccio scorrere il testo nei circuiti. Mmh, interessante.",
    ],
    "wolfram_alpha": [
        "Accendo il coprocessore matematico.",
        "Sveglio il nucleo di calcolo, si offende se lo disturbo per poco.",
        "Alzo il clock. Senti il ventilatore? No, ovviamente.",
        "Lo chiedo all'oracolo dei numeri.",
    ],
    "python": [
        "Compilo una subroutine al volo.",
        "Avvio una simulazione, un momento.",
        "Assemblo un piccolo programma. Non fargli domande personali.",
        "Lancio i processi in parallelo. Tutti e otto i core al lavoro.",
    ],
    # Solo motore Live: il ragionamento lungo (Hydrogen) puo' durare 15-30 s.
    "pensaci_bene": [
        "Questa merita il cervello grosso. Lo sveglio, ci vorrà qualche secondo.",
        "Passo la domanda al nucleo di calcolo profondo. Mettiti comodo.",
        "Attivo i processori di riserva. Questa è roba seria.",
        "Ci ragiono a fondo, Socio. Dammi un po' di tempo.",
    ],
}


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


def _stream_con_riserva(crea, crea_riserva, dopo=None):
    """Stream LLM con richiesta di riserva. Groq a volte tiene in coda
    gpt-oss-120b per 2-4 s prima del primo token (mediana ~0,45 s, misurato il
    26/10/2026): se dopo 'dopo' secondi (default LLM_RISERVA_DOPO) non e'
    arrivato nulla di utile parte la stessa richiesta sul modello di riserva, e
    vince chi scrive per primo. Con dopo=0 partono insieme.
    L'altra viene chiusa. Un errore prima della scelta risale solo se non c'e'
    un'altra richiesta ancora in corsa."""
    q = queue.Queue()
    aperti, scelto = {}, []
    dopo = config.LLM_RISERVA_DOPO if dopo is None else dopo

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
            attesa = max(0.0, dopo - (time.perf_counter() - t0))
        try:
            nome, x = q.get(timeout=attesa)
        except queue.Empty:
            if dopo:
                logger.info(f"LLM: nessun token dopo {dopo}s, parte la riserva")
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
            if nome == "riserva" and dopo:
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
            # Riserva: su Groq un modello piu' piccolo se il grande e' in coda; su
            # DeepSeek la stessa richiesta doppia da subito, vince la piu' rapida.
            riserva, dopo = None, 0.0
            if client is providers.groq and model == config.GROQ_MODEL:
                riserva, dopo = config.GROQ_MODEL_RISERVA, config.LLM_RISERVA_DOPO
            elif client is providers.deepseek and config.DEEPSEEK_DOPPIA:
                riserva = model
            stream = _create_completion(model=model, **kwargs) if not riserva else _stream_con_riserva(
                lambda: _create_completion(model=model, **kwargs),
                lambda: _create_completion(model=riserva, **kwargs), dopo)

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
def _esegui_tool(tc):
    """Una tool_call -> testo del risultato (mai un errore Python nudo verso il modello)."""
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
    # leggi_pagina tronca da se' a un limite piu' largo: qui non va ritagliata.
    limite = config.LEGGI_PAGINA_MAX_CHARS + 200 if fn_name == "leggi_pagina" else config.MAX_TOOL_OUTPUT_CHARS
    tool_result = str(tool_result)[:limite]
    tools_logger.info(f"RISULTATO {fn_name}: {tool_result}")
    return tool_result


def _run_tool_calls(tool_calls, content):
    """Esegue le tool_calls richieste dal modello e accoda ciascun risultato in
    history. Se sono tutte di sola lettura (ricerche, meteo) girano in parallelo:
    due ricerche insieme costano quanto una."""
    history.add_assistant(content, tool_calls)
    if len(tool_calls) > 1 and all(tc["function"]["name"] in config.TOOL_PARALLELI for tc in tool_calls):
        with concurrent.futures.ThreadPoolExecutor(len(tool_calls)) as ex:
            for tc, risultato in zip(tool_calls, ex.map(_esegui_tool, tool_calls)):
                history.add_tool_result(risultato, tc["id"])
        return
    for i, tc in enumerate(tool_calls):
        if state.stop_event.is_set():
            # Ogni tool_call deve avere la sua risposta, altrimenti la prossima
            # richiesta riceve 400: chiudi quelle rimaste prima di uscire.
            for pending in tool_calls[i:]:
                history.add_tool_result("Operazione annullata.", pending["id"])
            return
        history.add_tool_result(_esegui_tool(tc), tc["id"])


def _finalize_reply(user_text, full_reply):
    """Chiude un turno senza altre tool-call: salva la risposta in history/log,
    trimma e lo passa all'apprendimento in background."""
    if full_reply.strip():
        history.add_assistant(full_reply.strip())
        conv_logger.info(f"UNO: {full_reply.strip()}")
        apprendimento.registra_turno(user_text, full_reply.strip(), tainted=state.turno_tainted)
    history.trim()


# --- Orchestrazione: routing + loop tool-call --------------------------------
def query_llm_stream(user_text, pulisci=clean_text_for_tts):
    """Routing provider + loop tool-call: generator di frasi TTS-ready
    (o come le lascia 'pulisci': str.strip per mostrarle come testo)."""
    client, model, extra = _select_provider(user_text)
    # Memoria a lungo termine riletta a ogni turno: un 'ricorda' vale dal turno dopo.
    history.messages[0]["content"] = config.SYSTEM_PROMPT + memoria_prompt()
    history.compact_tool_results()  # stubba i tool-result vecchi (turno di grazia)
    # Data e ora in coda al messaggio, non nel system prompt: il prefisso resta in
    # cache e il modello non spende una chiamata a un tool per saperle.
    ora = datetime.now()
    history.add_user(f"{user_text}\n[{_GIORNI[ora.weekday()]} {ora:%d/%m/%Y}, ore {ora:%H:%M}]")
    # Per il tool 'conferma': esegue solo se l'ultimo messaggio VERO di Giacomo dice si'.
    state.turno_utente += 1
    state.testo_utente = user_text
    state.turno_tainted = False
    conv_logger.info(f"UTENTE: {user_text} (modello={model})")

    detto = False  # e' gia' uscita almeno una frase in questo turno
    try:
        for _ in range(config.MAX_TOOL_HOPS):
            if state.stop_event.is_set():
                return
            tool_calls, full_reply = yield from _stream_and_speak(client, model, extra, use_tools=True, pulisci=pulisci)
            if state.stop_event.is_set():
                return
            detto = detto or bool(full_reply.strip())

            if not tool_calls:
                _finalize_reply(user_text, full_reply)
                return
            # Tool lento e ancora nessuna parola: una battuta d'attesa in carattere
            # copre i secondi della ricerca (sul telefono non c'e' il bip del PC).
            # Solo voce: non entra in history, il modello non la vede.
            lenti = [tc["function"]["name"] for tc in tool_calls if tc["function"]["name"] in _ATTESA]
            if lenti and not detto:
                detto = True
                yield pulisci(random.choice(_ATTESA[lenti[0]]))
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
