"""Test offline di Fase 1: EventBus, PolicyEngine, Gatekeeper NO_OP e Orchestrator asyncio."""
import asyncio
import threading
import time

import pytest

from uno import config
from uno.core import state
from uno.core.events import Event, EventBus, Priority
from uno.core.orchestrator import Orchestrator
from uno.core.policy import PolicyEngine, build_pc_snapshot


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
    pol.defer(Event(Priority.PROACTIVE_URGENT, "proactive_notice", {"text": "Primo", "key": "k1"}), now=100.0)
    pol.defer(Event(Priority.PROACTIVE_URGENT, "proactive_notice", {"text": "Aggiornato", "key": "k1"}), now=101.0)
    assert pol.deferred_count() == 1

    # Ancora in fullscreen -> non rilascia.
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


def test_gatekeeper_disabled_by_default_and_rate_limits(tmp_path, monkeypatch):
    assert config.GATEKEEPER_ENABLED is False
    gk_file = str(tmp_path / "gatekeeper.json")
    pol = PolicyEngine(gatekeeper_file=gk_file)

    assert pol.gatekeeper_can_run(now=100.0) is False
    assert pol.evaluate_gatekeeper(state.PCState(), call_llm=lambda s: "Ciao", now=100.0) is None

    monkeypatch.setattr(config, "GATEKEEPER_ENABLED", True)
    monkeypatch.setattr(config, "GATEKEEPER_MAX_PER_DAY", 2)
    monkeypatch.setattr(config, "GATEKEEPER_MIN_INTERVAL_SECONDS", 10)

    assert "fullscreen=" in build_pc_snapshot(state.PCState(active_process="Code.exe"))
    assert pol.evaluate_gatekeeper(state.PCState(), call_llm=lambda s: "NO_OP", now=100.0) is None
    assert pol.gatekeeper_can_run(now=105.0) is False

    res = pol.evaluate_gatekeeper(state.PCState(), call_llm=lambda s: "Avviso breve.", now=115.0)
    assert res == "Avviso breve."
    assert pol.gatekeeper_can_run(now=200.0) is False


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
        enable_default_watchers=False,
    )

    state.pc_state = state.PCState(is_fullscreen=True)
    state.phase = state.AgentPhase.IDLE
    state.muted = False

    orch.start()
    try:
        orch.bus.emit_threadsafe(
            Priority.PROACTIVE_URGENT,
            "proactive_notice",
            {"text": "Timer scaduto", "key": "timer1"},
            source="test",
        )
        time.sleep(0.15)
        assert spoken == []

        state.pc_state = state.PCState(is_fullscreen=False)
        assert spoken_ev.wait(timeout=2.0)
        assert spoken == ["Timer scaduto"]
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
    monkeypatch.setattr(tts, "say", lambda txt: said.append(txt))

    state.stop_event.set()
    _default_proactive_speak("Timer scaduto")

    assert not state.stop_event.is_set()
    assert said == ["Timer scaduto"]
