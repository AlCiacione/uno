"""Configurazione e fixture globali di isolamento per la suite pytest di UNO 3.0."""
import logging
import queue
import sys
import threading

import pytest

# Disabilita il logging durante i test per non scrivere in uno/logs/*.log.
logging.disable(logging.CRITICAL)

from uno import config, logging_setup, providers  # noqa: E402
from uno.agent.worker import worker  # noqa: E402
from uno.audio import tts, vad  # noqa: E402
from uno.core import security, state  # noqa: E402
from uno.llm import apprendimento, live  # noqa: E402
from uno.tools import browser_cdp, tools, ui_control  # noqa: E402


# Stacca e chiude i FileHandler di produzione: anche con caplog.at_level() i test
# non devono mai scrivere un solo byte in uno/logs/*.log (T8).
for _lname in ("uno.full", "uno.conversazioni", "uno.tools", "uno.metriche"):
    _lg = logging.getLogger(_lname)
    for _h in list(_lg.handlers):
        if isinstance(_h, logging.FileHandler):
            _lg.removeHandler(_h)
            try:
                _h.close()
            except Exception:
                pass
    if not _lg.handlers:
        _lg.addHandler(logging.NullHandler())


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
    _drain_queue(state._ui_wyhiwr_queue)
    state.pulisci_condizioni()
    state.sottotitolo = ""
    state.sottotitolo_ts = 0.0
    state.tool_in_corso = False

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
    state.dnd_fino_a = None
    state.rete_ok = True
    state.policy_ref = None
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
    monkeypatch.setattr(config, "DND_ORARI", [])
    monkeypatch.setattr(config, "PROACTIVE_REPLY_WINDOW_SECONDS", 0.0)
    monkeypatch.setattr(config, "WATCHED_DIRS", [])
    monkeypatch.setattr(config, "NOTIFICATIONS_WHITELIST", [])
    orig_sys_hook = sys.excepthook
    orig_thr_hook = threading.excepthook
    if "network" not in request.keywords:
        from uno.daemon import context_watcher as cw
        monkeypatch.setattr(providers, "deepseek", None)
        monkeypatch.setattr(cw, "_probe_rete", lambda: True)
    saved = {
        "pc_state": state.pc_state,
        "dnd_fino_a": state.dnd_fino_a,
        "rete_ok": state.rete_ok,
        "policy_ref": state.policy_ref,
        "phase": state.phase,
        "muted": state.muted,
        "mic_off": state.mic_off,
        "mic_assente": state.mic_assente,
        "mic_level": state.mic_level,
        "tts_level": state.tts_level,
        "turno_utente": state.turno_utente,
        "testo_utente": state.testo_utente,
        "sottotitolo": state.sottotitolo,
        "sottotitolo_ts": state.sottotitolo_ts,
        "tool_in_corso": state.tool_in_corso,
        "turno_tainted": state.turno_tainted,
        "ui_app": state.ui_app,
        "event_bus": state.event_bus,
    }
    _reset_module_states()
    try:
        yield
    finally:
        sys.excepthook = orig_sys_hook
        threading.excepthook = orig_thr_hook
        _reset_module_states()
        for attr, val in saved.items():
            setattr(state, attr, val)


# --- Sessione Gemini Live finta, condivisa dai test di live._turno ----------
def _live_msg(calls=None, usage_metadata=None, **sc):
    """Messaggio del server Live: tool call (calls) oppure server_content (sc sovrascrive i default)."""
    from types import SimpleNamespace

    campi = dict(input_transcription=None, output_transcription=None, model_turn=None,
                 turn_complete=False, interaction_status=None)
    return SimpleNamespace(
        tool_call=SimpleNamespace(function_calls=calls) if calls else None,
        tool_call_cancellation=None,
        session_resumption_update=None,
        go_away=None,
        usage_metadata=usage_metadata,
        server_content=None if calls else SimpleNamespace(**{**campi, **sc}),
    )


class _FakeLiveSession:
    """Registra cio' che UNO invia alla sessione; ogni test definisce il suo receive()."""

    def __init__(self):
        import asyncio

        self.inviati = []          # (turns, turn_complete) di send_client_content
        self.risposte = []         # blocchi di FunctionResponse
        self.audio = []            # byte audio di send_realtime_input
        self.risposto = asyncio.Event()
        self.iniziato = False      # per copioni che non si ripetono (come un socket)

    async def send_client_content(self, turns=None, turn_complete=True, **_):
        self.inviati.append((turns, turn_complete))

    async def send_tool_response(self, function_responses):
        self.risposte.append(function_responses)
        self.risposto.set()

    async def send_realtime_input(self, audio=None, **_):
        if audio is not None:
            self.audio.append(audio.data)


@pytest.fixture
def live_msg():
    return _live_msg


@pytest.fixture
def FakeLiveSession():  # noqa: N802 - e' una classe da estendere nei test
    return _FakeLiveSession


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Sandbox dei tool file/python in tmp_path (cartella gia' creata)."""
    import os

    from uno.tools import file_e_python as fp

    cartella = tmp_path / "sandbox"
    cartella.mkdir()
    monkeypatch.setattr(fp, "SANDBOX", os.path.realpath(cartella))
    return cartella
