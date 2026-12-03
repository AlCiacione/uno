"""Dispatcher unico dei tool per UNO 3.0 (usato da Gemini Live)."""
import json

from .. import config
from ..audio import earcon
from ..core import state
from ..logging_setup import tools_logger
from .file_e_python import _chiedi
from .tools import AVAILABLE_TOOLS

_TAINT_GATED = {"open_url", "open_app", "python", "memoria"}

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
}


def parse_tool_args(raw_args):
    """Argomenti di una tool_call: JSON-decodificati se stringa, mai eccezioni."""
    if isinstance(raw_args, str):
        try:
            return json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError:
            return {}
    return raw_args if isinstance(raw_args, dict) else {}


def esegui_tool(tc):
    """Una tool_call -> testo del risultato (mai un errore Python nudo verso il modello)."""
    fn_name = tc["function"]["name"]
    fn_args = parse_tool_args(tc["function"]["arguments"])
    tools_logger.info(f"CHIAMATA: {fn_name} args={fn_args}")
    if fn_name in config.SLOW_TOOLS:
        earcon.play("tool")
    fn = AVAILABLE_TOOLS.get(fn_name)
    try:
        ha_librerie = (
            fn_name == "python"
            and isinstance(fn_args.get("librerie"), list)
            and any(str(x).strip() for x in fn_args["librerie"])
        )
        if fn and state.turno_tainted and fn_name in _TAINT_GATED and not ha_librerie:
            tool_result = _chiedi(f"eseguire {fn_name} ({fn_args})", lambda: fn(**fn_args))
        else:
            tool_result = fn(**fn_args) if fn else f"Strumento '{fn_name}' sconosciuto."
    except Exception as e:
        tool_result = f"Errore in {fn_name}: {e}"
    limite = config.LEGGI_PAGINA_MAX_CHARS + 200 if fn_name == "leggi_pagina" else config.MAX_TOOL_OUTPUT_CHARS
    tool_result = str(tool_result)[:limite]
    tools_logger.info(f"RISULTATO {fn_name}: {tool_result}")
    return tool_result
