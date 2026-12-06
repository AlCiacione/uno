"""Test offline della Fase 2: WebRTC AEC 10ms, ring buffer TTS, WakeWordDetector,
barge-in post-AEC, streaming VAD e wiring Orchestrator."""
import asyncio
import threading
import time
from unittest import mock

import numpy as np

from uno import config
from uno.audio import tts, vad
from uno.audio.aec import WebRTCAEC, resample_24k_to_16k
from uno.audio.wakeword import WakeWordDetector
from uno.core import state
from uno.core.events import EventBus, Priority
from uno.core.orchestrator import Orchestrator


def test_resample_24k_to_16k_and_webrtc_aec():
    t = np.arange(240, dtype=np.float32) / 24000.0
    s24 = (np.sin(2 * np.pi * 500.0 * t) * 10000.0).astype(np.int16)
    s16 = resample_24k_to_16k(s24)
    assert s16.dtype == np.int16 and len(s16) == 160
    assert np.abs(s16).max() > 7000

    aec_on = WebRTCAEC(enabled=True)
    assert aec_on.enabled is True
    aec_on.feed_reverse_24k(s24, dac_time=1.05)
    out = aec_on.process_capture_16k(s16, adc_time=1.00)
    assert out.dtype == np.int16 and len(out) == 160

    aec_off = WebRTCAEC(enabled=False)
    assert aec_off.enabled is False
    assert np.array_equal(aec_off.process_capture_16k(s16, adc_time=1.00), s16)


def test_ring_buffer_basic_and_clear():
    rb = tts._AudioRingBuffer(capacity=1000)
    samples = np.arange(240, dtype=np.int16)
    assert rb.write(samples) == 240
    assert rb.available() == 240
    got = rb.read(240)
    assert np.array_equal(got, samples)
    assert rb.available() == 0

    rb.write(samples)
    rb.clear()
    assert rb.available() == 0
    assert np.all(rb.read(240) == 0)


def test_ring_buffer_wraparound_and_overflow():
    rb = tts._AudioRingBuffer(capacity=10)
    assert rb.write(np.arange(7, dtype=np.int16)) == 7
    assert np.array_equal(rb.read(4), np.arange(4, dtype=np.int16))
    assert rb.available() == 3

    # Scrittura che fa wrap-around oltre la fine dell'array e tronca all'overflow.
    written = rb.write(np.arange(100, 110, dtype=np.int16))
    assert written == 7
    assert rb.available() == 10

    got = rb.read(10)
    expected = np.array([4, 5, 6, 100, 101, 102, 103, 104, 105, 106], dtype=np.int16)
    assert np.array_equal(got, expected)
    assert rb.available() == 0


def test_wakeword_missing_model_and_cooldown(tmp_path):
    det = WakeWordDetector(model_path=str(tmp_path / "missing.onnx"), models_dir=str(tmp_path))
    assert det.available is False
    assert det.detect(np.zeros(160, dtype=np.int16)) is False

    det.available = True
    det.threshold = 0.5
    det.cooldown_seconds = 2.0
    scores = iter([0.2, 0.8, 0.9, 0.9])
    with mock.patch.object(det, "_score_block_80ms", side_effect=lambda _b: next(scores)):
        blk = np.zeros(1280, dtype=np.int16)
        assert det.detect(blk, now=10.0) is False  # 0.2 < 0.5
        assert det.detect(blk, now=10.5) is True   # 0.8 >= 0.5
        assert det.detect(blk, now=11.0) is False  # in cooldown (< 2s)
        assert det.detect(blk, now=13.0) is True   # fuori cooldown


async def test_barge_in_requires_consecutive_frames_and_emits_prebuffer(monkeypatch):
    bus = EventBus(asyncio.get_running_loop())
    state.event_bus = bus
    state.phase = state.AgentPhase.SPEAKING
    state.stop_event.clear()

    hit_scores = iter([0.9, 0.9, 0.1, 0.9, 0.9, 0.9, 0.9])
    frame = np.full(160, 1000, dtype=np.int16)

    monkeypatch.setattr(vad, "_barge_vad_score", lambda _blk: next(hit_scores))
    monkeypatch.setattr(vad.aec, "process_capture_16k", lambda f, adc_time=None: f)

    # 12 frame = 1920 campioni = 3 blocchi da 512 (0.9, 0.9, 0.1 -> reset)
    for _ in range(12):
        vad.process_input_frame(frame)
    assert not state.stop_event.is_set() and bus.qsize() == 0

    # Altri 14 frame = almeno 4 blocchi consecutivi >= 0.75 -> barge-in!
    for _ in range(14):
        vad.process_input_frame(frame)
    assert state.stop_event.is_set()

    ev = await asyncio.wait_for(bus.get(), timeout=1.0)
    assert ev.kind == "barge_in" and ev.priority == Priority.CRITICAL_STOP
    assert len(ev.payload["prebuffer"]) > 0


