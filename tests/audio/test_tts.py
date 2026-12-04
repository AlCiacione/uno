"""Test TTS: DSP a blocchi, fallback/latch SAPI, callback AEC e test di rete opzionali."""
import concurrent.futures as cf
import threading
import time
import types
from unittest import mock

import numpy as np
import pytest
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


def test_drain_pending_cancels_futures_and_sets_done():
    order = []
    for i in range(3):
        tts.say(f"Frase da scartare {i}.", _Done(i, order))
    items = list(state.tts_queue.queue)
    tts.drain_pending()
    assert state.tts_queue.empty()
    assert all(fut.cancelled() and done.is_set() for _t, fut, done in items)


def test_effetto_voce_streaming_matches_single_pass():
    rng = np.random.default_rng(0)
    voce = (rng.standard_normal(24000) * 3000).astype(np.int16)
    intero = tts._EffettoVoce().processa(voce, fine=True)

    fx, tagli = tts._EffettoVoce(), [0, 1, 700, 2880, 9000, 24000]
    pezzi = [fx.processa(voce[a:b]) for a, b in zip(tagli, tagli[1:])] + [fx.processa(voce[:0], fine=True)]
    a_blocchi = np.concatenate(pezzi)

    assert len(a_blocchi) == len(intero) == len(voce)
    assert np.abs(a_blocchi.astype(int) - intero.astype(int)).max() <= 1


@pytest.mark.parametrize(
    ("n_chunks", "edge_outcomes", "expected_engines", "expected_latched"),
    [
        # (1) primo chunk vuoto ma Edge su: il retry recupera -> resta Edge, niente latch.
        (2, [NoAudioReceived(), np.ones(3, dtype=np.int16), np.ones(3, dtype=np.int16)], ["edge", "edge"], False),
        # (2a) vuoto anche al retry -> SAPI + latch; il chunk dopo resta SAPI.
        (2, [NoAudioReceived(), np.zeros(0, dtype=np.int16)], ["sapi", "sapi"], True),
        # (2b) errore di rete vero -> SAPI + latch subito, senza retry.
        (2, [OSError("rete giu")], ["sapi", "sapi"], True),
        # (2c) primo chunk Edge OK, poi crolla mid-stream -> SAPI + latch senza flip-flop.
        (
            3,
            [np.ones(3, dtype=np.int16), RuntimeError("Connector is closed."), np.ones(3, dtype=np.int16)],
            ["edge", "sapi", "sapi"],
            True,
        ),
    ],
)
def test_voice_fallback_and_sapi_latch(n_chunks, edge_outcomes, expected_engines, expected_latched):
    engines, seq = [], iter(edge_outcomes)

    def fake_edge(_fut):
        out = next(seq)
        if isinstance(out, BaseException):
            raise out
        if len(out) > 0:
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

    assert engines == expected_engines
    assert tts._sapi_latched is expected_latched


def test_no_shared_aiohttp_connector_invariant():
    assert not hasattr(tts, "_connector"), "connettore condiviso reintrodotto"


def test_output_callback_respects_muted_and_stop_event_and_feeds_aec(monkeypatch):
    fed = []
    monkeypatch.setattr(tts.aec, "feed_reverse_24k", lambda frame, dac_time=None: fed.append((frame.copy(), dac_time)))

    tts._ring_buffer.write(np.full(240, 1000, dtype=np.int16))
    outdata = np.zeros((240, 1), dtype=np.int16)
    time_info = types.SimpleNamespace(outputBufferDacTime=1.25)

    # Caso normale: legge 240 campioni e li invia all'AEC.
    state.muted = False
    state.stop_event.clear()
    tts._output_callback(outdata, 240, time_info, None)
    assert np.all(outdata[:, 0] == 1000)
    assert len(fed) == 1 and fed[0][1] == 1.25 and np.all(fed[0][0] == 1000)

    # Caso muted: svuota il ring buffer ed emette silenzio.
    tts._ring_buffer.write(np.full(240, 2000, dtype=np.int16))
    state.muted = True
    tts._output_callback(outdata, 240, time_info, None)
    assert np.all(outdata[:, 0] == 0)
    assert tts._ring_buffer.available() == 0


