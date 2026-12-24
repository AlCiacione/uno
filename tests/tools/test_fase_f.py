"""Test offline per Fase F: F2 (UWP/Notepad), F3 (hardening browser & proxy), F5 (cancel albero processi)."""
import asyncio
from ctypes import wintypes
import http.server
import socket
import subprocess
import sys
import threading
import time

import psutil
import pytest

from uno import config, win32
from uno.agent.worker import BackgroundWorker, termina_albero, worker
from uno.core import security, state
from uno.llm import live
from uno.tools import browser_cdp as bcdp
from uno.tools import tools
from uno.tools import ui_control as uic


# --- F2: UWP (Calcolatrice) e Blocco note Win11 ------------------------------


def test_win32_enum_windows_argtypes_declared():
    assert win32.user32.EnumWindows.argtypes == [win32.EnumWindowsProc, wintypes.LPARAM]
    assert win32.user32.EnumChildWindows.argtypes == [wintypes.HWND, win32.EnumWindowsProc, wintypes.LPARAM]
    assert "Document" in uic._INTERACTIVE_ROLES


def test_finestra_ospitata_child_and_top_fallback_and_uwp_gate(monkeypatch):
    class FakeUser32:
        def __init__(self, children, tops):
            self._children = children
            self._tops = tops

        def EnumChildWindows(self, hwnd, cb, lparam):
            for ch in self._children:
                if not cb(ch, lparam):
                    break
            return True

        def EnumWindows(self, cb, lparam):
            for tw in self._tops:
                if not cb(tw, lparam):
                    break
            return True

    pids = {100: 10, 101: 20, 200: 30, 300: 40}
    procs = {10: "ApplicationFrameHost.exe", 20: "CalculatorApp.exe", 30: "HxMail.exe", 40: "CalculatorApp.exe"}
    classes = {100: "ApplicationFrameWindow", 101: "Windows.UI.Core.CoreWindow", 200: "Windows.UI.Core.CoreWindow", 300: "Windows.UI.Core.CoreWindow"}
    titles = {100: "Calcolatrice", 101: "Calcolatrice", 200: "Posta", 300: "Calcolatrice"}

    monkeypatch.setattr(uic, "_pid_finestra", lambda h: pids.get(h, 0))
    monkeypatch.setattr(uic, "_get_process_name", lambda p: procs.get(p, ""))
    monkeypatch.setattr(uic, "_get_window_class", lambda h: classes.get(h, ""))
    monkeypatch.setattr(uic, "_get_window_title", lambda h: titles.get(h, ""))

    # 1. EnumChildWindows trova CalculatorApp.exe (in UI_WRITE_ALLOWLIST)
    monkeypatch.setattr(uic, "_user32", FakeUser32(children=[101], tops=[]))
    assert uic._finestra_ospitata(100) == 101

    # 2. Ripiega su EnumWindows se EnumChildWindows non trova la CoreWindow
    monkeypatch.setattr(uic, "_user32", FakeUser32(children=[], tops=[300]))
    assert uic._finestra_ospitata(100) == 300

    # 3. App UWP non in allowlist (HxMail.exe / WhatsApp) restano bloccate (ritorna 0 -> resta ApplicationFrameHost)
    monkeypatch.setattr(uic, "_user32", FakeUser32(children=[200], tops=[200]))
    assert uic._finestra_ospitata(100) == 0


def test_focus_com_uses_uia_setfocus_fallback(monkeypatch):
    class FakeWin:
        def __init__(self):
            self.focused = False
            self.Name = "Calcolatrice"

        def SetFocus(self):
            self.focused = True

    fake_win = FakeWin()
    monkeypatch.setattr(uic, "_resolve_target_window_com", lambda _f: (fake_win, 555))
    monkeypatch.setattr(uic, "_get_window_pid", lambda _h: 20)
    monkeypatch.setattr(uic, "_get_process_name", lambda _p: "CalculatorApp.exe")
    monkeypatch.setattr(uic, "_get_window_title", lambda _h: "Calcolatrice")
    monkeypatch.setattr(uic, "_get_window_class", lambda _h: "ApplicationFrameWindow")
    monkeypatch.setattr(uic, "_focus_hwnd", lambda _h: False)
    monkeypatch.setattr(uic, "_get_foreground_hwnd", lambda: 555 if fake_win.focused else 0)

    res = uic._focus_com("Calcolatrice")
    assert fake_win.focused is True
    assert "primo piano" in res


# --- F3: Browser hardening & mini proxy anti DNS rebinding -------------------


