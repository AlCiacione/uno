"""Self-check minimo: `python -m uno.audio.test_tts` dalla root del progetto.
Muto (nessun suono), ma serve la rete per Edge."""
import threading

from uno.audio import tts
from uno.core import state


class _Done(threading.Event):
    """Evento done che registra l'ordine in cui il worker lo rilascia."""

    def __init__(self, n, order):
        super().__init__()
        self.n, self.order = n, order

    def set(self):
        self.order.append(self.n)
        super().set()


def demo():
    """Esercita in sequenza drain_pending, fallback SAPI, ordine FIFO del
    worker, speak_blocking e il flush di coda. Solleva AssertionError se
    qualcosa non torna."""
    state.muted = True
    order = []

    # drain_pending (worker non ancora avviato): annulla le sintesi e rilascia i done.
    for i in range(3):
        tts.say(f"Frase da scartare {i}.", _Done(i, order))
    items = list(state.tts_queue.queue)
    tts.drain_pending()
    assert state.tts_queue.empty()
    assert all(fut.cancelled() and done.is_set() for _t, fut, done in items)

    # Voce di riserva: PCM non vuoto, senza riprodurlo.
    assert len(tts._sapi_pcm("Ciao, prova della voce di riserva.")) > 0

    tts.start_worker()
    order.clear()
    state.timing.clear()
    dones = [_Done(i, order) for i in range(3)]
    for i, d in enumerate(dones):
        tts.say(f"Questa e' la frase numero {i + 1}.", d)
    assert all(d.wait(60) for d in dones)
    assert order == [0, 1, 2], order
    assert "primo_audio" in state.timing and "attesa_sintesi_max" in state.timing, state.timing

    tts.speak_blocking("Conferma.")
    flush = threading.Event()
    state.tts_queue.put((None, None, flush))
    assert flush.wait(5)
    print("ok")


if __name__ == "__main__":
    demo()
