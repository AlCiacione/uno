"""Self-check offline di Fase 1: EventBus, PolicyEngine, Privacy Watcher,
Whitelist notifiche, Gatekeeper NO_OP e Orchestrator asyncio.

`uv run python -m uno.core.test_orchestrator` dalla root del progetto.
"""
import asyncio
import inspect
import logging
import os
import tempfile
import time
from unittest import mock

os.environ.setdefault("GROQ_API_KEY", "test-offline")
logging.disable(logging.CRITICAL)

from uno import config, server
from uno.core import state
from uno.core.events import Event, EventBus, Priority
from uno.core.orchestrator import Orchestrator
from uno.core.policy import PolicyEngine, build_pc_snapshot
from uno.daemon.context_watcher import sanitize_window_title
from uno.daemon.notifications import is_app_whitelisted


def _test_event_bus():
    async def run():
        bus = EventBus(asyncio.get_running_loop())
        await bus.emit(Priority.PROACTIVE_INFO, "info")
        await bus.emit(Priority.USER_VOICE, "voice")
        await bus.emit(Priority.CRITICAL_STOP, "stop")
        await bus.emit(Priority.PROACTIVE_URGENT, "urgent")

        order = [(await bus.get()).kind for _ in range(4)]
        assert order == ["stop", "voice", "urgent", "info"], order

        ok = bus.emit_threadsafe(Priority.SYSTEM, "ping", {"x": 1}, source="test")
        assert ok is True
        ev = await bus.get()
        assert ev.kind == "ping" and ev.payload == {"x": 1}

    asyncio.run(run())


def _test_policy_dnd_cooldown_deferred():
    pol = PolicyEngine(cooldown_seconds=1800, defer_ttl_seconds=10, release_stable_seconds=0.1)

    # DND attivo su fullscreen, mic altrui, muted, fase != IDLE.
    assert pol.is_dnd_active(state.PCState(is_fullscreen=True), state.AgentPhase.IDLE, False)
    assert pol.is_dnd_active(state.PCState(mic_in_use_by_others=True), state.AgentPhase.IDLE, False)
    assert pol.is_dnd_active(state.PCState(), state.AgentPhase.IDLE, True)
    assert pol.is_dnd_active(state.PCState(), state.AgentPhase.THINKING, False)
    assert not pol.is_dnd_active(state.PCState(), state.AgentPhase.IDLE, False)

    # Cooldown blocca PROACTIVE_INFO ma NON PROACTIVE_URGENT.
    t0 = 1000.0
    free_pc = state.PCState()
    assert pol.can_speak_now(Priority.PROACTIVE_INFO, now=t0, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False)[0]
    pol.record_spoken(Priority.PROACTIVE_INFO, now=t0)
    ok_info, reason = pol.can_speak_now(Priority.PROACTIVE_INFO, now=t0 + 10, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False)
    assert not ok_info and reason == "cooldown"
    ok_urg, _ = pol.can_speak_now(Priority.PROACTIVE_URGENT, now=t0 + 10, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False)
    assert ok_urg

    # Coda differita: dedup per key, TTL, rilascio solo dopo release_stable_seconds.
    pol2 = PolicyEngine(cooldown_seconds=0, defer_ttl_seconds=5.0, release_stable_seconds=0.5)
    pol2.defer(Event(Priority.PROACTIVE_URGENT, "proactive_notice", {"text": "Primo", "key": "k1"}), now=100.0)
    pol2.defer(Event(Priority.PROACTIVE_URGENT, "proactive_notice", {"text": "Aggiornato", "key": "k1"}), now=101.0)
    assert pol2.deferred_count() == 1

    # Ancora in fullscreen -> non rilascia.
    assert pol2.check_deferred_ready(now=102.0, pc_state=state.PCState(is_fullscreen=True), phase=state.AgentPhase.IDLE, muted=False) is None
    # Primo check libero avvia la finestra di stabilita'.
    assert pol2.check_deferred_ready(now=102.5, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False) is None
    assert pol2.check_deferred_ready(now=102.7, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False) is None
    # Dopo 0.5s di DND libero rilascia.
    msg = pol2.check_deferred_ready(now=103.1, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False)
    assert msg == "Aggiornato", msg
    assert pol2.deferred_count() == 0

    # TTL scaduto rimuove l'elemento.
    pol2.defer(Event(Priority.PROACTIVE_INFO, "proactive_notice", {"text": "Vecchio", "key": "old"}), now=200.0)
    assert pol2.check_deferred_ready(now=210.0, pc_state=free_pc, phase=state.AgentPhase.IDLE, muted=False) is None
    assert pol2.deferred_count() == 0


