"""Stato condiviso in-process tra i thread di UNO: code audio/TTS, flag di controllo e metriche di latenza."""
import queue
import threading

# --- Flag ed eventi di controllo ---
stop_event = threading.Event()        # interrompi tutto (barge-in / arresto)
processing_lock = threading.Lock()    # un ciclo di interazione alla volta

# --- Code tra i thread audio ---
audio_queue = queue.Queue()           # chunk audio grezzi dal microfono
tts_queue = queue.Queue(maxsize=3)    # frasi in attesa di riproduzione (formato: vedi tts.py)

# --- Riavvio programmato ---
restart_lock = threading.Lock()       # preso da chi ha gia' programmato il riavvio

# --- Stato UI e metriche del ciclo corrente ---
muted = False                         # menu UI: silenzia voce e suoni
mic_level = 0.0                       # RMS dell'ultimo blocco microfono (pallino pulsante)
tts_level = 0.0                       # RMS dell'ultimo blocco di voce riprodotto
timing = {}                           # misure di latenza del ciclo corrente (main.py / tts.py)
turno_utente = 0                      # contatore dei messaggi di Giacomo (per il tool 'conferma')
testo_utente = ""                     # testo dell'ultimo messaggio di Giacomo

# --- Pub-sub verso la UI Tkinter (thread-safe) ---
ui_app = None                         # riferimento all'app UI, None finche' non e' avviata
_ui_status_queue = queue.Queue(maxsize=16)   # colori di stato in attesa di essere applicati dal main thread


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
