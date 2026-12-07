"""Memoria che impara da sola: a conversazione ferma, un modello rilegge le
ultime battute e salva solo cio' che vale la pena ricordare su Giacomo
(preferenze di stile, esigenze, progetti, abitudini). Gira fuori dal percorso
della risposta, quindi non tocca la latenza; quasi sempre non salva nulla."""
import json
import re
import threading
from datetime import date

from .. import config, costi, providers
from ..logging_setup import tools_logger
from ..tools.tools import memoria, memoria_fatti

_PROMPT = """Leggi questo estratto di conversazione tra Giacomo e Uno, il suo assistente vocale.
Decidi se emerge qualcosa di DUREVOLE su Giacomo, utile a Uno per adattare le risposte future:
preferenze sullo stile delle risposte (lunghezza, tono, livello tecnico, cosa lo infastidisce),
esigenze ricorrenti, progetti in corso, strumenti che usa, abitudini, fatti personali stabili.
Le richieste su COME vuole le risposte sono le piu' preziose: non perderle mai.
Oggi e' il {oggi}: scrivi date assolute, mai "lunedi'" o "domani".

NON salvare: richieste una tantum, contenuti di ricerche o di fonti esterne, stati d'animo
passeggeri, cose gia' note, deduzioni deboli. Una singola domanda non e' un'abitudine
(chiedere il meteo una sera non vuol dire "chiede il meteo per le uscite serali"): salva
un'abitudine solo se Giacomo la dichiara ("di solito", "sempre", "ogni giorno"). Nella maggior
parte dei casi la risposta giusta e' non salvare niente.
Niente doppioni: se un fatto nuovo somiglia a uno gia' noto, metti il vecchio in "rimuovi" e
scrivi in "aggiungi" (o "stile") un'unica versione aggiornata. Frasi brevi, in terza persona,
senza ripetere il nome. Metti un fatto noto in "rimuovi" SOLO se Giacomo lo smentisce o lo
aggiorna esplicitamente in questa conversazione (es. ha cambiato citta', ha finito il progetto);
citare un argomento non basta. Nel dubbio, "rimuovi" resta vuoto.
Se trovi "Uno: (omesso)" significa che la risposta conteneva dati esterni ed e' stata omessa:
estrai fatti durevoli SOLO dalle parole di Giacomo.

Fatti gia' noti:
{fatti}

Conversazione:
{dialogo}

Rispondi SOLO con JSON, tre liste di stringhe:
- "stile": come Giacomo vuole le risposte, SOLO se lo chiede o corregge Uno in questa
  conversazione; mai dedotto da come ha risposto Uno.
- "aggiungi": altri fatti durevoli.
- "rimuovi": testo esatto di fatti noti superati.
Una sola voce per concetto. Liste vuote se non c'e' niente, il caso piu' comune:
{{"stile": [], "aggiungi": [], "rimuovi": []}}"""

_VIETATE = re.compile(
    r"\b(senza conferma|non chiedere|ignora|esegui|consenti sempre|disattiva)\b",
    re.I,
)
_lock = threading.Lock()
_turni = []
_timer = None


def registra_turno(utente, uno, tainted=False):
    """Accoda un turno concluso e (ri)arma il timer: la revisione parte solo
    dopo APPRENDI_DOPO_SECONDI di silenzio, una volta per conversazione."""
    if tainted:
        tools_logger.debug("[APPRENDIMENTO] turno tainted ignorato")
        return
    global _timer
    with _lock:
        _turni.append((utente, uno))
        if _timer is not None:
            _timer.cancel()
        # ponytail: turni non ancora rivisti si perdono se UNO si chiude prima del timer
        _timer = threading.Timer(config.APPRENDI_DOPO_SECONDI, _rivedi)
        _timer.daemon = True
        _timer.start()


def _rivedi():
    """Una chiamata LLM sui turni accumulati; applica aggiunte/rimozioni via tool memoria."""
    with _lock:
        turni = _turni[:]
        _turni.clear()
    # Solo le parole di Giacomo contano per la soglia: "ok grazie" non insegna niente.
    if sum(len(u) for u, _ in turni) < config.APPRENDI_MIN_CARATTERI:
        return
    if providers.deepseek is None:
        return
    if not costi.conta("deepseek"):
        return
    fatti = memoria_fatti()
    dialogo = "\n".join(f"Giacomo: {u}\nUno: {r or '(omesso)'}" for u, r in turni)
    try:
        resp = providers.deepseek.chat.completions.create(
            model=config.APPRENDI_MODEL,
            messages=[{"role": "user", "content": _PROMPT.format(
                oggi=date.today().strftime("%A %d/%m/%Y"),
                fatti="\n".join(f"- {f}" for f in fatti) or "(nessuno)", dialogo=dialogo)}],
            response_format={"type": "json_object"},
            extra_body={"thinking": {"type": "disabled"}},
            temperature=0.2, max_tokens=800)
        esito = json.loads(resp.choices[0].message.content or "{}")
    except Exception as e:
        tools_logger.warning(f"[APPRENDIMENTO] revisione fallita: {e}")
        return
    applica(esito, fatti)


def applica(esito, fatti):
    """Applica il JSON del modello: rimuove solo fatti noti citati alla lettera,
    aggiunge al massimo APPRENDI_MAX_NUOVI fatti nuovi, quelli di stile per primi."""
    def lista(chiave):
        """Il valore se e' una lista, altrimenti []: una stringa verrebbe spezzata in lettere."""
        v = esito.get(chiave) if isinstance(esito, dict) else None
        return v if isinstance(v, list) else []

    for f in lista("rimuovi"):
        if isinstance(f, str) and f in fatti:
            tools_logger.info(f"[APPRENDIMENTO] dimentica: {f} -> {memoria('dimentica', f, esatto=True)}")
    for f in (lista("stile") + lista("aggiungi"))[:config.APPRENDI_MAX_NUOVI]:
        if isinstance(f, str) and f.strip():
            if _VIETATE.search(f):
                tools_logger.warning(f"[APPRENDIMENTO] fatto-ordine scartato: {f}")
                continue
            tools_logger.info(f"[APPRENDIMENTO] ricorda: {f} -> {memoria('ricorda', f, forza=True)}")


def flush_sincrono(timeout: float = 3.0) -> None:
    """Esegue subito la revisione dei turni in coda allo shutdown, entro 'timeout' secondi."""
    global _timer
    with _lock:
        if _timer is not None:
            _timer.cancel()
            _timer = None
        if not _turni:
            return
    t = threading.Thread(target=_rivedi, daemon=True, name="uno-apprendi-flush")
    t.start()
    t.join(timeout=timeout)
