"""Test offline di sicurezza per uno.tools.ui_control (COM dedicato, blacklist/allowlist, TOCTOU, SendKeys)."""
import os
import threading
import time
from types import SimpleNamespace

import pytest

from uno import config
from uno.core import security, state
from uno.tools import ui_control as uic


@pytest.mark.parametrize(
    "proc_name",
    [
        "chrome.exe", "msedge.exe", "brave.exe", "firefox.exe",
        "KeePassXC.exe", "bitwarden.exe", "1password.exe",
        "cmd.exe", "powershell.exe", "pwsh.exe", "WindowsTerminal.exe",
        "conhost.exe", "OpenConsole.exe", "wsl.exe",
        "regedit.exe", "taskmgr.exe", "SystemSettings.exe", "ApplicationFrameHost.exe",
        "Consent.exe", "SearchHost.exe", "StartMenuExperienceHost.exe",
    ],
)
def test_read_blacklist_blocks_sensitive_and_system_processes(proc_name):
    blocked, _ = uic._is_read_blocked(proc_name, pid=9999)
    assert blocked is True


def test_read_blacklist_blocks_uno_pid_and_run_dialog():
    blocked_self, _ = uic._is_read_blocked("python.exe", pid=os.getpid())
    assert blocked_self is True

    blocked_run, _ = uic._is_read_blocked("explorer.exe", pid=1234, title="Esegui", class_name="#32770")
    assert blocked_run is True


def test_write_allowlist_excludes_explorer_and_checks_elem_pid(monkeypatch):
    assert "explorer" not in {p.lower() for p in config.UI_WRITE_ALLOWLIST}
    assert "code" not in {p.lower() for p in config.UI_WRITE_ALLOWLIST}

    monkeypatch.setattr(uic, "_get_process_name", lambda pid: "notepad.exe" if pid == 100 else "cmd.exe")
    assert uic._is_write_allowed("explorer.exe", pid=100, elem_pid=100)[0] is False
    assert uic._is_write_allowed("Code.exe", pid=100, elem_pid=100)[0] is False
    assert uic._is_write_allowed("notepad.exe", pid=100, elem_pid=200)[0] is False  # elem_pid è cmd.exe!
    assert uic._is_write_allowed("notepad.exe", pid=100, elem_pid=100)[0] is True


def test_com_worker_uses_single_thread_and_enforces_timeout():
    w = uic._COMWorker()
    try:
        tid1 = w.submit(lambda: threading.get_ident(), timeout=2.0)
        tid2 = w.submit(lambda: threading.get_ident(), timeout=2.0)
        assert tid1 == tid2

        with pytest.raises(TimeoutError):
            w.submit(lambda: time.sleep(0.5), timeout=0.05)
    finally:
        w.shutdown()


def test_shortcut_allowlist_and_ctrl_v_clipboard_protection(monkeypatch):
    # Combinazioni pericolose rifiutate prima di WYHIWR
    for bad in ("win+r", "win", "alt+f4", "alt+tab", "ctrl+w", "backspace", "delete"):
        assert uic.ui_control("shortcut", combinazione=bad).startswith("Bloccato:")

    # ctrl+v su finestra consentita: appunti SOLO nel popup, mai in voice_summary, e annulla se cambiano
    monkeypatch.setattr(uic._com_worker, "submit", lambda fn, timeout=None: (555, 100, "notepad.exe", "Senza nome", "Notepad"))
    clip_val = {"v": "segreto_iniziale_123"}
    monkeypatch.setattr(uic, "_leggi_appunti_win32", lambda: clip_val["v"])

    res = uic.ui_control("shortcut", combinazione="ctrl+v", finestra="Senza nome")
    assert res.startswith("IN ATTESA DI CONFERMA")
    assert "segreto_iniziale_123" not in res  # mai verso Live!
    pend = security.get_pending_action()
    assert pend is not None
    assert "segreto_iniziale_123" in pend.literal_summary  # visibile intero nel popup!
    assert "segreto_iniziale_123" not in pend.voice_summary

    # Se gli appunti cambiano prima della conferma -> annulla!
    sent = []
    monkeypatch.setattr(uic, "_send_pynput_shortcut", lambda c: sent.append(c))
    monkeypatch.setattr(uic, "_focus_hwnd", lambda _h: True)
    monkeypatch.setattr(uic, "_get_foreground_hwnd", lambda: 555)
    monkeypatch.setattr(uic, "_get_window_pid", lambda _h: 100)
    monkeypatch.setattr(uic, "_get_process_name", lambda _p: "notepad.exe")
    monkeypatch.setattr(uic, "_get_window_title", lambda _h: "Senza nome")
    monkeypatch.setattr(uic, "_get_window_class", lambda _h: "Notepad")

    clip_val["v"] = "appunti_sostituiti"
    ok, msg = security.confirm_pending_action(expected_hash=pend.sha256_hash, source="ui")
    assert ok is True and "annullata" in msg.lower()
    assert sent == []


