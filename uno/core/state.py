"""Stato condiviso in-process tra i thread di UNO: code audio/TTS, flag di controllo e metriche di latenza."""
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import queue
import threading
import time


class AgentPhase(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    SPEAKING = "SPEAKING"
    CONFIRMING = "CONFIRMING"


@dataclass
class PCState:
    is_fullscreen: bool = False
    mic_in_use_by_others: bool = False
    ram_pct: float = 0.0
    updated_at: float = 0.0
    cpu_pct: float = 0.0
    app_attiva: str = ""
    titolo_attivo: str = ""
    inattivo_s: float = 0.0
    attivita: str = "lavoro"

    def __repr__(self) -> str:
        titolo = "<redacted>" if self.titolo_attivo else ""
        return (
            f"PCState(is_fullscreen={self.is_fullscreen!r}, "
            f"mic_in_use_by_others={self.mic_in_use_by_others!r}, "
            f"ram_pct={self.ram_pct!r}, cpu_pct={self.cpu_pct!r}, "
            f"app_attiva={self.app_attiva!r}, titolo_attivo={titolo!r}, "
            f"inattivo_s={self.inattivo_s!r}, attivita={self.attivita!r}, "
            f"updated_at={self.updated_at!r})"
        )


# --- Flag ed eventi di controllo ---
stop_event = threading.Event()        # interrompi tutto (barge-in / arresto)
processing_lock = threading.Lock()    # un ciclo di interazione alla volta

# --- Code tra i thread audio ---
audio_queue = queue.Queue()           # chunk audio grezzi dal microfono
tts_queue = queue.Queue(maxsize=3)    # frasi in attesa di riproduzione (formato: vedi tts.py)

# --- Stato UI e metriche del ciclo corrente ---
muted = False                         # menu UI: silenzia voce e suoni
mic_off = False                       # menu/hotkey/tool: microfono spento (stream resta aperto)
mic_assente = False                   # True se all'avvio o dopo scollegamento manca il microfono
mic_level = 0.0                       # RMS dell'ultimo blocco microfono (bordo/isola)
tts_level = 0.0                       # RMS dell'ultimo blocco di voce riprodotto
timing = {}                           # misure di latenza del ciclo corrente (main.py / tts.py)
turno_utente = 0                      # contatore dei messaggi di Giacomo (per il tool 'conferma')
testo_utente = ""                     # testo dell'ultimo messaggio di Giacomo
sottotitolo = ""                      # testo detto da UNO nel turno corrente (o appena concluso)
sottotitolo_ts = 0.0                  # monotonic timestamp dell'ultimo aggiornamento di sottotitolo
tool_in_corso = False                 # True mentre Live sta eseguendo uno o piu' tool nel turno
# --- Stato taint e sicurezza ------------------------------------------------
_taint_lock = threading.Lock()
turno_tainted = False                 # True se la sessione ha letto dati esterni non fidati
taint_sources: list[str] = []         # fonti che hanno attivato il taint nella sessione
session_read_snippets: list[str] = [] # ultimi contenuti di file locali letti (anti-esfiltrazione)
tainted_outbound_count = 0            # chiamate outbound effettuate nel turno tainted corrente
outbound_testi: list[str] = []        # testi usciti in contesto tainted (segreti spezzati in piu' chiamate)

# --- Pub-sub e condizioni verso la UI (thread-safe) -------------------------
ui_app = None                         # riferimento all'app UI, None finche' non e' avviata
_ui_wyhiwr_queue = queue.Queue(maxsize=8)    # payload popup WYHIWR (dict=mostra, None=chiudi)
_condizioni_lock = threading.Lock()
condizioni: dict[str, tuple[str, str, float, str]] = {}  # codice -> (livello, testo, da_quando, ora_hhmm)

# --- Stato UNO 3.0 (core asyncio) ---
pc_state = PCState()
phase = AgentPhase.IDLE
event_bus = None
dnd_fino_a: float | None = None      # timestamp epoch fino a cui Non disturbare manuale e' attivo
rete_ok = True                        # stato connettivita' aggiornato dal ContextWatcher (D5 -> G2)
policy_ref = None                     # riferimento a PolicyEngine per il tool avvisi() (D4)


def segnala(codice: str, testo: str, livello: str = "avviso") -> None:
    """Attiva una condizione persistente in UI; preserva timestamp originale se gia' attiva."""
    with _condizioni_lock:
        esistente = condizioni.get(codice)
        if esistente is not None and esistente[0] == livello and esistente[1] == testo:
            return
        condizioni[codice] = (livello, testo, time.monotonic(), datetime.now().strftime("%H:%M"))


def risolvi(codice: str) -> None:
    """Rimuove una condizione persistente risolta."""
    with _condizioni_lock:
        condizioni.pop(codice, None)


def condizioni_attive() -> list[tuple[str, str, str, float, str]]:
    """Restituisce uno snapshot [(codice, livello, testo, da_quando, ora_hhmm), ...]."""
    with _condizioni_lock:
        return [(c, lv, txt, ts, ora) for c, (lv, txt, ts, ora) in condizioni.items()]


def pulisci_condizioni() -> None:
    """Svuota tutte le condizioni attive (uso test)."""
    with _condizioni_lock:
        condizioni.clear()


def push_avviso_ui(conteggio: int, testo: str = "") -> None:
    """Mostra o rimuove la condizione 'avviso' nell'isola/tray per gli avvisi in coda."""
    if conteggio > 0:
        msg = testo or ("1 avviso in attesa" if conteggio == 1 else f"{conteggio} avvisi in attesa")
        segnala("avvisi_in_coda", msg, "avviso")
    else:
        risolvi("avvisi_in_coda")


def push_wyhiwr_ui(payload: dict | None) -> None:
    """Chiamabile da qualunque thread: accoda richiesta apertura/chiusura popup WYHIWR."""
    if ui_app is None:
        return
    try:
        _ui_wyhiwr_queue.put_nowait(payload)
    except queue.Full:
        try:
            _ui_wyhiwr_queue.get_nowait()
        except queue.Empty:
            pass
        try:
            _ui_wyhiwr_queue.put_nowait(payload)
        except queue.Full:
            pass


def poll_wyhiwr_ui() -> list[dict | None]:
    """Consumato dal main thread (UI) per aggiornare il popup WYHIWR."""
    items = []
    try:
        while True:
            items.append(_ui_wyhiwr_queue.get_nowait())
    except queue.Empty:
        pass
    return items


def mark_tainted(source: str) -> None:
    """Attiva turno_tainted e registra la fonte (dedup, max 10)."""
    global turno_tainted
    src = str(source or "esterno").strip()
    with _taint_lock:
        turno_tainted = True
        if src and src not in taint_sources:
            taint_sources.append(src)
            if len(taint_sources) > 10:
                del taint_sources[:-10]


def record_local_read(text: str) -> None:
    """Memorizza un estratto del file locale letto nella sessione per anti-esfiltrazione."""
    if not text:
        return
    snippet = text[:2000]
    with _taint_lock:
        session_read_snippets.append(snippet)
        if len(session_read_snippets) > 10:
            del session_read_snippets[:-10]


def record_outbound(text: str, *, count: bool = True) -> None:
    """Registra un testo outbound in contesto tainted in modo thread-safe."""
    global tainted_outbound_count
    with _taint_lock:
        outbound_testi.append(text)
        if count:
            tainted_outbound_count += 1


def reset_taint() -> None:
    """Azzera taint, fonti e snippet locali (chiamato a nuova sessione Live o reset manuale)."""
    global turno_tainted, tainted_outbound_count
    with _taint_lock:
        turno_tainted = False
        tainted_outbound_count = 0
        taint_sources.clear()
        session_read_snippets.clear()
        outbound_testi.clear()
