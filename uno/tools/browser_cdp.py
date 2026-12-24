"""Browser isolato via Chrome DevTools Protocol (CDP): 127.0.0.1, profilo dedicato, Fetch.requestPaused."""
import asyncio
from dataclasses import dataclass
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request

import websockets

from .. import config
from ..core import security, state
from ..llm import reader
from ..logging_setup import tools_logger
from .file_e_python import _chiedi

_AX_INTERACTIVE_ROLES = frozenset({
    "button", "link", "textbox", "searchbox", "combobox",
    "checkbox", "radio", "menuitem", "tab",
})

_SENSITIVE_AUTOCOMPLETE = frozenset({
    "current-password", "new-password", "cc-number", "cc-csc",
    "cc-exp", "cc-exp-month", "cc-exp-year", "cc-name", "one-time-code",
})
_SENSITIVE_FIELD_RE = re.compile(
    r"\b(password|passwd|pwd|iban|cvv|cvc|csc|otp|pin|card[-_ ]?number|credit[-_ ]?card|carta[-_ ]?di[-_ ]?credito|codice[-_ ]?sicurezza)\b",
    re.I,
)

_FORBIDDEN_PROFILE_FRAGMENTS = (
    os.path.join("google", "chrome", "user data"),
    os.path.join("microsoft", "edge", "user data"),
    "bravesoftware",
    os.path.join("mozilla", "firefox", "profiles"),
)


@dataclass
class BrowserNode:
    eid: int
    backend_node_id: int
    role: str
    name: str
    href: str
    page_url: str
    is_password: bool


def _validate_profile_dir(profile_dir: str) -> str:
    """Rifiuta con ValueError (mai assert) i profili personali dei browser o directory di sistema."""
    raw = str(profile_dir or "").strip()
    if not raw:
        raise ValueError("Percorso profilo CDP vuoto.")
    norm = os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(raw))))
    for frag in _FORBIDDEN_PROFILE_FRAGMENTS:
        if frag in norm:
            raise ValueError(f"Profilo browser personale vietato per CDP: {raw}")
    expected_base = os.path.normcase(os.path.realpath(os.path.abspath(config.DATA_DIR)))
    if not (norm == expected_base or norm.startswith(expected_base + os.sep)):
        # Consente solo percorsi chiaramente dedicati (es. tmp_path nei test), mai APPDATA/LOCALAPPDATA/User Data.
        appdata = os.path.normcase(os.environ.get("APPDATA", ""))
        localappdata = os.path.normcase(os.environ.get("LOCALAPPDATA", ""))
        for sys_dir in (appdata, localappdata):
            if sys_dir and (norm == sys_dir or norm.startswith(sys_dir + os.sep)):
                raise ValueError(f"Profilo CDP non puo' stare in cartella utente browser: {raw}")
    return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))


