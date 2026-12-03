"""Configurazione e fixture globali di isolamento per la suite pytest di UNO 3.0."""
import logging
import queue

import pytest

# Disabilita il logging durante i test per non scrivere in uno/logs/*.log.
logging.disable(logging.CRITICAL)

from uno.audio import tts, vad  # noqa: E402
from uno.core import state  # noqa: E402
from uno.llm import apprendimento  # noqa: E402
from uno.tools import file_e_python as fp  # noqa: E402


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

    fp._attesa = None
    tts._sapi_latched = False
    tts._ring_buffer.clear()
    vad._barge_reset()
    vad._prebuffer.clear()
    vad._capturing.clear()

    if apprendimento._timer is not None:
        apprendimento._timer.cancel()
        apprendimento._timer = None
    apprendimento._turni.clear()


@pytest.fixture(autouse=True)
def _isolate_global_state():
    """Salva e ripristina lo stato globale di uno.core.state e i buffer di modulo."""
    saved = {
        "pc_state": state.pc_state,
        "phase": state.phase,
        "muted": state.muted,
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
