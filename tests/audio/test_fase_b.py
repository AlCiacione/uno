"""Test di regressione Fase B (B3 hotplug/recovery, B4 mic_off, B5 wakeword, B6 conversazione)."""
import asyncio
import threading
import time
from unittest.mock import MagicMock

import numpy as np
import pytest

from uno import config
from uno.audio import tts, vad
from uno.audio.wakeword import WakeWordDetector
from uno.core import state
from uno.core.events import EventBus
from uno.core.orchestrator import Orchestrator, _e_frase_chiusura, run_interaction_cycle
from uno.tools import tools


# --- B3: Hotplug audio, microfono assente, preferenze, stall recovery -----

def test_start_audio_stream_mic_assente_non_crasha_e_non_lascia_thread(monkeypatch):
    def _boom(**_kw):
        raise OSError("Nessun microfono collegato")

    monkeypatch.setattr(vad.sd, "InputStream", _boom)
    assert vad.start_audio_stream() is False
    assert state.mic_assente is True
    assert vad._input_stream is None
    assert vad._proc_thread is None or not vad._proc_thread.is_alive()


def test_f8_su_mic_assente_avvisa_e_non_avvia_conversazione(monkeypatch):
    said = []
    monkeypatch.setattr(tts, "say", lambda txt, **_kw: said.append(txt))
    state.mic_assente = True
    orch = Orchestrator(bus=EventBus())
    started = []
    monkeypatch.setattr(orch, "_start_conversa", lambda **_kw: started.append(True))

    orch._handle_hotkey_toggle()

    assert not started
    assert said == ["Non trovo il microfono."]


def test_tts_worker_non_blocca_su_output_stalled(monkeypatch):
    fake_stream = MagicMock(active=True)
    monkeypatch.setattr(tts, "_output_stream", fake_stream)
    monkeypatch.setattr(tts, "_last_out_cb_ts", time.monotonic() - 10.0)
    assert tts.output_stalled(timeout_s=2.0) is True

    # Riempiamo il ring buffer cosi' write() ritorna 0 senza OutputStream vivo.
    tts._ring_buffer.write(np.ones(tts._ring_buffer._cap, dtype=np.int16))
    done = threading.Event()
    tts._worker_stop.clear()
    monkeypatch.setattr(tts, "_blocchi", lambda _t, _f: [np.ones(480, dtype=np.int16)])
    t = threading.Thread(target=tts._worker, daemon=True)
    t.start()
    try:
        state.tts_queue.put(("ciao", None, done))
        assert done.wait(timeout=1.5), "Il worker TTS deve sbloccarsi quando OutputStream e' fermo"
    finally:
        tts._worker_stop.set()
        t.join(timeout=1.5)
        tts._ring_buffer.clear()


def test_stop_worker_fa_join_del_thread(monkeypatch):
    fake_stream = MagicMock(active=True)
    monkeypatch.setattr(tts.sd, "OutputStream", lambda **_kw: fake_stream)
    assert tts.start_worker() is True
    worker_thread = tts._worker_thread
    assert worker_thread is not None and worker_thread.is_alive()

    tts.stop_worker()

    assert tts._worker_thread is None
    assert not worker_thread.is_alive()
    fake_stream.stop.assert_called_once()
    fake_stream.close.assert_called_once()


def test_riapri_audio_coordinato_rinfresca_portaudio_e_riapre_stream(monkeypatch):
    calls = []
    monkeypatch.setattr(vad, "stop_audio_stream", lambda: calls.append("stop_in"))
    monkeypatch.setattr(tts, "stop_worker", lambda: calls.append("stop_out"))
    monkeypatch.setattr(vad.sd, "_terminate", lambda: calls.append("term"), raising=False)
    monkeypatch.setattr(vad.sd, "_initialize", lambda: calls.append("init"), raising=False)
    monkeypatch.setattr(vad, "start_audio_stream", lambda device=None: calls.append(("start_in", device)) or True)
    monkeypatch.setattr(tts, "start_worker", lambda device=None: calls.append(("start_out", device)) or True)

    ok_in, ok_out = vad.riapri_audio_coordinato(input_device="USB Mic", output_device="Cuffie")

    assert (ok_in, ok_out) == (True, True)
    assert calls[:4] == ["stop_in", "stop_out", "term", "init"]
    assert ("start_in", "USB Mic") in calls
    assert ("start_out", "Cuffie") in calls


