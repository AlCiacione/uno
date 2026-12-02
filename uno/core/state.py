"""Stato condiviso in-process tra i thread di UNO: code audio/TTS, flag di controllo e metriche di latenza."""
from dataclasses import dataclass, field
from enum import Enum
import queue
import threading


class AgentPhase(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    SPEAKING = "SPEAKING"
    CONFIRMING = "CONFIRMING"


@dataclass
class PCState:
    active_window_title: str = ""
    active_process: str = ""
    is_fullscreen: bool = False
    mic_in_use_by_others: bool = False
    cpu_pct: float = 0.0
    ram_pct: float = 0.0
    idle_seconds: float = 0.0
    updated_at: float = 0.0


@dataclass
class TurnContext:
    turn_id: int = 0
    source: str = ""
    user_text: str = ""
    tainted: bool = False
    taint_sources: list[str] = field(default_factory=list)
    started_at: float = 0.0

# --- Flag ed eventi di controllo ---
stop_event = threading.Event()        # interrompi tutto (barge-in / arresto)
processing_lock = threading.Lock()    # un ciclo di interazione alla volta

# --- Code tra i thread audio ---
audio_queue = queue.Queue()           # chunk audio grezzi dal microfono
tts_queue = queue.Queue(maxsize=3)    # frasi in attesa di riproduzione (formato: vedi tts.py)

# --- Stato UI e metriche del ciclo corrente ---
muted = False                         # menu UI: silenzia voce e suoni
mic_level = 0.0                       # RMS dell'ultimo blocco microfono (pallino pulsante)
tts_level = 0.0                       # RMS dell'ultimo blocco di voce riprodotto
timing = {}                           # misure di latenza del ciclo corrente (main.py / tts.py)
turno_utente = 0                      # contatore dei messaggi di Giacomo (per il tool 'conferma')
testo_utente = ""                     # testo dell'ultimo messaggio di Giacomo
turno_tainted = False                 # True se il turno corrente ha letto dati esterni non fidati

# --- Pub-sub verso la UI Tkinter (thread-safe) ---
ui_app = None                         # riferimento all'app UI, None finche' non e' avviata
_ui_status_queue = queue.Queue(maxsize=16)   # colori di stato in attesa di essere applicati dal main thread

# --- Stato UNO 3.0 (core asyncio) ---
pc_state = PCState()
phase = AgentPhase.IDLE
event_bus = None


def set_status(color_hex):
    """Chiamabile da qualunque thread: accoda il colore, non tocca Tkinter."""
    if ui_app is None:
        return
    try:
        _ui_status_queue.put_nowait(color_hex)
    except Exception:
        pass


def poll_status():
    """Consumato dal main thread (UI) per applicare i colori in coda."""
    colors = []
    try:
        while True:
            colors.append(_ui_status_queue.get_nowait())
    except queue.Empty:
        pass
    return colors