def test_earcon_play_raw_24k_mixes_and_survives_stop_event(monkeypatch):
    from uno.audio import earcon

    fed = []
    monkeypatch.setattr(tts.aec, "feed_reverse_24k", lambda frame, dac_time=None: fed.append(frame.copy()))
    state.muted = False
    state.stop_event.set()
    tts._ring_buffer.write(np.full(240, 5000, dtype=np.int16))

    earcon.play("barge")
    assert tts._earcon_buffer.available() > 0

    outdata = np.zeros((240, 1), dtype=np.int16)
    tts._output_callback(outdata, 240, None, None)
    assert tts._ring_buffer.available() == 0
    assert np.any(outdata[:, 0] != 0)
    assert len(fed) == 1 and np.array_equal(fed[0], outdata[:, 0])


def test_stop_worker_closes_stream_and_clears_ring_buffer(monkeypatch):
    fake_stream = mock.MagicMock()
    monkeypatch.setattr(tts, "_output_stream", fake_stream)
    tts._ring_buffer.write(np.ones(100, dtype=np.int16))

    tts.stop_worker()

    fake_stream.stop.assert_called_once()
    fake_stream.close.assert_called_once()
    assert tts._output_stream is None
    assert tts._ring_buffer.available() == 0


def test_barge_in_aborts_inflight_flusso_even_if_stop_event_clears_immediately():
    """Regressione: se stop_event viene azzerato dal turno nuovo prima che il worker TTS
    si svegli dal blocco del Flusso vecchio, _drain_gen tronca comunque il vecchio Flusso."""
    started = threading.Event()
    release_next = threading.Event()
    closed = threading.Event()

    def _gen():
        try:
            started.set()
            yield np.full(240, 1234, dtype=np.int16)
            release_next.wait(timeout=2.0)
            yield np.full(240, 5678, dtype=np.int16)
        finally:
            closed.set()

    tts._worker_stop.clear()
    tts._ring_buffer.clear()
    worker = threading.Thread(target=tts._worker, daemon=True)
    worker.start()
    try:
        state.tts_queue.put(("live", tts.Flusso(_gen()), None))
        assert started.wait(timeout=2.0)
        # Attendi che il primo chunk sia scritto nel ring buffer, poi simula barge-in
        # seguito immediatamente da stop_event.clear() del nuovo turno.
        deadline = time.monotonic() + 2.0
        while tts._ring_buffer.available() == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        state.stop_event.set()
        tts.drain_pending()
        state.stop_event.clear()  # race: il nuovo turno azzera stop_event prima del prossimo chunk
        release_next.set()

        assert closed.wait(timeout=2.0)
        assert tts.wait_idle(timeout=2.0)
        assert tts._ring_buffer.available() == 0
    finally:
        tts._worker_stop.set()
        worker.join(timeout=2.0)
        tts._worker_stop.clear()


@pytest.mark.network
def test_sapi_pcm_and_edge_worker_fifo_live():
    state.muted = True
    assert len(tts._sapi_pcm("Ciao, prova della voce di riserva.")) > 0

    order = []
    tts.start_worker()
    try:
        dones = [_Done(i, order) for i in range(3)]
        for i, d in enumerate(dones):
            tts.say(f"Questa e' la frase numero {i + 1}.", d)
        assert all(d.wait(60) for d in dones)
        assert order == [0, 1, 2]
        assert "primo_audio" in state.timing and "attesa_sintesi_max" in state.timing

        flush = threading.Event()
        state.tts_queue.put((None, None, flush))
        assert flush.wait(5)
    finally:
        tts.stop_worker()