def test_preferenze_trova_dispositivo_e_aec_offset(monkeypatch):
    devices = [
        {"index": 0, "name": "Altoparlanti PC", "max_input_channels": 0, "max_output_channels": 2},
        {"index": 3, "name": "Microfono USB Fifine", "max_input_channels": 1, "max_output_channels": 0},
    ]
    monkeypatch.setattr(
        tts.sd,
        "query_devices",
        lambda idx=None: devices if idx is None else next(d for d in devices if d["index"] == idx),
    )
    assert tts.trova_dispositivo("fifine", ingresso=True) == 3
    assert tts.trova_dispositivo("altoparlanti", ingresso=False) == 0
    assert tts.trova_dispositivo("inesistente", ingresso=True) is None

    vad.salva_preferenze({
        "input_device": "Fifine",
        "aec_offsets": {"Microfono USB Fifine": 45},
    })
    assert vad.carica_preferenze()["input_device"] == "Fifine"

    fake_in = MagicMock(active=True, device=3)
    captured = {}

    def _make_in(**kw):
        captured.update(kw)
        return fake_in

    monkeypatch.setattr(vad.sd, "InputStream", _make_in)
    monkeypatch.setattr(config, "AEC_DELAY_OFFSET_MS", 0)
    assert vad.start_audio_stream() is True
    assert captured["device"] == 3
    assert config.AEC_DELAY_OFFSET_MS == 45
    vad.stop_audio_stream()


# --- B4: microfono_off & mic_off ------------------------------------------

def test_mic_off_azzera_livello_e_blocca_coda(monkeypatch):
    state.mic_off = True
    state.mic_level = 0.42
    state.phase = state.AgentPhase.IDLE
    vad._capturing.set()
    det = MagicMock(available=True)
    monkeypatch.setattr(vad, "get_wakeword_detector", lambda: det)
    try:
        out = vad.process_input_frame(np.full(160, 4000, dtype=np.int16))
        assert state.mic_level == 0.0
        assert np.all(out == 0)
        assert state.audio_queue.empty()
        det.detect.assert_not_called()
    finally:
        vad._capturing.clear()


def test_stream_utterance_esce_subito_su_mic_off(monkeypatch):
    monkeypatch.setattr(vad, "_vad_score", lambda _c: 0.95)

    def _feed_and_toggle_off():
        time.sleep(0.03)
        state.audio_queue.put(np.full(512, 0.2, dtype=np.float32))
        time.sleep(0.03)
        state.mic_off = True

    threading.Thread(target=_feed_and_toggle_off, daemon=True).start()
    t0 = time.monotonic()
    chunks = []
    res = vad.stream_utterance_with_vad(on_chunk=chunks.append, max_wait_seconds=10.0)
    elapsed = time.monotonic() - t0

    assert res is True
    assert elapsed < 0.35


def test_tool_pc_microfono_off_e_hotkey_toggle():
    assert tools.pc("microfono_off") == "Microfono spento."
    assert state.mic_off is True

    orch = Orchestrator(bus=EventBus())
    orch._conversazione.set()
    orch._handle_mic_toggle()
    assert state.mic_off is False

    orch._conversazione.set()
    orch._handle_mic_toggle()
    assert state.mic_off is True
    assert not orch._conversazione.is_set()


# --- B5: WakeWordDetector score / reset / threshold_override / cooldown ---

def test_wakeword_score_reset_e_threshold_override():
    from collections import deque

    det = WakeWordDetector.__new__(WakeWordDetector)
    det.available = True
    det.threshold = 0.80
    det.cooldown_seconds = 2.0
    det._err_logged = False
    det._last_trigger = 0.0
    det._audio_buf = np.zeros(0, dtype=np.int16)
    det._mel_buf = deque([np.zeros(32, dtype=np.float32)] * 76, maxlen=76)
    det._emb_buf = deque([np.zeros(96, dtype=np.float32)] * 16, maxlen=16)
    det._mel_in = "x"
    det._emb_in = "x"
    det._ww_in = "x"
    det._mel_sess = MagicMock()
    det._emb_sess = MagicMock()
    det._ww_sess = MagicMock()
    det._mel_sess.run.return_value = [np.zeros((1, 1, 5, 32), dtype=np.float32)]
    det._emb_sess.run.return_value = [np.zeros((1, 1, 96), dtype=np.float32)]
    det._ww_sess.run.side_effect = [
        [np.array([[0.65]], dtype=np.float32)],
        [np.array([[0.65]], dtype=np.float32)],
        [np.array([[0.85]], dtype=np.float32)],
    ]

    blk = np.zeros(1280, dtype=np.int16)
    assert det._score_block_80ms(blk) == pytest.approx(0.65)
    assert det.detect(blk, threshold_override=0.60) is True
    assert det._last_trigger > 0.0
    det.reset()
    assert det._last_trigger == 0.0
    assert len(det._mel_buf) == 0 and len(det._emb_buf) == 0
    # Ripopoliamo i buffer per il terzo blocco dopo il reset
    det._mel_buf.extend([np.zeros(32, dtype=np.float32)] * 76)
    det._emb_buf.extend([np.zeros(96, dtype=np.float32)] * 16)
    assert det.detect(blk) is True


