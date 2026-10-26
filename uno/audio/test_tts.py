"""Self-check minimo: `python -m uno.audio.test_tts` dalla root del progetto.
Muto (nessun suono), ma serve la rete per Edge."""
import concurrent.futures as cf
import threading
from unittest import mock

import numpy as np
from edge_tts.exceptions import NoAudioReceived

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

    # Effetto voce a blocchi: stesso audio che in un colpo solo (lo streaming
    # non deve cambiare il suono), qualunque sia il taglio dei blocchi.
    rng = np.random.default_rng(0)
    voce = (rng.standard_normal(24000) * 3000).astype(np.int16)
    intero = tts._apply_voice_effect(voce)
    fx, tagli = tts._EffettoVoce(), [0, 1, 700, 2880, 9000, 24000]
    pezzi = [fx.processa(voce[a:b]) for a, b in zip(tagli, tagli[1:])] + [fx.processa(voce[:0], fine=True)]
    a_blocchi = np.concatenate(pezzi)
    assert len(a_blocchi) == len(intero) == len(voce), (len(a_blocchi), len(intero))
    assert np.abs(a_blocchi.astype(int) - intero.astype(int)).max() <= 1

    # Scelta della voce, chunk per chunk. Offline: _edge_blocchi produce
    # blocchi di audio Edge o solleva; l'engine effettivamente usato viene
    # registrato in `engines`. Copre: (1) NoAudioReceived su un chunk mentre
    # Edge e' su -> retry Edge, niente switch di voce; (2) retry vuoto o rete
    # giu -> SAPI agganciata per il resto della risposta (una voce sola).
    _EDGE = np.ones(3, dtype=np.int16)
    _EMPTY = np.zeros(0, dtype=np.int16)

    def _play(n_chunks, edge_outcomes):
        """Riproduce n_chunks. edge_outcomes: coda di esiti di _edge_blocchi (array
        o eccezione), consumata solo quando un chunk prova davvero Edge (i chunk
        agganciati a SAPI non la toccano). Ritorna (motori usati, stato latch)."""
        engines, seq = [], iter(edge_outcomes)

        def fake_edge(_fut):
            out = next(seq)
            if isinstance(out, BaseException):
                raise out
            if len(out) > 0:  # audio vero = voce Edge; array vuoto = stream senza audio
                engines.append("edge")
                return iter([out])
            return iter([])

        def fake_sapi(_t):
            engines.append("sapi")
            return np.ones(2, dtype=np.int16)

        tts.drain_pending()
        with mock.patch.object(tts, "_edge_blocchi", fake_edge), \
             mock.patch.object(tts, "_sapi_pcm", fake_sapi), \
             mock.patch.object(tts, "avvia_sintesi", lambda t: cf.Future()):
            for i in range(n_chunks):
                list(tts._blocchi(f"c{i}", cf.Future()))
        return engines, tts._sapi_latched

    # (1) primo chunk vuoto ma Edge su: il retry recupera -> resta Edge, niente latch.
    eng, latched = _play(2, [NoAudioReceived(), _EDGE, _EDGE])
    assert eng == ["edge", "edge"] and latched is False, (eng, latched)

    # (2a) vuoto anche al retry -> SAPI + latch; il chunk dopo resta SAPI.
    eng, latched = _play(2, [NoAudioReceived(), _EMPTY])
    assert eng == ["sapi", "sapi"] and latched is True, (eng, latched)

    # (2b) errore di rete vero -> SAPI + latch subito, senza retry.
    eng, latched = _play(2, [OSError("rete giu")])
    assert eng == ["sapi", "sapi"] and latched is True, (eng, latched)

    # (2c) primo chunk Edge OK, poi un altro chunk crolla ('Connector is closed'
    # o simili): SAPI + latch, e da li' in poi resta SAPI (niente flip-flop).
    eng, latched = _play(3, [_EDGE, RuntimeError("Connector is closed."), _EDGE])
    assert eng == ["edge", "sapi", "sapi"] and latched is True, (eng, latched)

    # Invariante: nessun connettore aiohttp condiviso a modulo (lo chiuderebbe la
    # prima sintesi che finisce, facendo fallire le altre in volo).
    assert not hasattr(tts, "_connector"), "connettore condiviso reintrodotto"

    tts.drain_pending()
    assert tts._sapi_latched is False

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
