"""Tool 'pensaci_bene' del motore Live: i problemi difficili vanno a DeepSeek 4.1 Flash
col ragionamento acceso, poi a Gemini 4 Hydrogen come fallback quando DeepSeek
ha finito le chiamate del giorno o non risponde.

Contro l'abuso: la descrizione del tool lo riserva ai compiti complessi, e qui
ci sono tetti giornalieri contati su file (sopravvivono ai riavvii)."""
import json
import os
import threading
from datetime import date

from .. import config, costi
from ..logging_setup import logger, tools_logger

_CONTATORE = os.path.join(config.DATA_DIR, "pensaci_bene.json")
_lock = threading.Lock()
_ISTRUZIONI = ("Sei il motore di ragionamento di Uno, un assistente vocale. Rispondi in italiano, "
               "corretto e completo ma senza fronzoli: la tua risposta la riassume a voce un'altra IA. "
               "Niente markdown o tabelle; numeri in cifre. Se un dato manca, dillo invece di inventarlo.")


def _conta(chiave, tetto):
    """True e incrementa se oggi 'chiave' e' ancora sotto 'tetto'."""
    oggi = date.today().isoformat()
    with _lock:
        try:
            with open(_CONTATORE, encoding="utf-8") as f:
                dati = json.load(f)
        except (OSError, ValueError):
            dati = {}
        if dati.get("giorno") != oggi:
            dati = {"giorno": oggi}
        if dati.get(chiave, 0) >= tetto:
            return False
        dati[chiave] = dati.get(chiave, 0) + 1
        os.makedirs(os.path.dirname(_CONTATORE), exist_ok=True)
        tmp = _CONTATORE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dati, f)
            f.flush()
        os.replace(tmp, _CONTATORE)
        return True


def _hydrogen(domanda):
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=config.GEMINI_API_KEY)
    r = client.models.generate_content(
        model=config.PENSA_MODEL, contents=domanda,
        config=types.GenerateContentConfig(system_instruction=_ISTRUZIONI,
                                           thinking_config=types.ThinkingConfig(thinking_level=config.PENSA_LIVELLO)))
    return (r.text or "").strip()


def _deepseek(domanda):
    from .. import providers
    costi.conta("deepseek")
    r = providers.deepseek.chat.completions.create(
        model=config.DEEPSEEK_MODEL, max_tokens=4000, timeout=90,
        messages=[{"role": "system", "content": _ISTRUZIONI}, {"role": "user", "content": domanda}],
        extra_body={"thinking": {"type": "enabled"}})
    return (r.choices[0].message.content or "").strip()


def pensaci_bene(domanda):
    """Tool LLM: risposta ragionata a un problema complesso (DeepSeek, poi Hydrogen)."""
    domanda = (domanda or "").strip()
    if not domanda:
        return "Errore: manca la domanda."
    tentativi = [("deepseek", config.DEEPSEEK_API_KEY, config.PENSA_DEEPSEEK_MAX_GIORNO, _deepseek),
                 ("hydrogen", config.GEMINI_API_KEY, config.PENSA_MAX_GIORNO, _hydrogen)]
    for nome, chiave, tetto, fn in tentativi:
        # Il contatore scatta solo se si tenta davvero: Hydrogen non spende se DeepSeek risponde.
        if not chiave or not _conta(nome, tetto):
            continue
        try:
            testo = fn(domanda)
            if testo:
                tools_logger.info(f"[PENSACI_BENE] risposto da {nome}")
                return testo[:config.MAX_TOOL_OUTPUT_CHARS * 2]
        except Exception as e:
            logger.warning(f"pensaci_bene: {nome} fallito ({e})")
    return ("Ragionamento approfondito non disponibile ora (limite giornaliero raggiunto o servizio giu'): "
            "rispondi con quello che sai, dicendo che non hai potuto verificare.")


DICHIARAZIONE = {
    "name": "pensaci_bene",
    "description": "Passa un problema DIFFICILE a un motore di ragionamento piu' potente, lento (5-30 s) e a "
                   "chiamate contate. Usalo SOLO per: calcoli o problemi a piu' passaggi, analisi tecniche "
                   "o scientifiche approfondite, codice, piani articolati, quando Giacomo chiede di pensarci "
                   "bene. MAI per chiacchiere, saluti, opinioni, fatti semplici, meteo, notizie o ricerche web: "
                   "quelle le gestisci tu o con gli altri strumenti.",
    "parameters": {"type": "object", "properties": {"domanda": {
        "type": "string",
        "description": "Il problema completo e autosufficiente, con tutti i dati e il contesto della "
                       "conversazione che servono: il motore non vede la conversazione."}},
        "required": ["domanda"]},
}