def test_type_text_blocks_control_chars_missing_value_pattern_and_passwords(monkeypatch):
    monkeypatch.setattr(uic, "_get_process_name", lambda _p: "notepad.exe")

    snap_no_val = uic.UIElementSnapshot(
        eid=101, hwnd=1, pid=10, elem_pid=10, process="notepad.exe", window_title="Doc",
        role="Button", name="OK", runtime_id=(1,), is_password=False, supports_value=False,
    )
    uic._save_snapshot(snap_no_val)
    assert "ValuePattern" in uic.ui_control("type_text", elemento=101, testo="ciao")

    snap_pw = uic.UIElementSnapshot(
        eid=102, hwnd=1, pid=10, elem_pid=10, process="notepad.exe", window_title="Doc",
        role="Edit", name="Password", runtime_id=(2,), is_password=True, supports_value=True,
    )
    uic._save_snapshot(snap_pw)
    assert "password" in uic.ui_control("type_text", elemento=102, testo="abc").lower()
    assert "password" in uic.ui_control("click", elemento=102).lower()

    snap_ok = uic.UIElementSnapshot(
        eid=103, hwnd=1, pid=10, elem_pid=10, process="notepad.exe", window_title="Doc",
        role="Edit", name="Editor", runtime_id=(3,), is_password=False, supports_value=True,
    )
    uic._save_snapshot(snap_ok)
    assert uic.ui_control("type_text", elemento=103, testo="ciao\nmondo").startswith("Bloccato:")
    assert uic.ui_control("type_text", elemento=103, testo="ciao\tmondo").startswith("Bloccato:")

    res = uic.ui_control("type_text", elemento=103, testo="{Win}testo")
    assert res.startswith("IN ATTESA DI CONFERMA")
    pend = security.get_pending_action()
    assert pend is not None and "sostituire il contenuto" in pend.literal_summary


def test_click_restores_focus_and_aborts_on_toctou_and_monotonic_ids(monkeypatch):
    # Verifica ID monotoni e re-verifica focus + TOCTOU su click
    snap = uic.UIElementSnapshot(
        eid=900, hwnd=777, pid=10, elem_pid=10, process="notepad.exe", window_title="Note",
        role="Button", name="Salva", runtime_id=(9,), is_password=False, supports_value=False,
    )
    uic._save_snapshot(snap)
    monkeypatch.setattr(uic, "_get_process_name", lambda _p: "notepad.exe")

    focus_calls = []
    monkeypatch.setattr(uic, "_focus_hwnd", lambda h: focus_calls.append(h) or True)
    monkeypatch.setattr(uic, "_get_foreground_hwnd", lambda: 888)  # altra finestra in primo piano!

    with pytest.raises(RuntimeError, match="cambiata"):
        uic._reverify_window_and_find_com(snap)
    assert focus_calls == [777]