def _find_browser_executable() -> str:
    if config.BROWSER_EXECUTABLE and os.path.isfile(config.BROWSER_EXECUTABLE):
        return config.BROWSER_EXECUTABLE
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        shutil.which("msedge"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    raise RuntimeError("Nessun eseguibile Chrome o Edge trovato sul sistema.")


def _build_launch_args(exe: str, profile_dir: str, proxy_port: int | None = None) -> list[str]:
    args = [
        exe,
        f"--user-data-dir={profile_dir}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=0",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if proxy_port:
        args.append(f"--proxy-server=http://127.0.0.1:{proxy_port}")
        args.append("--proxy-bypass-list=<-loopback>")
    args.append("about:blank")
    return args


def _read_devtools_port(profile_dir: str, timeout: float = 10.0) -> int:
    port_file = os.path.join(profile_dir, "DevToolsActivePort")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.isfile(port_file):
            try:
                with open(port_file, encoding="utf-8") as f:
                    first = f.readline().strip()
                port = int(first)
                if 1 <= port <= 65535:
                    return port
            except (OSError, ValueError):
                pass
        time.sleep(0.1)
    raise TimeoutError("DevToolsActivePort non trovato dopo l'avvio del browser.")


def _http_get_json(url: str, timeout: float = 3.0):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _clean_text(text: str, max_len: int = 60) -> str:
    return " ".join(str(text or "").split())[:max_len]


def _normalize_open_url(raw: str) -> str:
    u = str(raw or "").strip()
    if not u:
        return ""
    if "://" not in u and not (":" in u.split("/", 1)[0]):
        u = "https://" + u
    return u


def _should_allow_fetch_request(req_url: str, resource_type: str) -> tuple[bool, str]:
    raw = str(req_url or "").strip()
    low = raw.lower()
    if low == "about:blank":
        return True, ""
    if resource_type != "Document" and low.startswith(("data:", "blob:")):
        return True, ""
    return security.is_url_dns_safe(raw)


class _LocalSafeProxy:
    """Mini forward proxy HTTP/CONNECT su 127.0.0.1: risolve il DNS una sola volta, blocca IP locali/privati
    (iframe, ServiceWorker, WebSocket) e si connette direttamente all'IP verificato (anti DNS rebinding)."""

    def __init__(self):
        self._server: asyncio.AbstractServer | None = None
        self.port: int = 0
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_client, host="127.0.0.1", port=0)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])
        return self.port

    async def close(self) -> None:
        srv = self._server
        self._server = None
        self.port = 0
        if srv is not None:
            srv.close()
        tasks = list(self._tasks)
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if srv is not None:
            try:
                await srv.wait_closed()
            except Exception:
                pass

    @staticmethod
    async def _resolve_public_target(host: str, port: int) -> tuple[str, int, int] | None:
        clean_host = (host or "").strip().strip("[]")
        if not clean_host or not (1 <= port <= 65535):
            return None
        host_url = f"[{clean_host}]" if ":" in clean_host else clean_host
        if not security.is_url_syntax_safe(f"http://{host_url}:{port}/")[0]:
            return None
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(clean_host, port, type=socket.SOCK_STREAM)
        except OSError:
            return None
        if not infos:
            return None
        for info in infos:
            if not security._is_public_ip(info[4][0]):
                return None
        return infos[0][4][0], port, infos[0][0]

    @staticmethod
    async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while True:
                chunk = await src.read(65536)
                if not chunk:
                    break
                dst.write(chunk)
                await dst.drain()
            if dst.can_write_eof():
                dst.write_eof()
        except (OSError, asyncio.CancelledError):
            pass

    @staticmethod
    def _parse_connect_target(target: str) -> tuple[str, int]:
        if target.startswith("["):
            host, _, rest = target[1:].partition("]")
            port_str = rest.lstrip(":")
            return host, int(port_str) if port_str else 443
        host, sep, port_str = target.rpartition(":")
        if sep and port_str.isdigit():
            return host, int(port_str)
        return target, 443

    async def _send_403(self, writer: asyncio.StreamWriter, target: str) -> None:
        tools_logger.warning(f"[CDP-PROXY] bloccato: {target[:120]}")
        writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
        await writer.drain()

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        remote_w: asyncio.StreamWriter | None = None
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
            if len(raw_head) > 16384:
                return
            lines = raw_head.decode("latin-1", errors="replace").split("\r\n")
            parts = lines[0].split(" ", 2)
            if len(parts) != 3:
                return
            method, target, version = parts
            if method.upper() == "CONNECT":
                try:
                    host, port = self._parse_connect_target(target)
                except ValueError:
                    await self._send_403(writer, target)
                    return
                resolved = await self._resolve_public_target(host, port)
                if resolved is None:
                    await self._send_403(writer, target)
                    return
                ip, port, family = resolved
                remote_r, remote_w = await asyncio.wait_for(
                    asyncio.open_connection(host=ip, port=port, family=family), timeout=10.0
                )
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
            else:
                parsed = urllib.parse.urlsplit(target)
                if parsed.scheme.lower() != "http" or not parsed.hostname:
                    await self._send_403(writer, target)
                    return
                port = parsed.port or 80
                resolved = await self._resolve_public_target(parsed.hostname, port)
                if resolved is None:
                    await self._send_403(writer, target)
                    return
                ip, port, family = resolved
                remote_r, remote_w = await asyncio.wait_for(
                    asyncio.open_connection(host=ip, port=port, family=family), timeout=10.0
                )
                rel = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
                hdrs = [
                    h for h in lines[1:]
                    if h and h.split(":", 1)[0].strip().lower() not in ("proxy-connection", "proxy-authorization")
                ]
                out_head = "\r\n".join([f"{method} {rel} {version}", *hdrs, "", ""])
                remote_w.write(out_head.encode("latin-1", errors="replace"))
                await remote_w.drain()
            await asyncio.gather(self._pipe(reader, remote_w), self._pipe(remote_r, writer), return_exceptions=True)
        except Exception:
            pass
        finally:
            for w in (remote_w, writer):
                if w is not None:
                    try:
                        w.close()
                    except Exception:
                        pass


