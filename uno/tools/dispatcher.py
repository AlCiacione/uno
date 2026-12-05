"""Dispatcher unico dei tool per UNO 3.0 (usato da Gemini Live)."""
from dataclasses import dataclass
import json
import time
import urllib.parse

from .. import config
from ..audio import earcon
from ..core import security, state
from ..logging_setup import metrica, tools_logger
from .file_e_python import _chiedi
from .tools import AVAILABLE_TOOLS


@dataclass(frozen=True)
class ToolMeta:
    reads_untrusted: bool = False
    mutates_system: bool = False
    outbound_network: bool = False
    parallel_safe: bool = False


TOOL_METADATA: dict[str, ToolMeta] = {
    "get_weather": ToolMeta(outbound_network=True, parallel_safe=True),
    "calculate": ToolMeta(parallel_safe=True),
    "promemoria": ToolMeta(),
    "conferma": ToolMeta(),
    "task": ToolMeta(),
    "nuova_sessione": ToolMeta(),
    "pensaci_bene": ToolMeta(outbound_network=True, parallel_safe=True),
    "search_web": ToolMeta(reads_untrusted=True, outbound_network=True, parallel_safe=True),
    "leggi_pagina": ToolMeta(reads_untrusted=True, outbound_network=True, parallel_safe=True),
    "wolfram_alpha": ToolMeta(outbound_network=True, parallel_safe=True),
    "open_url": ToolMeta(mutates_system=True, outbound_network=True),
    "open_app": ToolMeta(mutates_system=True),
    "python": ToolMeta(mutates_system=True),
    "memoria": ToolMeta(mutates_system=True),
    "file": ToolMeta(),   # reading/mutating gestiti internamente per singola azione
    "shell": ToolMeta(),  # 3-Tier gestito internamente da shell.py
    "pc": ToolMeta(),     # appunti/schermo impostano taint internamente
    "ui_control": ToolMeta(),
    "browser": ToolMeta(),
}


def is_parallel_safe(fn_name: str) -> bool:
    """True solo per i tool read-only che possono girare in parallelo senza race di taint."""
    return TOOL_METADATA.get(fn_name, ToolMeta()).parallel_safe

GIORNI = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]

ATTESA = {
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
    "pensaci_bene": [
        "Questa merita il cervello grosso. Lo sveglio, ci vorrà qualche secondo.",
        "Passo la domanda al nucleo di calcolo profondo. Mettiti comodo.",
        "Attivo i processori di riserva. Questa è roba seria.",
        "Ci ragiono a fondo, Socio. Dammi un po' di tempo.",
    ],
    "shell": [
        "Eseguo il comando sul terminale.",
        "Un secondo, lancio l'operazione.",
    ],
}


def parse_tool_args(raw_args):
    """Argomenti di una tool_call: JSON-decodificati se stringa, mai eccezioni."""
    if isinstance(raw_args, str):
        try:
            return json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError:
            return {}
    return raw_args if isinstance(raw_args, dict) else {}


def _outbound_payload_text(fn_args: dict) -> str:
    return " ".join(str(v) for v in fn_args.values() if isinstance(v, str))


def _literal_summary(fn_name: str, fn_args: dict) -> str:
    """Riassunto all'infinito: il popup e la voce dicono 'Confermi di <riassunto>?'."""
    if fn_name == "open_url":
        return f"aprire il sito {fn_args.get('url', '')}"
    if fn_name == "open_app":
        return f"avviare l'app {fn_args.get('app_name') or fn_args.get('app', '')}"
    if fn_name == "memoria":
        verbo = "dimenticare" if fn_args.get("azione") == "dimentica" else "ricordare"
        return f"{verbo}: {fn_args.get('fatto', '')}"
    return f"eseguire {fn_name} ({fn_args})"


# Chiamate di rete che non contano nel tetto per turno (solo controllo del contenuto) e loro limite di testo.
_OUTBOUND_SENZA_TETTO = {"get_weather": None, "pensaci_bene": 2000}


_LOG_SOLO_ESITO = frozenset({
    "pc", "file", "python", "shell", "browser", "ui_control",
    "leggi_pagina", "search_web", "memoria", "pensaci_bene",
})
_LOG_KEYS_SENSIBILI = frozenset({"contenuto", "testo", "codice", "fatto"})


def _format_args_log(fn_name: str, fn_args: dict):
    if fn_name not in _LOG_SOLO_ESITO:
        return fn_args
    out = {}
    for k, v in fn_args.items():
        if isinstance(v, str):
            if k == "url":
                out[k] = v.split("?", 1)[0][:120]
            elif k in _LOG_KEYS_SENSIBILI or len(v) > 80:
                out[k] = f"<{len(v)} caratteri>"
            else:
                out[k] = v
        else:
            out[k] = v
    return out


def _classify_status(res: str) -> tuple[str, bool]:
    if res.startswith("IN ATTESA DI CONFERMA"):
        return "pending_confirmation", False
    if res.startswith(("Bloccato", "Vietato:")):
        return "blocked", False
    if res.startswith("Operazione avviata in background"):
        return "background", False
    if res.startswith(("Errore", "Espressione non valida")):
        return "error", False
    return "ok", False