@pytest.mark.parametrize(
    "attrs,ax_name,expected",
    [
        ({"autocomplete": "cc-number"}, "Numero carta", True),
        ({"autocomplete": "cc-csc"}, "Codice", True),
        ({"autocomplete": "one-time-code"}, "Codice", True),
        ({"autocomplete": "current-password"}, "Campo", True),
        ({"id": "otp"}, "Inserisci", True),
        ({"name": "iban"}, "Conto", True),
        ({"aria-label": "CVV"}, "Campo", True),
        ({"name": "pin"}, "Campo", True),
        ({"name": "opinion", "id": "search"}, "Cerca opinioni", False),
    ],
)
def test_browser_sensitive_fields_detection(attrs, ax_name, expected):
    assert bcdp._is_sensitive_field(attrs, ax_name) is expected


def test_browser_resolve_node_blocks_sensitive_autocomplete_and_attributes(monkeypatch):
    monkeypatch.setattr(
        bcdp._cdp,
        "call",
        lambda method, params=None, timeout=10.0: {
            "node": {"attributes": ["type", "text", "autocomplete", "cc-number", "id", "card"]}
        },
    )
    _href, is_pw = bcdp._resolve_node_href_and_pw(42, {"name": {"value": "Numero"}, "properties": []})
    assert is_pw is True

    node_cc = bcdp.BrowserNode(
        eid=801, backend_node_id=42, role="textbox", name="Numero",
        href="", page_url="https://shop.example/", is_password=True,
    )
    bcdp._save_node(node_cc)
    res = bcdp.browser("type", elemento=801, testo="4111")
    assert res.startswith("Bloccato:") and "password" in res.lower()


def test_browser_open_and_type_check_memoria_and_split_outbound(monkeypatch):
    monkeypatch.setattr(tools, "memoria_fatti", lambda: ["il mio codice segreto e' Zeta99-Alfa"])
    state.mark_tainted("browser")

    # Fatto in memoria bloccato in browser("open") e browser("type")
    res_open = bcdp.browser("open", url="https://example.org/?q=Zeta99-Alfa")
    assert res_open.startswith("Bloccato")

    node = bcdp.BrowserNode(
        eid=802, backend_node_id=43, role="textbox", name="Cerca",
        href="", page_url="https://example.org/", is_password=False,
    )
    bcdp._save_node(node)
    assert bcdp.browser("type", elemento=802, testo="Zeta99-Alfa").startswith("Bloccato")

    # Esfiltrazione spezzata su due chiamate tramite state.outbound_testi
    state.record_local_read("segreto_spezzato_XYZ123")
    res1 = bcdp.browser("type", elemento=802, testo="segreto_spez")
    assert res1.startswith("IN ATTESA DI CONFERMA")
    security.clear_pending_actions()
    res2 = bcdp.browser("type", elemento=802, testo="zato_XYZ123")
    assert res2.startswith("Bloccato")


def test_build_launch_args_includes_proxy_and_webrtc():
    args = bcdp._build_launch_args("chrome.exe", r"C:\tmp\prof", proxy_port=45678)
    assert "--proxy-server=http://127.0.0.1:45678" in args
    assert "--proxy-bypass-list=<-loopback>" in args
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in args


