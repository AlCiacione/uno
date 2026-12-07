"""Test offline per uno.daemon.context_watcher."""
import types

from uno.core import state
from uno.daemon import context_watcher as cw
from uno.daemon.context_watcher import ContextWatcher, snapshot_pc_state


def test_check_anomalies_ram_and_disk_require_sustained_60s(monkeypatch):
    watcher = ContextWatcher(bus=None)

    # Simula disco quasi pieno (2 GB liberi).
    monkeypatch.setattr(cw.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=2 * 1024**3))
    high_pc = state.PCState(ram_pct=95.0)

    # t=100: avvia il timer per entrambi -> nessun alert.
    assert watcher._check_anomalies(high_pc, now=100.0) == []
    # t=150: < 60s -> ancora nessun alert.
    assert watcher._check_anomalies(high_pc, now=150.0) == []
    # t=160: >= 60s -> entrambi gli alert una volta sola.
    alerts = watcher._check_anomalies(high_pc, now=160.0)
    assert [k for k, _ in alerts] == ["sys_ram_high", "sys_disk_low"]
    # t=200: gia' segnalati -> nessun duplicato.
    assert watcher._check_anomalies(high_pc, now=200.0) == []

    # Rientro nei limiti -> reset degli stati; nuovo picco richiede altri 60s.
    monkeypatch.setattr(cw.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=50 * 1024**3))
    assert watcher._check_anomalies(state.PCState(ram_pct=40.0), now=210.0) == []
    assert watcher._check_anomalies(high_pc, now=220.0) == []
    assert [k for k, _ in watcher._check_anomalies(high_pc, now=280.0)] == ["sys_ram_high"]


def test_snapshot_pc_state_assembles_fields(monkeypatch):
    monkeypatch.setattr(cw, "_finestra_attiva", lambda: (0, "", "", False))
    monkeypatch.setattr(cw.psutil, "virtual_memory", lambda: types.SimpleNamespace(percent=48.5))
    monkeypatch.setattr(cw, "_is_mic_in_use_by_others", lambda: True)

    snap = snapshot_pc_state()
    assert snap.is_fullscreen is False
    assert snap.ram_pct == 48.5
    assert snap.mic_in_use_by_others is True
    assert snap.updated_at > 0