def esegui_tool_strutturato(tc) -> dict:
    """Esegue una tool_call e ritorna {'status': ..., 'retryable': bool, 'result': str}."""
    t0 = time.perf_counter()
    fn_name = tc["function"]["name"]
    fn_args = parse_tool_args(tc["function"]["arguments"])
    tools_logger.info(f"CHIAMATA: {fn_name} args={_format_args_log(fn_name, fn_args)}")
    if fn_name in config.SLOW_TOOLS:
        earcon.play("tool")
    fn = AVAILABLE_TOOLS.get(fn_name)
    if fn is None:
        metrica("tool", nome=fn_name, durata=0.0, status="error")
        return {"status": "error", "retryable": False, "result": f"Strumento '{fn_name}' sconosciuto."}

    if fn_name == "nuova_sessione" and state.turno_tainted:
        res = _chiedi(
            "azzerare la sessione (dimentica tutto il contesto)",
            lambda: fn(),
            tool_name="nuova_sessione",
            args={"azione": "reset"},
            ui_only=True,
        )
        status, retryable = _classify_status(res)
        metrica("tool", nome=fn_name, durata=round(time.perf_counter() - t0, 3), status=status)
        return {"status": status, "retryable": retryable, "result": res}

    meta = TOOL_METADATA.get(
        fn_name,
        ToolMeta(reads_untrusted=True, mutates_system=True, outbound_network=True),
    )

    if state.turno_tainted and meta.outbound_network and fn_name != "open_url":
        payload_txt = _outbound_payload_text(fn_args)
        from .tools import memoria_fatti
        locali = [*state.session_read_snippets, *memoria_fatti()]
        senza_tetto = fn_name in _OUTBOUND_SENZA_TETTO
        ok_out, reason = security.check_outbound_allowed(
            payload_txt,
            local_snippets=locali,
            extra_secrets=config.SECRETS,
            tainted=True,
            outbound_count=state.tainted_outbound_count,
            max_chars=_OUTBOUND_SENZA_TETTO.get(fn_name),
            check_cap=not senza_tetto,
            precedenti=state.outbound_testi,
        )
        if not ok_out:
            if (
                fn_name == "leggi_pagina"
                and "troppo lunga" in reason
                and security.check_outbound_allowed(
                    payload_txt,
                    local_snippets=locali,
                    extra_secrets=config.SECRETS,
                    tainted=True,
                    outbound_count=state.tainted_outbound_count,
                    max_chars=config.BROWSER_URL_MAX_CHARS,
                    check_cap=False,
                    precedenti=state.outbound_testi,
                )[0]
            ):
                url = str(fn_args.get("url") or "")
                host = urllib.parse.urlsplit(url).hostname or url[:40]
                res = _chiedi(
                    f"leggi_pagina: aprire {url}",
                    lambda: fn(**fn_args),
                    tool_name="leggi_pagina",
                    args=fn_args,
                    voice_summary=f"leggere una pagina su {host} ({len(url)} caratteri)",
                    ui_only=True,
                )
                status, retryable = _classify_status(res)
                return {"status": status, "retryable": retryable, "result": res}
            msg = f"Bloccato per sicurezza: {reason}."
            tools_logger.warning(f"BLOCCATO {fn_name}: {msg}")
            return {"status": "blocked", "retryable": False, "result": msg}
        state.record_outbound(payload_txt, count=not senza_tetto)

    try:
        ha_librerie = (
            fn_name == "python"
            and isinstance(fn_args.get("librerie"), list)
            and any(str(x).strip() for x in fn_args["librerie"])
        )
        if state.turno_tainted and meta.mutates_system and not ha_librerie:
            tool_result = _chiedi(
                _literal_summary(fn_name, fn_args),
                lambda: fn(**fn_args),
                tool_name=fn_name,
                args=fn_args,
            )
        else:
            tool_result = fn(**fn_args)
            if meta.reads_untrusted:
                state.mark_tainted(fn_name)
    except Exception as e:
        tool_result = f"Errore in {fn_name}: {e}"

    if fn_name == "leggi_pagina":
        limite = config.LEGGI_PAGINA_MAX_CHARS + 200
    elif fn_name in ("browser", "ui_control"):
        limite = config.BROWSER_READ_MAX_CHARS
    else:
        limite = config.MAX_TOOL_OUTPUT_CHARS
    tool_result = str(tool_result)[:limite]
    status, retryable = _classify_status(tool_result)
    metrica("tool", nome=fn_name, durata=round(time.perf_counter() - t0, 3), status=status)
    if fn_name in _LOG_SOLO_ESITO:
        tools_logger.info(f"RISULTATO {fn_name}: {status}, {len(tool_result)} caratteri")
    else:
        tools_logger.info(f"RISULTATO {fn_name}: {tool_result}")
    return {"status": status, "retryable": retryable, "result": tool_result}
