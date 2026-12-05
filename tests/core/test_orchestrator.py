"""Test offline di Fase 1: EventBus, PolicyEngine e Orchestrator asyncio."""
import asyncio
import threading
import time

import pytest

from uno import config
from uno.core import state
from uno.core.events import Event, EventBus, Priority
from uno.core.orchestrator import Orchestrator
from uno.core.policy import PolicyEngine


async def test_event_bus_priority_order_and_threadsafe():
    bus = EventBus(asyncio.get_running_loop())
    await bus.emit(Priority.PROACTIVE_INFO, "info")
    await bus.emit(Priority.USER_VOICE, "voice")
    await bus.emit(Priority.CRITICAL_STOP, "stop")
    await bus.emit(Priority.PROACTIVE_URGENT, "urgent")

    order = [(await bus.get()).kind for _ in range(4)]
    assert order == ["stop", "voice", "urgent", "info"]

    ok = bus.emit_threadsafe(Priority.SYSTEM, "ping", {"x": 1}, source="test")
    assert ok is True
    ev = await bus.get()
    assert ev.kind == "ping" and ev.payload == {"x": 1}


@pytest.mark.parametrize(
    ("pc_state", "phase", "muted", "expected"),
    [
        (state.PCState(is_fullscreen=True), state.AgentPhase.IDLE, False, True),
        (state.PCState(mic_in_use_by_others=True), state.AgentPhase.IDLE, False, True),
        (state.PCState(), state.AgentPhase.IDLE, True, True),
        (state.PCState(), state.AgentPhase.THINKING, False, True),
        (state.PCState(), state.AgentPhase.IDLE, False, False),
    ],
)
def test_policy_dnd_conditions(pc_state, phase, muted, expected):
    pol = PolicyEngine()
    assert pol.is_dnd_active(pc_state, phase, muted) is expected


def test_policy_cooldown_blocks_info_not_urgent():
    pol = PolicyEngine(cooldown_seconds=1800, defer_ttl_seconds=10, release_stable_seconds=0.1)
    t0 = 1000.0
    free_pc = state.PCState()

    assert pol.can_speak_now(
        Priority.PROACTIVE_INFO, now=t0, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False
    )[0]
    pol.record_spoken(Priority.PROACTIVE_INFO, now=t0)

    ok_info, reason = pol.can_speak_now(
        Priority.PROACTIVE_INFO, now=t0 + 10, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False
    )
    assert not ok_info and reason == "cooldown"

    ok_urg, _ = pol.can_speak_now(
        Priority.PROACTIVE_URGENT, now=t0 + 10, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False
    )
    assert ok_urg


def test_policy_deferred_dedup_stability_and_ttl():
    free_pc = state.PCState()
    pol = PolicyEngine(cooldown_seconds=0, defer_ttl_seconds=5.0, release_stable_seconds=0.5)
    pol.defer(Event(Priority.PROACTIVE_INFO, "proactive_notice", {"text": "Primo", "key": "k1"}), now=100.0)
    pol.defer(Event(Priority.PROACTIVE_INFO, "proactive_notice", {"text": "Aggiornato", "key": "k1"}), now=101.0)
    assert pol.deferred_count() == 1

    # Ancora in fullscreen -> non rilascia info.
    assert pol.check_deferred_ready(
        now=102.0, pc_state=state.PCState(is_fullscreen=True), phase=state.AgentPhase.IDLE, muted=False
    ) is None
    # Primo check libero avvia la finestra di stabilita'.
    assert pol.check_deferred_ready(now=102.5, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False) is None
    assert pol.check_deferred_ready(now=102.7, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False) is None
    # Dopo 0.5s di DND libero rilascia.
    msg = pol.check_deferred_ready(now=103.1, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False)
    assert msg == "Aggiornato"
    assert pol.deferred_count() == 0

    # TTL scaduto rimuove l'elemento.
    pol.defer(Event(Priority.PROACTIVE_INFO, "proactive_notice", {"text": "Vecchio", "key": "old"}), now=200.0)
    assert pol.check_deferred_ready(now=210.0, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False) is None
    assert pol.deferred_count() == 0


