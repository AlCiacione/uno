import queue
import threading

stop_event = threading.Event()        # interrompi tutto (barge-in / arresto)
shutdown_event = threading.Event()    # chiudi il worker TTS
processing_lock = threading.Lock()    # un ciclo di interazione alla volta

audio_queue = queue.Queue()           # chunk audio grezzi dal microfono
tts_queue = queue.Queue(maxsize=3)    # elementi (testo, done_event|None)

restart_mutex = threading.Lock()
restart_scheduled = False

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
