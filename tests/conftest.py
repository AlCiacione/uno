"""Configurazione e fixture globali di isolamento per la suite pytest di UNO 3.0."""
import logging
import queue

import pytest

# Disabilita il logging durante i test per non scrivere in uno/logs/*.log.
logging.disable(logging.CRITICAL)

from uno import config, costi, providers  # noqa: E402
from uno.agent.worker import worker  # noqa: E402
from uno.audio import tts, vad  # noqa: E402
from uno.core import security, state  # noqa: E402
from uno.llm import apprendimento, live  # noqa: E402
from uno.tools import browser_cdp, tools, ui_control  # noqa: E402


def _drain_queue(q: queue.Queue) -> None:
    while True:
        try:
            q.get_nowait()
        except queue.Empty:
            break


def _reset_module_states() -> None:
    state.stop_event.clear()
    state.timing.clear()
    _drain_queue(state.audio_queue)
    _drain_queue(state.tts_queue)
    _drain_queue(state._ui_status_queue)
    _drain_queue(state._ui_wyhiwr_queue)

    security.clear_pending_actions()
    state.reset_taint()
    worker.reset_for_tests()
    tools.reset_promemoria_for_tests()
    ui_control.reset_for_tests()
    browser_cdp.reset_for_tests()
    with live._contesto_lock:
        live._contesto_pendente.clear()
    live.history.clear()
    live._quota_fino_a = 0.0
    live._sessione_aperta_a = 0.0
    live._sessione_token = 0
    live._ultimo_contesto_inviato = None
    state.pc_state = state.PCState()
    costi.reset_for_tests()
    tts._sapi_latched = False
    tts._last_out_cb_ts = 0.0
    tts._ring_buffer.clear()
    tts._earcon_buffer.clear()
    vad._barge_reset()
    vad._prebuffer.clear()
    vad._capturing.clear()
    vad._proc_stop.clear()
    vad._last_phase = state.AgentPhase.IDLE
    vad._speaking_started_at = 0.0
    vad._speaking_ended_at = 0.0
    vad._last_cb_ts = 0.0
    vad._reopen_backoff_until = 0.0
    vad._reopen_failures = 0
    _drain_queue(vad._raw_audio_queue)

    if apprendimento._timer is not None:
        apprendimento._timer.cancel()
        apprendimento._timer = None
    apprendimento._turni.clear()


@pytest.fixture(autouse=True)
def _isolate_global_state(request, tmp_path, monkeypatch):
    """Salva e ripristina lo stato globale di uno.core.state e i buffer di modulo."""
    monkeypatch.setattr(config, "SHELL_ALLOW_FILE", str(tmp_path / "shell_allow.json"))
    monkeypatch.setattr(config, "PROMEMORIA_FILE", str(tmp_path / "promemoria.json"))
    monkeypatch.setattr(config, "CONSUMI_FILE", str(tmp_path / "consumi.json"))
    monkeypatch.setattr(config, "LOG_FILE_METRICHE", str(tmp_path / "metriche.jsonl"))
    monkeypatch.setattr(config, "PREFERENZE_FILE", str(tmp_path / "preferenze.json"))
    if "network" not in request.keywords:
        monkeypatch.setattr(providers, "deepseek", None)
    saved = {
        "pc_state": state.pc_state,
        "phase": state.phase,
        "muted": state.muted,
        "mic_off": state.mic_off,
        "mic_assente": state.mic_assente,
        "mic_level": state.mic_level,
        "tts_level": state.tts_level,
        "turno_utente": state.turno_utente,
        "testo_utente": state.testo_utente,
        "turno_tainted": state.turno_tainted,
        "ui_app": state.ui_app,
        "event_bus": state.event_bus,
    }
    _reset_module_states()
    try:
        yield
    finally:
        _reset_module_states()
        for attr, val in saved.items():
            setattr(state, attr, val)