def _test_privacy_e_whitelist():
    assert sanitize_window_title("Banca Intesa - Password", "KeePassXC.exe") == "[privato]"
    assert sanitize_window_title("Vault", "Bitwarden.exe") == "[privato]"
    assert sanitize_window_title("Login", "1Password.exe") == "[privato]"
    assert sanitize_window_title("Ricerca - InPrivate - Microsoft Edge", "msedge.exe") == "[privato]"
    assert sanitize_window_title("Navigazione in incognito - Chrome", "chrome.exe") == "[privato]"
    assert sanitize_window_title("main.py - uno - VS Code", "Code.exe") == "main.py - uno - VS Code"

    assert is_app_whitelisted("WhatsApp", []) is False
    assert is_app_whitelisted("WhatsApp.Desktop", ["WhatsApp", "Telegram"]) is True
    assert is_app_whitelisted("Telegram", ["WhatsApp", "Telegram"]) is True
    assert is_app_whitelisted("Spotify", ["WhatsApp", "Telegram"]) is False


def _test_gatekeeper():
    assert config.GATEKEEPER_ENABLED is False
    tmp_dir = tempfile.mkdtemp()
    gk_file = os.path.join(tmp_dir, "gatekeeper.json")
    pol = PolicyEngine(gatekeeper_file=gk_file)

    assert pol.gatekeeper_can_run(now=100.0) is False
    assert pol.evaluate_gatekeeper(state.PCState(), call_llm=lambda s: "Ciao", now=100.0) is None

    with mock.patch.object(config, "GATEKEEPER_ENABLED", True), \
         mock.patch.object(config, "GATEKEEPER_MAX_PER_DAY", 2), \
         mock.patch.object(config, "GATEKEEPER_MIN_INTERVAL_SECONDS", 10):
        assert "fullscreen=" in build_pc_snapshot(state.PCState(active_process="Code.exe"))
        assert pol.evaluate_gatekeeper(state.PCState(), call_llm=lambda s: "NO_OP", now=100.0) is None
        # Rate-limit attivo prima di 10s.
        assert pol.gatekeeper_can_run(now=105.0) is False
        # Dopo 10s puo' girare (2a chiamata del giorno).
        res = pol.evaluate_gatekeeper(state.PCState(), call_llm=lambda s: "Avviso breve.", now=115.0)
        assert res == "Avviso breve."
        # Cap giornaliero (2) raggiunto -> bloccato anche oltre rate-limit.
        assert pol.gatekeeper_can_run(now=200.0) is False


def _test_orchestrator_e2e():
    spoken = []
    hooks_called = []

    pol = PolicyEngine(cooldown_seconds=0, defer_ttl_seconds=60, release_stable_seconds=0.15)
    orch = Orchestrator(
        policy=pol,
        watchers=[],
        on_shutdown_hooks=[lambda: hooks_called.append("closed")],
        speak_fn=lambda txt: spoken.append(txt),
        maintenance_interval=0.05,
        enable_default_watchers=False,
    )

    old_pc, old_phase, old_muted = state.pc_state, state.phase, state.muted
    try:
        state.pc_state = state.PCState(is_fullscreen=True)
        state.phase = state.AgentPhase.IDLE
        state.muted = False

        orch.start()
        # Evento proattivo mentre si e' in fullscreen -> differito, non pronunciato subito.
        orch.bus.emit_threadsafe(
            Priority.PROACTIVE_URGENT,
            "proactive_notice",
            {"text": "Timer scaduto", "key": "timer1"},
            source="test",
        )
        time.sleep(0.15)
        assert spoken == [], spoken

        # Esci dal fullscreen -> dopo 0.15s di DND libero viene pronunciato.
        state.pc_state = state.PCState(is_fullscreen=False)
        deadline = time.monotonic() + 2.0
        while not spoken and time.monotonic() < deadline:
            time.sleep(0.05)
        assert spoken == ["Timer scaduto"], spoken

        # Shutdown pulito invoca hook e termina il thread uno-core.
        orch.stop()
        orch.join(timeout=2.0)
        assert hooks_called == ["closed"], hooks_called
        assert orch._thread is not None and not orch._thread.is_alive()
    finally:
        state.pc_state, state.phase, state.muted = old_pc, old_phase, old_muted


def _test_server_bypass_dnd():
    # server.do_POST (/chiedi) non consulta mai PolicyEngine/is_dnd_active:
    # le richieste esplicite Android bypassano il DND locale.
    src = inspect.getsource(server._Handler.do_POST)
    assert "is_dnd_active" not in src


def demo():
    _test_event_bus()
    _test_policy_dnd_cooldown_deferred()
    _test_privacy_e_whitelist()
    _test_gatekeeper()
    _test_orchestrator_e2e()
    _test_server_bypass_dnd()
    print("ok")


if __name__ == "__main__":
    demo()