def test_process_input_frame_reset_su_idle_e_post_speak_boost(monkeypatch):
    det = MagicMock(available=True)
    det.threshold = 0.80
    det.detect.return_value = False
    monkeypatch.setattr(vad, "get_wakeword_detector", lambda: det)
    monkeypatch.setattr(vad.aec, "process_capture_16k", lambda f, **_kw: f)

    state.phase = state.AgentPhase.SPEAKING
    vad.process_input_frame(np.zeros(160, dtype=np.int16))
    state.phase = state.AgentPhase.IDLE
    vad.process_input_frame(np.zeros(160, dtype=np.int16))

    det.reset.assert_called_once()
    assert det.detect.call_args.kwargs["threshold_override"] == pytest.approx(0.95)


# --- B6: Chiusura vocale, warmup, hangover, post-barge silence ------------

@pytest.mark.parametrize(
    ("frase", "atteso"),
    [
        ("Basta così!", True),
        ("  Chiudi. ", True),
        ("A dopo?", True),
        ("ok grazie basta", True),
        ("basta così per oggi magari domani", False),
        ("apri chrome", False),
    ],
)
def test_frase_chiusura_match_esatto(frase, atteso):
    assert _e_frase_chiusura(frase) is atteso


async def test_barge_in_warmup_e_hangover(monkeypatch):
    monkeypatch.setattr(vad.aec, "process_capture_16k", lambda f, **_kw: f)
    monkeypatch.setattr(vad, "_barge_vad_score", lambda _b: 0.9)
    monkeypatch.setattr(config, "BARGE_IN_WARMUP_SECONDS", 1.0)
    monkeypatch.setattr(config, "BARGE_IN_MIN_FRAMES", 4)
    monkeypatch.setattr(config, "BARGE_IN_MIN_RMS", 0.0)
    bus = EventBus(asyncio.get_running_loop())
    state.event_bus = bus
    state.phase = state.AgentPhase.SPEAKING

    # Nei primi ms (durante warmup=1.0s) NON deve scattare barge-in.
    for _ in range(16):
        vad.process_input_frame(np.full(160, 3000, dtype=np.int16))
    await asyncio.sleep(0)
    assert bus.qsize() == 0

    # Simuliamo warmup scaduto + 1 dip singolo con hangover=1.
    vad._speaking_started_at = time.monotonic() - 2.0
    monkeypatch.setattr(config, "BARGE_IN_HANGOVER_DIPS", 1)
    scores = iter([0.9, 0.9, 0.1, 0.9, 0.9])
    monkeypatch.setattr(vad, "_barge_vad_score", lambda _b: next(scores, 0.9))
    for _ in range(16):
        vad.process_input_frame(np.full(160, 3000, dtype=np.int16))
    ev = await asyncio.wait_for(bus.get(), timeout=1.0)
    assert ev.kind == "barge_in"


def test_post_barge_in_usa_silence_duration_08(monkeypatch):
    seen = {}

    def _fake_stream(**kw):
        seen.update(kw)
        return False

    def _fake_avvia_stream(_q):
        state.stop_event.set()
        return iter([])

    monkeypatch.setattr(vad, "stream_utterance_with_vad", _fake_stream)
    monkeypatch.setattr("uno.core.orchestrator.live.prepara", lambda: None)
    monkeypatch.setattr("uno.core.orchestrator.live.avvia_stream", _fake_avvia_stream)
    monkeypatch.setattr("uno.core.orchestrator.live.solo_audio", lambda ev: ev)

    run_interaction_cycle(bip=False, prebuffer=np.zeros(160, dtype=np.int16))

    assert seen["silence_duration"] == pytest.approx(config.POST_BARGE_IN_SILENCE_DURATION)


def test_live_server_timeout_non_resetta_conversazione(monkeypatch):
    from uno.llm import live

    monkeypatch.setattr("uno.core.orchestrator.tts.say", lambda _txt, **_kw: None)
    monkeypatch.setattr("uno.core.orchestrator.tts.wait_idle", lambda timeout=0.5: True)
    monkeypatch.setattr("uno.core.orchestrator.tts.drain_pending", lambda: None)
    monkeypatch.setattr("uno.core.orchestrator.earcon.play", lambda _n: None)
    monkeypatch.setattr("uno.core.orchestrator.live.prepara", lambda: None)
    monkeypatch.setattr("uno.core.orchestrator.vad.stream_utterance_with_vad", lambda **_kw: True)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(
        state.tts_queue,
        "put",
        lambda item, **_kw: item[2].set() if item[2] is not None else None,
    )

    def _raise_server(_cq):
        err = live.LiveGiu("Live non risponde")
        err.tipo = "server"
        raise err

    monkeypatch.setattr("uno.core.orchestrator.live.avvia_stream", _raise_server)

    assert run_interaction_cycle(bip=False) is False
    assert "live_server" in [c[0] for c in state.condizioni_attive()]