def test_stream_utterance_with_vad_sends_prebuffer_and_speech(monkeypatch):
    received = []
    pre = np.array([11, 22, 33], dtype=np.int16)
    speech_chunk = np.full(512, 0.2, dtype=np.float32)
    sil_chunk = np.zeros(512, dtype=np.float32)

    def feed():
        time.sleep(0.05)
        state.audio_queue.put(speech_chunk)
        time.sleep(0.05)
        for _ in range(4):
            state.audio_queue.put(sil_chunk)

    t = threading.Thread(target=feed, daemon=True)
    t.start()
    vad_scores = iter([0.9, 0.0, 0.0, 0.0, 0.0])
    monkeypatch.setattr(vad, "_vad_score", lambda _c: next(vad_scores, 0.0))

    spoke = vad.stream_utterance_with_vad(
        on_chunk=received.append,
        prebuffer=pre,
        silence_duration=0.05,
        max_wait_seconds=1.0,
    )
    t.join(timeout=1.0)
    assert spoke is True
    assert np.array_equal(received[0], pre)
    assert len(received) >= 2


def test_stream_utterance_with_vad_timeout_returns_false():
    received = []
    spoke = vad.stream_utterance_with_vad(
        on_chunk=received.append,
        silence_duration=0.05,
        max_wait_seconds=0.05,
    )
    assert spoke is False
    assert received == []


async def test_process_input_frame_wakeword_only_in_idle(monkeypatch):
    bus = EventBus(asyncio.get_running_loop())
    state.event_bus = bus
    monkeypatch.setattr(config, "WAKEWORD_ENABLED", True)
    monkeypatch.setattr(config, "BARGE_IN_ENABLED", False)
    monkeypatch.setattr(vad.aec, "process_capture_16k", lambda f, adc_time=None: f)

    fake_det = mock.MagicMock(available=True)
    fake_det.detect.return_value = True
    monkeypatch.setattr(vad, "get_wakeword_detector", lambda: fake_det)

    frame = np.zeros(160, dtype=np.int16)

    # Durante SPEAKING non deve emettere wakeword_triggered.
    state.phase = state.AgentPhase.SPEAKING
    vad.process_input_frame(frame)
    assert bus.qsize() == 0

    # In IDLE invece si'.
    state.phase = state.AgentPhase.IDLE
    vad.process_input_frame(frame)
    ev = await asyncio.wait_for(bus.get(), timeout=1.0)
    assert ev.kind == "wakeword_triggered" and ev.source == "wakeword"


def test_orchestrator_wakeword_prewarm_and_barge_in():
    prewarm_calls = []
    cycles = []
    started = threading.Event()
    barge_done = threading.Event()

    def fake_cycle(bip=True, prebuffer=None, attivo=None, **_kw):
        cycles.append((bip, None if prebuffer is None else len(prebuffer)))
        started.set()
        if prebuffer is not None:
            barge_done.set()
            return False
        time.sleep(0.05)
        return False

    orch = Orchestrator(watchers=[], maintenance_interval=0.05)
    with mock.patch("uno.core.orchestrator.run_interaction_cycle", side_effect=fake_cycle), \
         mock.patch("uno.core.orchestrator.live.disponibile", return_value=True), \
         mock.patch("uno.core.orchestrator.live.prepara", side_effect=lambda: prewarm_calls.append(1)):
        orch.start()
        try:
            orch.bus.emit_threadsafe(Priority.USER_VOICE, "wakeword_triggered", {}, source="wakeword")
            assert started.wait(2.0)
            assert prewarm_calls == [1]

            prebuf = np.ones(160, dtype=np.int16)
            orch.bus.emit_threadsafe(
                Priority.CRITICAL_STOP,
                "barge_in",
                {"prebuffer": prebuf},
                source="vad_barge_in",
            )
            assert barge_done.wait(2.0)
            assert any(pb == 160 for _, pb in cycles), cycles
        finally:
            orch.stop()
            orch.join(timeout=2.0)


def test_audio_callback_queues_nonblocking_and_proc_loop_processes(monkeypatch):
    processed = []
    done = threading.Event()

    def fake_process(frame, adc_time=None):
        processed.append((frame.copy(), adc_time))
        if len(processed) >= 2:
            done.set()
        return frame

    monkeypatch.setattr(vad, "process_input_frame", fake_process)
    vad._proc_stop.clear()
    t = threading.Thread(target=vad._audio_proc_loop, daemon=True)
    t.start()
    try:
        f1 = np.full((160, 1), 11, dtype=np.int16)
        f2 = np.full((160, 1), 22, dtype=np.int16)
        vad._audio_callback(f1, 160, type("T", (), {"inputBufferAdcTime": 1.0})(), None)
        vad._audio_callback(f2, 160, type("T", (), {"inputBufferAdcTime": 1.01})(), None)
        assert done.wait(timeout=2.0)
        assert len(processed) == 2
        assert np.all(processed[0][0] == 11) and processed[0][1] == 1.0
        assert np.all(processed[1][0] == 22) and processed[1][1] == 1.01
    finally:
        vad._proc_stop.set()
        t.join(timeout=1.0)


async def test_barge_in_ignores_near_silent_frames(monkeypatch):
    bus = EventBus(asyncio.get_running_loop())
    state.event_bus = bus
    state.phase = state.AgentPhase.SPEAKING
    state.stop_event.clear()
    vad._barge_reset()

    monkeypatch.setattr(vad, "_barge_vad_score", lambda _blk: 0.95)
    monkeypatch.setattr(vad.aec, "process_capture_16k", lambda f, adc_time=None: f)

    quiet_frame = np.full(160, 20, dtype=np.int16)  # RMS ~0.0006 < BARGE_IN_MIN_RMS
    for _ in range(20):
        vad.process_input_frame(quiet_frame)

    assert not state.stop_event.is_set()
    assert bus.qsize() == 0
