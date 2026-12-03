"""Test offline per uno.daemon.context_watcher."""
import types

import pytest

from uno.core import state
from uno.daemon import context_watcher as cw
from uno.daemon.context_watcher import ContextWatcher, sanitize_window_title, snapshot_pc_state


@pytest.mark.parametrize(
    ("title", "process_name", "expected"),
    [
        ("Banca Intesa - Password", "KeePassXC.exe", "[privato]"),
        ("Vault", "Bitwarden.exe", "[privato]"),
        ("Login", "1Password.exe", "[privato]"),
        ("Ricerca - InPrivate - Microsoft Edge", "msedge.exe", "[privato]"),
        ("Navigazione in incognito - Chrome", "chrome.exe", "[privato]"),
        ("main.py - uno - VS Code", "Code.exe", "main.py - uno - VS Code"),
        ("a" * 200, "Code.exe", "a" * 120),
    ],
)
def test_sanitize_window_title(title, process_name, expected):
    assert sanitize_window_title(title, process_name) == expected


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
    monkeypatch.setattr(cw, "_get_foreground_info", lambda: ("Code.exe", "uno - VS Code", False))
    monkeypatch.setattr(cw.psutil, "virtual_memory", lambda: types.SimpleNamespace(percent=48.5))
    monkeypatch.setattr(cw.psutil, "cpu_percent", lambda interval=None: 12.0)
    monkeypatch.setattr(cw, "_get_idle_seconds", lambda: 7.5)
    monkeypatch.setattr(cw, "_is_mic_in_use_by_others", lambda: True)

    snap = snapshot_pc_state()
    assert snap.active_process == "Code.exe"
    assert snap.active_window_title == "uno - VS Code"
    assert snap.is_fullscreen is False
    assert snap.ram_pct == 48.5
    assert snap.cpu_pct == 12.0
    assert snap.idle_seconds == 7.5
    assert snap.mic_in_use_by_others is True
    assert snap.updated_at > 0