class _CDPClient:
    """Client CDP asincrono su thread dedicato uno-cdp con Fetch interception pre-invio."""

    def __init__(self):
        self._lock = threading.Lock()
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True, name="uno-cdp").start()
        self._proc: subprocess.Popen | None = None
        self._port: int | None = None
        self._ws = None
        self._recv_task: asyncio.Task | None = None
        self._rpc_id = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._active_target_id: str = ""
        self._popup_urls: list[str] = []
        self.navigazioni_bloccate: list[str] = []  # documenti fermati da Fetch (es. redirect verso la LAN)
        self.dialoghi: list[str] = []              # alert/confirm/prompt chiusi d'ufficio
        self._last_used: float = 0.0
        self._proxy: _LocalSafeProxy | None = None

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._ws is not None

    def touch(self) -> None:
        self._last_used = time.monotonic()

    def ensure_started(self) -> None:
        with self._lock:
            if self.is_running():
                self.touch()
                return
            self._close_sync()
            profile_dir = _validate_profile_dir(config.BROWSER_CDP_PROFILE_DIR)
            os.makedirs(profile_dir, exist_ok=True)
            port_file = os.path.join(profile_dir, "DevToolsActivePort")
            if os.path.exists(port_file):
                try:
                    os.remove(port_file)
                except OSError:
                    pass
            exe = _find_browser_executable()
            proxy = _LocalSafeProxy()
            proxy_port = asyncio.run_coroutine_threadsafe(proxy.start(), self._loop).result(timeout=5.0)
            self._proxy = proxy
            args = _build_launch_args(exe, profile_dir, proxy_port=proxy_port)
            self._proc = subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                self._port = _read_devtools_port(profile_dir, timeout=10.0)
                fut = asyncio.run_coroutine_threadsafe(self._connect_ws(self._port), self._loop)
                fut.result(timeout=10.0)
            except Exception:
                self._close_sync()
                raise
            self.touch()

    async def _connect_ws(self, port: int) -> None:
        targets = await asyncio.to_thread(_http_get_json, f"http://127.0.0.1:{port}/json/list")
        page = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
        if not page:
            raise RuntimeError("Nessun target pagina disponibile su CDP.")
        self._active_target_id = str(page.get("id") or "")
        self._ws = await websockets.connect(page["webSocketDebuggerUrl"], max_size=8 * 1024 * 1024)
        self._recv_task = asyncio.create_task(self._recv_loop())
        await self._call("Page.enable")
        await self._call("DOM.enable")
        await self._call("Accessibility.enable")
        await self._call("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]})
        await self._call("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True})

    async def _recv_loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(msg["error"].get("message", "Errore CDP")))
                        else:
                            fut.set_result(msg.get("result", {}))
                    continue
                method = msg.get("method")
                params = msg.get("params") or {}
                if method == "Fetch.requestPaused":
                    asyncio.create_task(self._on_request_paused(params))
                elif method == "Page.javascriptDialogOpening":
                    # Un alert blocca ogni Runtime.evaluate finche' non si chiude: lo si chiude
                    # subito (annulla) e il testo resta come dato per il prossimo 'read'.
                    self.dialoghi.append(str(params.get("message") or "")[:200])
                    asyncio.create_task(self._call("Page.handleJavaScriptDialog", {"accept": False}))
                elif method == "Target.attachedToTarget":
                    asyncio.create_task(self._on_target_attached(params))
        except Exception:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("Connessione CDP chiusa"))
            self._pending.clear()

    async def _on_request_paused(self, params: dict) -> None:
        req_id = params.get("requestId")
        req_url = (params.get("request") or {}).get("url") or ""
        res_type = params.get("resourceType") or "Other"
        ok, _reason = await asyncio.to_thread(_should_allow_fetch_request, req_url, res_type)
        try:
            if ok:
                await self._call("Fetch.continueRequest", {"requestId": req_id})
            else:
                tools_logger.warning(f"[CDP] Fetch bloccato pre-invio ({res_type}): {req_url}")
                if res_type == "Document":
                    self.navigazioni_bloccate.append(req_url)
                await self._call("Fetch.failRequest", {"requestId": req_id, "errorReason": "AccessDenied"})
        except Exception:
            pass

    async def _on_target_attached(self, params: dict) -> None:
        info = params.get("targetInfo") or {}
        tid = str(info.get("targetId") or "")
        if info.get("type") == "page" and tid and tid != self._active_target_id:
            pop_url = str(info.get("url") or "")
            if pop_url and pop_url != "about:blank":
                self._popup_urls.append(pop_url)
            try:
                await self._call("Target.closeTarget", {"targetId": tid})
            except Exception:
                pass

    async def _call(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        if self._ws is None:
            raise ConnectionError("CDP non connesso")
        cid = next(self._rpc_id)
        fut = self._loop.create_future()
        self._pending[cid] = fut
        await self._ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
        return await asyncio.wait_for(fut, timeout=timeout)

    def call(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        self.touch()
        fut = asyncio.run_coroutine_threadsafe(self._call(method, params, timeout=timeout), self._loop)
        return fut.result(timeout=timeout + 1.0)

    def drain_extra_tabs(self) -> str | None:
        """Chiude eventuali nuove tab aperte dal click e ritorna l'ultimo URL intercettato."""
        last_url = self._popup_urls.pop(-1) if self._popup_urls else None
        self._popup_urls.clear()
        if self._port:
            try:
                targets = _http_get_json(f"http://127.0.0.1:{self._port}/json/list")
                for t in targets:
                    tid = str(t.get("id") or "")
                    if t.get("type") == "page" and tid and tid != self._active_target_id:
                        u = str(t.get("url") or "")
                        if u and u != "about:blank":
                            last_url = u
                        try:
                            self.call("Target.closeTarget", {"targetId": tid}, timeout=3.0)
                        except Exception:
                            pass
            except Exception:
                pass
        return last_url

    def _close_sync(self) -> None:
        ws = self._ws
        rt = self._recv_task
        self._ws = None
        self._recv_task = None
        if ws is not None:
            try:
                asyncio.run_coroutine_threadsafe(ws.close(), self._loop).result(timeout=1.5)
            except Exception:
                pass
        if rt is not None and not rt.done():
            self._loop.call_soon_threadsafe(rt.cancel)
        proc = self._proc
        proxy = self._proxy
        self._proc = None
        self._proxy = None
        self._port = None
        self._active_target_id = ""
        self._popup_urls.clear()
        if proxy is not None:
            try:
                asyncio.run_coroutine_threadsafe(proxy.close(), self._loop).result(timeout=1.5)
            except Exception:
                pass
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def close(self) -> None:
        with self._lock:
            self._close_sync()

    def close_if_idle(self, max_idle_s: float) -> bool:
        if max_idle_s <= 0 or not self.is_running():
            return False
        if (time.monotonic() - self._last_used) >= max_idle_s:
            tools_logger.info(f"[CDP] chiusura browser isolato dopo {max_idle_s}s di inattivita'")
            self.close()
            return True
        return False


_cdp = _CDPClient()
_id_counter = itertools.count(1)
_nodes_lock = threading.Lock()
_nodes: dict[int, BrowserNode] = {}


def _save_node(node: BrowserNode) -> None:
    with _nodes_lock:
        _nodes[node.eid] = node
        if len(_nodes) > 400:
            for k in sorted(_nodes.keys())[:-250]:
                _nodes.pop(k, None)


def _get_node(eid: int) -> BrowserNode | None:
    with _nodes_lock:
        return _nodes.get(eid)


def close_browser() -> str:
    _cdp.close()
    with _nodes_lock:
        _nodes.clear()
    return "Browser isolato chiuso."


def close_if_idle(max_idle_s: float) -> bool:
    return _cdp.close_if_idle(max_idle_s)


def reset_for_tests() -> None:
    close_browser()


def _current_url() -> str:
    res = _cdp.call("Runtime.evaluate", {"expression": "window.location.href", "returnByValue": True})
    return str(((res.get("result") or {}).get("value")) or "")


def _navigate_and_verify(url: str) -> tuple[bool, str]:
    ok_dns, reason_dns = security.is_url_dns_safe(url)
    if not ok_dns:
        return False, f"Bloccato: {reason_dns}."
    _cdp.ensure_started()
    _cdp.navigazioni_bloccate.clear()
    esito = _cdp.call("Page.navigate", {"url": url})
    time.sleep(0.5)
    if _cdp.navigazioni_bloccate or esito.get("errorText"):
        # Il redirect verso un indirizzo vietato fallisce dentro Chrome ma l'URL restava quello
        # di partenza: prima veniva dichiarato "Aperta pagina".
        bloccato = _cdp.navigazioni_bloccate[-1] if _cdp.navigazioni_bloccate else ""
        try:
            _cdp.call("Page.navigate", {"url": "about:blank"})
        except Exception:
            pass
        if bloccato:
            return False, f"Bloccato: la pagina reindirizzava a un indirizzo non consentito ({bloccato[:80]})."
        return False, f"Errore: pagina non aperta ({esito.get('errorText')})."
    final_url = _current_url()
    if final_url and final_url != "about:blank":
        ok_final, reason_final = security.is_url_dns_safe(final_url)
        if not ok_final:
            try:
                _cdp.call("Page.navigate", {"url": "about:blank"})
            except Exception:
                pass
            return False, f"Bloccato dopo redirect: {reason_final}."
    return True, final_url or url


def _extract_ax_prop(node: dict, prop_name: str):
    for p in node.get("properties") or ():
        if p.get("name") == prop_name:
            return (p.get("value") or {}).get("value")
    return None


def _is_sensitive_field(attr_map: dict[str, str], ax_name: str = "") -> bool:
    """True per password, carte di credito, IBAN, CVV, OTP o PIN."""
    if attr_map.get("type", "").lower() == "password":
        return True
    ac_tokens = attr_map.get("autocomplete", "").lower().split()
    if any(tok in _SENSITIVE_AUTOCOMPLETE for tok in ac_tokens):
        return True
    for candidate in (
        attr_map.get("name", ""),
        attr_map.get("id", ""),
        attr_map.get("aria-label", ""),
        attr_map.get("placeholder", ""),
        ax_name,
    ):
        if candidate and _SENSITIVE_FIELD_RE.search(str(candidate)):
            return True
    return False


def _resolve_node_href_and_pw(backend_id: int, ax_node: dict) -> tuple[str, bool]:
    href = str(_extract_ax_prop(ax_node, "url") or "").strip()
    ax_name = str(((ax_node.get("name") or {}).get("value")) or "")
    is_pw = bool(_extract_ax_prop(ax_node, "protected")) or _is_sensitive_field({}, ax_name)
    if backend_id and (not href or not is_pw):
        try:
            desc = _cdp.call("DOM.describeNode", {"backendNodeId": backend_id})
            attrs = (desc.get("node") or {}).get("attributes") or []
            attr_map = {attrs[i].lower(): attrs[i + 1] for i in range(0, len(attrs) - 1, 2)}
            if not href and "href" in attr_map:
                href = str(attr_map["href"]).strip()
            if _is_sensitive_field(attr_map, ax_name):
                is_pw = True
        except Exception:
            pass
    return href, is_pw


def _read_page(domanda: str = "") -> str:
    _cdp.ensure_started()
    url = _current_url()
    txt_res = _cdp.call(
        "Runtime.evaluate",
        {"expression": "(document.body && document.body.innerText) || ''", "returnByValue": True},
    )
    raw_text = str(((txt_res.get("result") or {}).get("value")) or "")
    if _cdp.dialoghi:
        raw_text += "\n[Finestre di dialogo della pagina, chiuse da UNO: " + " | ".join(_cdp.dialoghi[-3:]) + "]"
        _cdp.dialoghi.clear()
    summary = reader.riassumi_non_fidato(raw_text, domanda=domanda, fonte=url or "browser") if raw_text.strip() else "(pagina vuota)"

    ax = _cdp.call("Accessibility.getFullAXTree")
    ax_nodes = ax.get("nodes") or []
    interactive: list[BrowserNode] = []
    for n in ax_nodes:
        if n.get("ignored"):
            continue
        role = str(((n.get("role") or {}).get("value")) or "").lower()
        if role not in _AX_INTERACTIVE_ROLES:
            continue
        name = _clean_text(((n.get("name") or {}).get("value")) or "")
        if not name:
            continue
        backend_id = int(n.get("backendDOMNodeId") or 0)
        if not backend_id:
            continue
        href, is_pw = _resolve_node_href_and_pw(backend_id, n)
        bnode = BrowserNode(
            eid=next(_id_counter),
            backend_node_id=backend_id,
            role=role,
            name=name,
            href=href,
            page_url=url,
            is_password=is_pw,
        )
        _save_node(bnode)
        interactive.append(bnode)
        if len(interactive) >= config.BROWSER_MAX_NODES:
            break

    lines = []
    for b in interactive:
        extra = f" -> {b.href[:120]}" if (b.role == "link" and b.href) else ""
        pw = " [PASSWORD]" if b.is_password else ""
        lines.append(f"[{b.eid}] {b.role} \"{b.name}\"{extra}{pw}")
    nodes_block = "\n".join(lines) or "(nessun elemento interattivo)"
    state.mark_tainted("browser")
    body = f"URL: {url}\nRiassunto:\n{summary}\n\nElementi interattivi:\n{nodes_block}"
    return security.frame_untrusted("BROWSER ISOLATO", body, limite=config.BROWSER_READ_MAX_CHARS, taint=False)


def _reverify_node(node: BrowserNode) -> None:
    cur_url = _current_url()
    if cur_url != node.page_url:
        raise RuntimeError(f"URL cambiato da '{node.page_url}' a '{cur_url}'")
    ax = _cdp.call("Accessibility.getPartialAXTree", {"backendNodeId": node.backend_node_id, "fetchRelatives": False})
    ax_nodes = ax.get("nodes") or []
    if not ax_nodes:
        raise RuntimeError("elemento non piu' presente nel DOM")
    cur = ax_nodes[0]
    cur_role = str(((cur.get("role") or {}).get("value")) or "").lower()
    cur_name = _clean_text(((cur.get("name") or {}).get("value")) or "")
    cur_href, cur_pw = _resolve_node_href_and_pw(node.backend_node_id, cur)
    if cur_pw:
        raise PermissionError("campo password/sensibile vietato")
    if cur_role != node.role or cur_name != node.name:
        raise RuntimeError("ruolo o nome elemento cambiato")
    if node.role == "link" and cur_href != node.href:
        raise RuntimeError(f"href del link cambiato da '{node.href}' a '{cur_href}'")


def _do_click(node: BrowserNode) -> str:
    _reverify_node(node)
    resolved = _cdp.call("DOM.resolveNode", {"backendNodeId": node.backend_node_id})
    obj_id = (resolved.get("object") or {}).get("objectId")
    if not obj_id:
        raise RuntimeError("impossibile risolvere elemento DOM")
    _cdp.call(
        "Runtime.callFunctionOn",
        {"objectId": obj_id, "functionDeclaration": "function(){ this.scrollIntoView({block:'center'}); this.click(); }"},
    )
    time.sleep(0.35)
    popup_url = _cdp.drain_extra_tabs()
    if popup_url:
        ok, res = _navigate_and_verify(popup_url)
        if not ok:
            return res
        return f"Cliccato {node.role} '{node.name}' e aperta pagina in tab attiva: {res}."
    final_url = _current_url()
    if final_url and final_url != "about:blank":
        ok_f, reason_f = security.is_url_dns_safe(final_url)
        if not ok_f:
            try:
                _cdp.call("Page.navigate", {"url": "about:blank"})
            except Exception:
                pass
            return f"Bloccato dopo click: {reason_f}."
    return f"Cliccato {node.role} '{node.name}' su {final_url}."


def _do_type(node: BrowserNode, testo: str, invio: bool) -> str:
    _reverify_node(node)
    resolved = _cdp.call("DOM.resolveNode", {"backendNodeId": node.backend_node_id})
    obj_id = (resolved.get("object") or {}).get("objectId")
    if not obj_id:
        raise RuntimeError("impossibile risolvere campo DOM")
    _cdp.call("DOM.focus", {"backendNodeId": node.backend_node_id})
    _cdp.call(
        "Runtime.callFunctionOn",
        {
            "objectId": obj_id,
            "functionDeclaration": (
                "function(val){ this.value = val; "
                "this.dispatchEvent(new Event('input', {bubbles:true})); "
                "this.dispatchEvent(new Event('change', {bubbles:true})); }"
            ),
            "arguments": [{"value": testo}],
        },
    )
    if invio:
        _cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "windowsVirtualKeyCode": 13})
        _cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "windowsVirtualKeyCode": 13})
    return f"Testo inserito in {node.role} '{node.name}'" + (" con Invio." if invio else ".")