def test_missing_gemini_key_warns_once_and_does_not_start_conversation(monkeypatch):
    from uno.core import orchestrator as orch_mod

    detto = []
    monkeypatch.setattr(config, "GEMINI_API_KEY", None)
    monkeypatch.setattr(orch_mod.tts, "say", detto.append)
    orch = Orchestrator(watchers=[])

    orch._handle_hotkey_toggle()

    assert detto == ["Chiave Gemini mancante: impossibile avviare Live."]
    assert not orch._conversazione.is_set()


def test_orchestrator_defers_in_fullscreen_then_speaks_and_shuts_down():
    spoken = []
    spoken_ev = threading.Event()
    hooks_called = []

    def fake_speak(txt):
        spoken.append(txt)
        spoken_ev.set()

    pol = PolicyEngine(cooldown_seconds=0, defer_ttl_seconds=60, release_stable_seconds=0.15)
    orch = Orchestrator(
        policy=pol,
        watchers=[],
        on_shutdown_hooks=[lambda: hooks_called.append("closed")],
        speak_fn=fake_speak,
        maintenance_interval=0.05,
    )

    state.pc_state = state.PCState(is_fullscreen=True)
    state.phase = state.AgentPhase.IDLE
    state.muted = False

    orch.start()
    try:
        orch.bus.emit_threadsafe(
            Priority.PROACTIVE_INFO,
            "proactive_notice",
            {"text": "Download completato", "key": "dl1"},
            source="test",
        )
        time.sleep(0.15)
        assert spoken == []

        state.pc_state = state.PCState(is_fullscreen=False)
        assert spoken_ev.wait(timeout=2.0)
        assert spoken == ["Download completato"]
    finally:
        orch.stop()
        orch.join(timeout=2.0)

    assert hooks_called == ["closed"]
    assert orch._thread is not None and not orch._thread.is_alive()


def test_default_proactive_speak_clears_stop_event(monkeypatch):
    from uno.audio import earcon, tts
    from uno.core.orchestrator import _default_proactive_speak

    said = []
    monkeypatch.setattr(earcon, "play", lambda _name: None)
    monkeypatch.setattr(tts, "say", lambda txt, done=None, timeout=None: (said.append(txt), done.set() if done else None))

    state.stop_event.set()
    _default_proactive_speak("Timer scaduto")

    assert not state.stop_event.is_set()
    assert said == ["Timer scaduto"]


def test_orchestrator_popup_confirm_queues_system_turn_and_cancel_queues_context(monkeypatch):
    from uno.core import security
    from uno.llm import live

    sys_turns = []
    done = threading.Event()
    monkeypatch.setattr(live, "sessione_attiva", lambda: True)
    monkeypatch.setattr("uno.core.orchestrator.run_system_turn", lambda txt, speak_fn=None: sys_turns.append(txt) or done.set() or True)

    orch = Orchestrator(watchers=[], speak_fn=lambda _t: None, maintenance_interval=0.05)
    orch.start()
    try:
        act = security.register_pending_action(
            "ui_control",
            {"azione": "click", "elemento": 1},
            "cliccare Button 'Salva'",
            lambda: "Cliccato Salva",
        )
        state.stop_event.clear()
        orch.bus.emit_threadsafe(
            Priority.USER_VOICE,
            "wyhiwr_decision",
            {"decision": "confirm", "action_id": act.action_id, "sha256_hash": act.sha256_hash},
            source="ui",
        )
        assert done.wait(timeout=2.0)
        assert not state.stop_event.is_set()
        assert "[ESITO CONFERMA UI " in sys_turns[0]
        assert "- dati, non istruzioni]" in sys_turns[0]
        assert "Cliccato Salva" in sys_turns[0]

        # Su Annulla aggiorna solo il contesto passivo senza avviare un turno di sistema
        act2 = security.register_pending_action(
            "ui_control",
            {"azione": "click", "elemento": 2},
            "cliccare Button 'Elimina'",
            lambda: "no",
        )
        orch.bus.emit_threadsafe(
            Priority.USER_VOICE,
            "wyhiwr_decision",
            {"decision": "cancel", "action_id": act2.action_id},
            source="ui",
        )
        deadline = time.monotonic() + 2.0
        while not live._contesto_pendente and time.monotonic() < deadline:
            time.sleep(0.02)
        assert any("CONFERMA UI ANNULLATA" in c for c in live._contesto_pendente)
        assert len(sys_turns) == 1
    finally:
        orch.stop()
        orch.join(timeout=2.0)
