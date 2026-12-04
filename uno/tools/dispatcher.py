"""Dispatcher unico dei tool per UNO 3.0 (usato da Gemini Live e pronto per plugin MCP)."""
from dataclasses import dataclass
import json

from .. import config
from ..audio import earcon
from ..core import security, state
from ..logging_setup import tools_logger
from .file_e_python import _chiedi
from .tools import AVAILABLE_TOOLS, TOOLS_SCHEMA


@dataclass(frozen=True)
class ToolMeta:
    reads_untrusted: bool = False
    mutates_system: bool = False
    outbound_network: bool = False


TOOL_METADATA: dict[str, ToolMeta] = {
    "get_weather": ToolMeta(),
    "calculate": ToolMeta(),
    "promemoria": ToolMeta(),
    "conferma": ToolMeta(),
    "task": ToolMeta(),
    "nuova_sessione": ToolMeta(),
    "pensaci_bene": ToolMeta(),
    "search_web": ToolMeta(reads_untrusted=True, outbound_network=True),
    "leggi_pagina": ToolMeta(reads_untrusted=True, outbound_network=True),
    "wolfram_alpha": ToolMeta(outbound_network=True),
    "open_url": ToolMeta(mutates_system=True, outbound_network=True),
    "open_app": ToolMeta(mutates_system=True),
    "python": ToolMeta(mutates_system=True),
    "memoria": ToolMeta(mutates_system=True),
    "file": ToolMeta(),   # reading/mutating gestiti internamente per singola azione
    "shell": ToolMeta(),  # 3-Tier gestito internamente da shell.py
    "pc": ToolMeta(),     # appunti/schermo impostano taint internamente
}

_EXTRA_SECRETS = tuple(
    v for v in (
        config.GROQ_API_KEY,
        config.DEEPSEEK_API_KEY,
        config.GEMINI_API_KEY,
        config.TAVILY_API_KEY,
        config.WOLFRAM_APP_ID,
    )
    if isinstance(v, str) and v
)


def register_tool(name: str, fn, schema: dict, meta: ToolMeta | None = None) -> None:
    """Registra dinamicamente un tool (es. da server MCP) con metadati conservativi di default."""
    AVAILABLE_TOOLS[name] = fn
    TOOL_METADATA[name] = meta if meta is not None else ToolMeta(
        reads_untrusted=True, mutates_system=True, outbound_network=True
    )
    TOOLS_SCHEMA[:] = [s for s in TOOLS_SCHEMA if s.get("function", {}).get("name") != name]
    TOOLS_SCHEMA.append(schema)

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


def _outbound_payload_text(fn_name: str, fn_args: dict) -> str:
    if fn_name == "search_web":
        return str(fn_args.get("query") or "")
    if fn_name == "leggi_pagina":
        return " ".join(str(x) for x in (fn_args.get("url") or "", fn_args.get("domanda") or "") if x)
    if fn_name == "wolfram_alpha":
        return str(fn_args.get("query") or "")
    return " ".join(str(v) for v in fn_args.values() if isinstance(v, str))


def _literal_summary(fn_name: str, fn_args: dict) -> str:
    if fn_name == "open_url":
        return f"open_url: aprire {fn_args.get('url', '')}"
    if fn_name == "open_app":
        return f"open_app: avviare {fn_args.get('app_name') or fn_args.get('app', '')}"
    if fn_name == "memoria":
        return f"memoria ({fn_args.get('azione', '')}): {fn_args.get('fatto', '')}"
    return f"eseguire {fn_name} ({fn_args})"


def _classify_status(res: str) -> tuple[str, bool]:
    if res.startswith("IN ATTESA DI CONFERMA"):
        return "pending_confirmation", False
    if res.startswith(("Bloccato", "Vietato:")):
        return "blocked", False
    if res.startswith("Operazione avviata in background"):
        return "background", False
    if res.startswith("Errore"):
        return "error", False
    return "ok", False


def esegui_tool_strutturato(tc) -> dict:
    """Esegue una tool_call e ritorna {'status': ..., 'retryable': bool, 'result': str}."""
    fn_name = tc["function"]["name"]
    fn_args = parse_tool_args(tc["function"]["arguments"])
    tools_logger.info(f"CHIAMATA: {fn_name} args={fn_args}")
    if fn_name in config.SLOW_TOOLS:
        earcon.play("tool")
    fn = AVAILABLE_TOOLS.get(fn_name)
    if fn is None:
        return {"status": "error", "retryable": False, "result": f"Strumento '{fn_name}' sconosciuto."}

    meta = TOOL_METADATA.get(
        fn_name,
        ToolMeta(reads_untrusted=True, mutates_system=True, outbound_network=True),
    )

    if state.turno_tainted and meta.outbound_network and fn_name != "open_url":
        ok_out, reason = security.check_outbound_allowed(
            _outbound_payload_text(fn_name, fn_args),
            local_snippets=state.session_read_snippets,
            extra_secrets=_EXTRA_SECRETS,
            tainted=True,
            outbound_count=state.tainted_outbound_count,
        )
        if not ok_out:
            msg = f"Bloccato per sicurezza: {reason}."
            tools_logger.warning(f"BLOCCATO {fn_name}: {msg}")
            return {"status": "blocked", "retryable": False, "result": msg}
        state.tainted_outbound_count += 1

    try:
        ha_librerie = (
            fn_name == "python"
            and isinstance(fn_args.get("librerie"), list)
            and any(str(x).strip() for x in fn_args["librerie"])
        )
        if state.turno_tainted and meta.mutates_system and not ha_librerie:
            tool_result = _chiedi(_literal_summary(fn_name, fn_args), lambda: fn(**fn_args))
        else:
            tool_result = fn(**fn_args)
            if meta.reads_untrusted:
                state.mark_tainted(fn_name)
    except Exception as e:
        tool_result = f"Errore in {fn_name}: {e}"

    limite = config.LEGGI_PAGINA_MAX_CHARS + 200 if fn_name == "leggi_pagina" else config.MAX_TOOL_OUTPUT_CHARS
    tool_result = str(tool_result)[:limite]
    tools_logger.info(f"RISULTATO {fn_name}: {tool_result}")
    status, retryable = _classify_status(tool_result)
    return {"status": status, "retryable": retryable, "result": tool_result}


def esegui_tool(tc):
    """Una tool_call -> testo del risultato (mai un errore Python nudo verso il modello)."""
    return esegui_tool_strutturato(tc)["result"]
