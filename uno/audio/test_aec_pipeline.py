"""Self-check offline della Fase 2: WebRTC AEC 10ms, ring buffer TTS,
WakeWordDetector, barge-in post-AEC, streaming VAD e wiring Orchestrator.

`uv run python -m uno.audio.test_aec_pipeline` dalla root del progetto.
"""
import asyncio
import logging
import os
import tempfile
import threading
import time
from unittest import mock

import numpy as np

logging.disable(logging.CRITICAL)

from uno import config
from uno.audio import tts, vad
from uno.audio.aec import WebRTCAEC, resample_24k_to_16k
from uno.audio.wakeword import WakeWordDetector
from uno.core import state
from uno.core.events import Event, EventBus, Priority
from uno.core.orchestrator import Orchestrator


def _test_resample_e_aec():
    # Sinusoide 500 Hz @ 24 kHz (240 campioni) -> 16 kHz (160 campioni).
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


def _test_ring_buffer_tts():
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


def _test_wakeword():
    empty_dir = tempfile.mkdtemp()
    det = WakeWordDetector(model_path=os.path.join(empty_dir, "missing.onnx"), models_dir=empty_dir)
    assert det.available is False
    assert det.detect(np.zeros(160, dtype=np.int16)) is False

    # Simula detector disponibile con score controllato e cooldown.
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


def _test_barge_in_e_streaming_vad():
    loop = asyncio.new_event_loop()
    bus = EventBus(loop)
    old_bus, old_phase = state.event_bus, state.phase
    state.event_bus = bus
    state.phase = state.AgentPhase.SPEAKING
    state.stop_event.clear()
    vad._barge_reset()
    vad._prebuffer.clear()

    try:
        # 2 blocchi da 512 (8 frame da 10 ms = 1280 campioni -> 2 blocchi da 512): NON deve scattare.
        hit_scores = [0.9, 0.9, 0.1, 0.9, 0.9, 0.9, 0.9]
        idx = {"i": 0}

        def fake_barge_score(_blk):
            v = hit_scores[idx["i"]]
            idx["i"] += 1
            return v

        frame = np.full(160, 1000, dtype=np.int16)
        with mock.patch.object(vad, "_barge_vad_score", side_effect=fake_barge_score), \
             mock.patch.object(vad.aec, "process_capture_16k", side_effect=lambda f, adc_time=None: f):
            # 12 frame = 1920 campioni = 3 blocchi da 512 (0.9, 0.9, 0.1 -> reset)
            for _ in range(12):
                vad.process_input_frame(frame)
            assert not state.stop_event.is_set() and bus.qsize() == 0

            # Altri 14 frame = almeno 4 blocchi consecutivi >= 0.75 -> barge-in!
            for _ in range(14):
                vad.process_input_frame(frame)
            assert state.stop_event.is_set()

        ev = loop.run_until_complete(asyncio.wait_for(bus.get(), timeout=1.0))
        assert ev.kind == "barge_in" and ev.priority == Priority.CRITICAL_STOP
        assert len(ev.payload["prebuffer"]) > 0
    finally:
        state.stop_event.clear()
        vad._barge_reset()
        state.event_bus, state.phase = old_bus, old_phase
        loop.close()

    # stream_utterance_with_vad: invia prebuffer + chunk parlati in tempo reale prima del silenzio.
    state.stop_event.clear()
    while not state.audio_queue.empty():
        state.audio_queue.get_nowait()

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
    with mock.patch.object(vad, "_vad_score", side_effect=lambda _c: next(vad_scores, 0.0)):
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


def _test_orchestrator_wakeword_e_barge_in():
    prewarm_calls = []
    cycles = []
    started = threading.Event()
    barge_done = threading.Event()

    def fake_cycle(bip=True, prebuffer=None):
        cycles.append((bip, None if prebuffer is None else len(prebuffer)))
        started.set()
        if prebuffer is not None:
            barge_done.set()
            return False
        time.sleep(0.05)
        return False

    orch = Orchestrator(watchers=[], enable_default_watchers=False, maintenance_interval=0.05)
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


def demo():
    _test_resample_e_aec()
    _test_ring_buffer_tts()
    _test_wakeword()
    _test_barge_in_e_streaming_vad()
    _test_orchestrator_wakeword_e_barge_in()
    print("ok")


if __name__ == "__main__":
    demo()
