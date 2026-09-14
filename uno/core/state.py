"""Stato condiviso in-process tra i thread di UNO: code audio/TTS, flag di controllo e metriche di latenza."""
import queue
import threading

stop_event = threading.Event()        # interrompi tutto (barge-in / arresto)
processing_lock = threading.Lock()    # un ciclo di interazione alla volta

audio_queue = queue.Queue()           # chunk audio grezzi dal microfono
tts_queue = queue.Queue(maxsize=3)    # frasi in attesa di riproduzione (formato: vedi tts.py)

restart_mutex = threading.Lock()
restart_scheduled = False

muted = False                         # menu UI: silenzia voce e suoni
mic_level = 0.0                       # RMS dell'ultimo blocco microfono (pallino pulsante)
tts_level = 0.0                       # RMS dell'ultimo blocco di voce riprodotto
timing = {}                           # misure di latenza del ciclo corrente (main.py / tts.py)

ui_app = None
_ui_status_queue = queue.Queue(maxsize=16)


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