def browser(azione, url="", domanda="", elemento=None, testo="", invio=False, direzione="giu"):
    """Tool LLM: browser isolato (profilo dedicato, 127.0.0.1, CDP + Fetch interception)."""
    az = str(azione or "").strip().lower()
    try:
        if az == "open":
            target = _normalize_open_url(url)
            if not target:
                return "Errore: specifica l'URL da aprire."
            ok_syn, reason_syn = security.is_url_syntax_safe(target)
            if not ok_syn:
                return f"Bloccato: {reason_syn}."
            if state.turno_tainted:
                from .tools import memoria_fatti
                locali = [*state.session_read_snippets, *memoria_fatti()]
                ok_out, reason_out = security.check_outbound_allowed(
                    target,
                    local_snippets=locali,
                    extra_secrets=config.SECRETS,
                    tainted=True,
                    max_chars=config.BROWSER_URL_MAX_CHARS,
                    check_cap=False,
                    precedenti=state.outbound_testi,
                )
                if not ok_out:
                    return f"Bloccato per sicurezza: {reason_out}."
                state.record_outbound(target, count=False)
                host = urllib.parse.urlsplit(target).hostname or target[:40]
                return _chiedi(
                    f"aprire nel browser isolato: {target}",
                    lambda: _navigate_and_verify(target)[1],
                    tool_name="browser",
                    args={"azione": "open", "url": target},
                    voice_summary=f"aprire una pagina su {host} ({len(target)} caratteri)",
                    ui_only=(len(target) > 200),
                )
            ok, res = _navigate_and_verify(target)
            return f"Aperta pagina {res}." if ok else res

        if az == "read":
            return _read_page(domanda=str(domanda or ""))

        if az in ("click", "type"):
            try:
                eid = int(elemento)
            except (TypeError, ValueError):
                return "Errore: specifica l'ID numerico dell'elemento restituito da browser('read')."
            node = _get_node(eid)
            if node is None:
                return f"Errore: elemento {eid} non trovato o scaduto. Riesegui browser('read')."
            if node.is_password:
                return "Bloccato: i campi password o sensibili (carta, IBAN, OTP, PIN) non sono accessibili."
            host = urllib.parse.urlsplit(node.page_url).hostname or node.page_url[:40]

            if az == "click":
                href_txt = f" ({node.href})" if (node.role == "link" and node.href) else ""
                summary = f"cliccare {node.role} '{node.name}'{href_txt} su {host}"
                return _chiedi(
                    summary,
                    lambda: _do_click(node),
                    tool_name="browser",
                    args={"azione": "click", "elemento": eid, "page_url": node.page_url, "href": node.href},
                )

            txt = str(testo if testo is not None else "")
            from .tools import memoria_fatti
            locali = [*state.session_read_snippets, *memoria_fatti()]
            ok_out, reason_out = security.check_outbound_allowed(
                txt,
                local_snippets=locali,
                extra_secrets=config.SECRETS,
                tainted=state.turno_tainted,
                max_chars=config.BROWSER_URL_MAX_CHARS,
                check_cap=False,
                precedenti=state.outbound_testi,
            )
            if not ok_out:
                return f"Bloccato per sicurezza: {reason_out}."
            if state.turno_tainted:
                state.record_outbound(txt, count=False)
            invio_flag = bool(invio)
            invio_txt = " e premere Invio" if invio_flag else ""
            literal = f"scrivere nel campo {node.role} '{node.name}' su {host}{invio_txt}: {txt}"
            voice = f"scrivere nel campo {node.role} '{node.name}' su {host}{invio_txt} ({len(txt)} caratteri)"
            return _chiedi(
                literal,
                lambda: _do_type(node, txt, invio_flag),
                tool_name="browser",
                args={"azione": "type", "elemento": eid, "testo": txt, "invio": invio_flag, "page_url": node.page_url},
                voice_summary=voice,
                ui_only=(len(txt) > 200),
            )

        if az == "scroll":
            if not _cdp.is_running():
                return "Errore: browser isolato non avviato."
            dy = -500 if str(direzione or "").strip().lower() == "su" else 500
            _cdp.call("Runtime.evaluate", {"expression": f"window.scrollBy(0, {dy})"})
            return "Scorso."

        if az == "close":
            return close_browser()

        return f"Errore: azione browser '{azione}' sconosciuta."
    except Exception as e:
        tools_logger.warning(f"[CDP] errore ({az}): {e}")
        return f"Errore browser: {e}"


SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "browser",
            "description": "Browser separato, senza account di Giacomo, che usi TU per compiti in piu' passi "
                           "dentro un sito: cercare con i moduli del sito, cliccare, compilare, scorrere. "
                           "Non per aprire un sito da mostrare a Giacomo (usa open_url) ne' per leggere "
                           "una pagina (usa leggi_pagina). "
                           "Azioni: 'open', 'read' (riassunto + ID numerici elementi), 'click', 'type', 'scroll', 'close'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "azione": {"type": "string", "enum": ["open", "read", "click", "type", "scroll", "close"]},
                    "url": {"type": "string", "description": "URL http/https per 'open'."},
                    "domanda": {"type": "string", "description": "Domanda opzionale per 'read'."},
                    "elemento": {"type": "integer", "description": "ID numerico da 'read' per 'click' o 'type'."},
                    "testo": {"type": "string", "description": "Testo da inserire per 'type'."},
                    "invio": {"type": "boolean", "description": "True per premere Invio dopo 'type'."},
                    "direzione": {"type": "string", "enum": ["giu", "su"]},
                },
                "required": ["azione"],
            },
        },
    }
]

STRUMENTI = {"browser": browser}