def _start_local_http_server():
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK_LOCAL")

        def log_message(self, format, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, hits


def test_local_safe_proxy_blocks_local_ip_rebinding_and_forwards_public(monkeypatch):
    srv, hits = _start_local_http_server()
    srv_port = srv.server_address[1]

    async def _run():
        proxy = bcdp._LocalSafeProxy()
        p_port = await proxy.start()
        try:
            async def _send_raw(req: bytes) -> bytes:
                r, w = await asyncio.open_connection("127.0.0.1", p_port)
                w.write(req)
                await w.drain()
                data = await asyncio.wait_for(r.read(), timeout=3.0)
                w.close()
                return data

            # 1. GET verso 127.0.0.1 bloccato con 403 e zero hit al server locale
            resp_get = await _send_raw(f"GET http://127.0.0.1:{srv_port}/test HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode())
            assert b"403 Forbidden" in resp_get
            assert hits == []

            # 2. CONNECT verso 127.0.0.1 e 192.168.1.10 bloccati con 403
            resp_conn1 = await _send_raw(f"CONNECT 127.0.0.1:{srv_port} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
            resp_conn2 = await _send_raw(b"CONNECT 192.168.1.10:443 HTTP/1.1\r\nHost: 192.168.1.10\r\n\r\n")
            assert b"403 Forbidden" in resp_conn1
            assert b"403 Forbidden" in resp_conn2

            # 3. DNS rebinding simulato: un record pubblico + un record privato -> bloccato
            loop = asyncio.get_running_loop()
            dns_calls = []

            async def fake_getaddrinfo_rebind(host, port, **kw):
                dns_calls.append(host)
                return [
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
                ]

            monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo_rebind)
            resp_rebind = await _send_raw(b"CONNECT rebind.example:443 HTTP/1.1\r\nHost: rebind.example\r\n\r\n")
            assert b"403 Forbidden" in resp_rebind
            assert dns_calls == ["rebind.example"]

            # 4. Forwarding consentito: una sola risoluzione DNS, si connette direttamente all'IP verificato
            dns_calls.clear()

            async def fake_getaddrinfo_ok(host, port, **kw):
                dns_calls.append(host)
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

            monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo_ok)
            monkeypatch.setattr(security, "_is_public_ip", lambda _ip: True)

            resp_ok = await _send_raw(f"GET http://pub.example:{srv_port}/ciao HTTP/1.1\r\nHost: pub.example\r\nConnection: close\r\n\r\n".encode())
            assert b"200 OK" in resp_ok and b"OK_LOCAL" in resp_ok
            assert hits == ["/ciao"]
            assert dns_calls == ["pub.example"]

            r_c, w_c = await asyncio.open_connection("127.0.0.1", p_port)
            w_c.write(f"CONNECT pub.example:{srv_port} HTTP/1.1\r\nHost: pub.example\r\n\r\n".encode())
            await w_c.drain()
            tunnel_head = await asyncio.wait_for(r_c.readuntil(b"\r\n\r\n"), timeout=3.0)
            assert b"200 Connection Established" in tunnel_head
            w_c.write(b"GET /tunnel HTTP/1.1\r\nHost: pub.example\r\nConnection: close\r\n\r\n")
            await w_c.drain()
            tunnel_body = await asyncio.wait_for(r_c.read(), timeout=3.0)
            w_c.close()
            assert b"OK_LOCAL" in tunnel_body
            assert "/tunnel" in hits
        finally:
            await proxy.close()

    try:
        asyncio.run(_run())
    finally:
        srv.shutdown()
        srv.server_close()


def test_local_safe_proxy_close_cancels_pending_client_tasks():
    async def _run():
        proxy = bcdp._LocalSafeProxy()
        p_port = await proxy.start()
        r, w = await asyncio.open_connection("127.0.0.1", p_port)
        try:
            # Lascia aperta la connessione senza inviare gli header HTTP
            await asyncio.sleep(0.05)
            assert len(proxy._tasks) >= 1
            await proxy.close()
            assert len(proxy._tasks) == 0
        finally:
            w.close()
            try:
                await w.wait_closed()
            except Exception:
                pass

    asyncio.run(_run())


# --- F5: Cancellazione reale dell'albero di processi -------------------------


_SPAWN_CHILD_CODE = (
    "import subprocess, sys, time; "
    "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
    "time.sleep(30)"
)


def _wait_child_pid(proc: subprocess.Popen, timeout: float = 4.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            children = psutil.Process(proc.pid).children(recursive=True)
            if children:
                return children[0].pid
        except psutil.NoSuchProcess:
            break
        time.sleep(0.05)
    raise AssertionError("Il processo figlio non e' stato avviato in tempo")


def _wait_dead(pids: list[int], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(psutil.pid_exists(p) for p in pids):
            return
        time.sleep(0.05)
    alive = [p for p in pids if psutil.pid_exists(p)]
    raise AssertionError(f"Processi ancora vivi dopo cancel: {alive}")


def test_worker_cancel_kills_process_tree_for_command_and_callable():
    w = BackgroundWorker(max_concurrent=4)
    child_pid_container: list[int] = []
    procs_to_clean: list[subprocess.Popen] = []
    try:
        # 1. run_command background: cancel(task_id) uccide padre + figlio
        res = w.run_command([sys.executable, "-c", _SPAWN_CHILD_CODE], background=True, label="spawn")
        tid = res.split("id=")[1].split(")")[0]
        job = w._jobs[tid]
        assert job.proc is not None
        procs_to_clean.append(job.proc)
        child_pid = _wait_child_pid(job.proc)
        child_pid_container.append(child_pid)
        parent_pid = job.proc.pid

        out = w.cancel(tid)
        assert "annullato" in out
        _wait_dead([parent_pid, child_pid])

        # 2. run_callable con register_proc (simula python background=True): cancel(task_id) uccide l'albero
        started = threading.Event()
        holder: dict[str, subprocess.Popen] = {}

        def _fake_python_bg():
            p = subprocess.Popen(
                [sys.executable, "-c", _SPAWN_CHILD_CODE],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            procs_to_clean.append(p)
            holder["p"] = p
            w.register_proc(p)
            started.set()
            try:
                p.communicate(timeout=20)
            finally:
                w.unregister_proc(p)
            return "fatto"

        res2 = w.run_callable("python", _fake_python_bg, background=True)
        tid2 = res2.split("id=")[1].split(")")[0]
        assert started.wait(timeout=3.0)
        p2 = holder["p"]
        cpid2 = _wait_child_pid(p2)
        child_pid_container.append(cpid2)

        assert "annullato" in w.cancel(tid2)
        _wait_dead([p2.pid, cpid2])
    finally:
        w.shutdown()
        for p in procs_to_clean:
            termina_albero(p)
        for cpid in child_pid_container:
            try:
                psutil.Process(cpid).kill()
            except Exception:
                pass


def test_worker_cancel_call_kills_inline_and_fast_wait_trees():
    w = BackgroundWorker(max_concurrent=4)
    procs_to_clean: list[subprocess.Popen] = []
    child_pids: list[int] = []
    try:
        # 1. bind_call durante fast_wait di run_command
        def _run_bound_cmd():
            with w.bind_call("call-cmd"):
                return w.run_command([sys.executable, "-c", _SPAWN_CHILD_CODE], fast_wait=10.0, label="spawn")

        t1 = threading.Thread(target=_run_bound_cmd, daemon=True)
        t1.start()
        deadline = time.monotonic() + 3.0
        job = None
        while time.monotonic() < deadline and job is None:
            tids = list(w._call_jobs.get("call-cmd") or ())
            if tids:
                job = w._jobs.get(tids[0])
            time.sleep(0.02)
        assert job is not None and job.proc is not None
        procs_to_clean.append(job.proc)
        cpid1 = _wait_child_pid(job.proc)
        child_pids.append(cpid1)

        assert w.cancel_call("call-cmd") is True
        _wait_dead([job.proc.pid, cpid1])
        t1.join(timeout=2.0)

        # 2. bind_call + register_proc inline (simula python background=False)
        started = threading.Event()
        holder: dict[str, subprocess.Popen] = {}

        def _run_bound_inline():
            with w.bind_call("call-py"):
                p = subprocess.Popen(
                    [sys.executable, "-c", _SPAWN_CHILD_CODE],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                procs_to_clean.append(p)
                holder["p"] = p
                w.register_proc(p)
                started.set()
                try:
                    p.communicate(timeout=20)
                finally:
                    w.unregister_proc(p)

        t2 = threading.Thread(target=_run_bound_inline, daemon=True)
        t2.start()
        assert started.wait(timeout=3.0)
        p2 = holder["p"]
        cpid2 = _wait_child_pid(p2)
        child_pids.append(cpid2)

        assert w.cancel_call("call-py") is True
        _wait_dead([p2.pid, cpid2])
        t2.join(timeout=2.0)
    finally:
        w.shutdown()
        for p in procs_to_clean:
            termina_albero(p)
        for cpid in child_pids:
            try:
                psutil.Process(cpid).kill()
            except Exception:
                pass


def test_live_tool_call_cancellation_calls_worker_cancel_call(monkeypatch):
    """Verifica in live._turno che tool_call_cancellation invochi worker.cancel_call(cid)."""
    cancelled: list[str] = []
    monkeypatch.setattr(worker, "cancel_call", lambda cid: cancelled.append(cid) or True)

    class _FC:
        id = "fc-99"
        name = "python"
        args = {"codice": "import time; time.sleep(10)"}

    class _Cancel:
        ids = ["fc-99"]

    class _SC:
        input_transcription = None
        model_turn = None
        output_transcription = None
        turn_complete = True
        interaction_status = "IDLE"

    class _MsgTool:
        usage_metadata = None
        session_resumption_update = None
        tool_call_cancellation = _Cancel() if False else None
        tool_call = type("TC", (), {"function_calls": [_FC()]})()
        go_away = None
        server_content = None

    class _MsgCancel:
        usage_metadata = None
        session_resumption_update = None
        tool_call_cancellation = _Cancel()
        tool_call = None
        go_away = None
        server_content = _SC()

    class _FakeSession:
        async def send_client_content(self, **_kw):
            pass

        async def send_tool_response(self, **_kw):
            pass

        async def receive(self):
            yield _MsgTool()
            await asyncio.sleep(0.05)
            yield _MsgCancel()

    gate = threading.Event()

    def _slow_tool(_tc):
        gate.wait(timeout=1.0)
        return {"status": "ok", "retryable": False, "result": "ok"}

    monkeypatch.setattr(live, "_sessione", _FakeSession())
    monkeypatch.setattr(live, "_esegui_tool", _slow_tool)
    monkeypatch.setattr(live, "_battuta", lambda _n: None)

    import queue
    q_ev: queue.Queue = queue.Queue()
    try:
        asyncio.run(live._turno(q_ev, testo="esegui"))
    finally:
        gate.set()

    assert "fc-99" in cancelled
