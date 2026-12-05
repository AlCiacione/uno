"""Controllo app desktop Windows via UI Automation su thread COM dedicato (uno-com-ui)."""
import concurrent.futures
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
import itertools
import os
import queue
import threading
import time

import psutil

from .. import config
from ..core import security, state
from ..logging_setup import tools_logger
from .file_e_python import _chiedi


def _leggi_appunti_win32() -> str:
    from .tools import _leggi_appunti_win32 as _read_clip

    return _read_clip()

_READ_BLACKLIST = frozenset({
    # Tutti i browser (quello isolato si pilota solo via CDP)
    "chrome", "msedge", "brave", "firefox", "opera", "vivaldi", "arc",
    # Password manager (da 013876e)
    "keepass", "keepassxc", "bitwarden", "1password", "dashlane", "lastpass", "enpass",
    # Terminali, console, UAC e finestre di sistema sensibili
    "cmd", "powershell", "pwsh", "windowsterminal", "conhost", "openconsole", "wsl",
    "regedit", "taskmgr", "systemsettings", "applicationframehost",
    "consent", "searchhost", "startmenuexperiencehost", "shellexperiencehost",
})

_ALLOWED_SHORTCUTS = frozenset({
    "ctrl+c", "ctrl+v", "ctrl+x", "ctrl+z", "ctrl+y", "ctrl+a", "ctrl+s", "ctrl+f",
    "enter", "tab", "shift+tab", "escape", "up", "down", "left", "right",
    "home", "end", "pageup", "pagedown",
})

_INTERACTIVE_ROLES = frozenset({
    "Button", "Edit", "MenuItem", "TabItem", "CheckBox",
    "RadioButton", "ComboBox", "ListItem", "Hyperlink",
})

_user32 = ctypes.windll.user32
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.GetWindowTextW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetClassNameW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsIconic.restype = wintypes.BOOL


def _norm_proc(name: str) -> str:
    return os.path.splitext((name or "").strip().lower())[0]


def _clean_text(text: str, max_len: int = 60) -> str:
    return " ".join(str(text or "").split())[:max_len]


def _get_foreground_hwnd() -> int:
    return int(_user32.GetForegroundWindow() or 0)


def _pid_finestra(hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    if hwnd:
        _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return int(pid.value)


def _finestra_ospitata(hwnd: int) -> int:
    """Le app moderne (Calcolatrice, ...) stanno dentro ApplicationFrameHost: il contenuto e' una
    CoreWindow di primo livello dell'app, con lo stesso titolo. Ritorna il suo handle, o 0."""
    host = _pid_finestra(hwnd)
    if not host or _norm_proc(_get_process_name(host)) != "applicationframehost":
        return 0
    # Solo le app in UI_WRITE_ALLOWLIST (la Calcolatrice): Posta, Foto e le altre restano dietro il contenitore vietato.
    titolo, trovate = _get_window_title(hwnd), []
    consentite = {p.strip().lower() for p in config.UI_WRITE_ALLOWLIST if str(p).strip()}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cerca(h, _l):
        h = int(h or 0)
        if _get_window_class(h) == "Windows.UI.Core.CoreWindow" and _get_window_title(h) == titolo                 and _pid_finestra(h) not in (0, host)                 and _norm_proc(_get_process_name(_pid_finestra(h))) in consentite:
            trovate.append(h)
            return False
        return True

    if titolo:
        _user32.EnumWindows(_cerca, 0)
    return trovate[0] if trovate else 0


def _radice_controlli(hwnd: int):
    """Da dove leggere i controlli: la CoreWindow dell'app moderna finche' e' separata; quando
    Windows la sposta dentro la cornice (app attiva) la CoreWindow risulta vuota e si usa la cornice."""
    import uiautomation as auto
    interna = _finestra_ospitata(hwnd)
    if interna:
        core = auto.ControlFromHandle(interna)
        try:
            if core.GetChildren():
                return core
        except Exception:
            pass
    return auto.ControlFromHandle(hwnd)


def _get_window_pid(hwnd: int) -> int:
    """PID della finestra; per le app moderne quello dell'app ospitata, cosi' blacklist e
    allowlist vedono la Calcolatrice e non il contenitore (che resta in blacklist)."""
    return _pid_finestra(_finestra_ospitata(hwnd) or hwnd)


def _get_window_title(hwnd: int) -> str:
    if not hwnd:
        return ""
    length = _user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
    return buf.value


def _get_window_class(hwnd: int) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(128)
    _user32.GetClassNameW(wintypes.HWND(hwnd), buf, 128)
    return buf.value


def _get_process_name(pid: int) -> str:
    if not pid:
        return ""
    try:
        return psutil.Process(pid).name()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return ""


def _focus_hwnd(hwnd: int) -> bool:
    if not hwnd:
        return False
    h = wintypes.HWND(hwnd)
    if _user32.IsIconic(h):
        _user32.ShowWindow(h, 9)  # SW_RESTORE
    return bool(_user32.SetForegroundWindow(h))


def _is_read_blocked(proc_name: str, pid: int, title: str = "", class_name: str = "") -> tuple[bool, str]:
    if pid and pid == os.getpid():
        return True, "finestra di UNO non accessibile"
    norm = _norm_proc(proc_name)
    if norm in _READ_BLACKLIST:
        return True, f"applicazione protetta in blacklist ({proc_name})"
    if norm == "explorer" and class_name == "#32770":
        low = (title or "").lower()
        if "esegui" in low or "run" in low:
            return True, "finestra Esegui bloccata"
    return False, ""


def _is_write_allowed(
    proc_name: str,
    pid: int,
    elem_pid: int | None = None,
    title: str = "",
    class_name: str = "",
) -> tuple[bool, str]:
    blocked, reason = _is_read_blocked(proc_name, pid, title=title, class_name=class_name)
    if blocked:
        return False, reason
    allow = {p.strip().lower() for p in config.UI_WRITE_ALLOWLIST if str(p).strip()}
    norm = _norm_proc(proc_name)
    if norm not in allow:
        return False, f"applicazione '{proc_name}' non abilitata alla scrittura (UI_WRITE_ALLOWLIST)"
    if elem_pid is not None:
        if elem_pid == os.getpid():
            return False, "elemento appartiene a UNO"
        elem_proc = _get_process_name(elem_pid)
        if _norm_proc(elem_proc) not in allow:
            return False, f"processo elemento '{elem_proc or elem_pid}' non abilitato alla scrittura"
    return True, ""


@dataclass
class UIElementSnapshot:
    eid: int
    hwnd: int
    pid: int
    elem_pid: int
    process: str
    window_title: str
    role: str
    name: str
    runtime_id: tuple
    is_password: bool
    supports_value: bool


class _COMWorker:
    """Thread COM dedicato (uno-com-ui) con CoInitialize/CoUninitialize e timeout sulle chiamate."""

    def __init__(self):
        self._lock = threading.Lock()
        self._q: queue.Queue | None = None
        self._thread: threading.Thread | None = None

    def _ensure_started(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            q = queue.Queue()
            self._q = q
            ready = threading.Event()

            def _loop():
                import comtypes

                comtypes.CoInitialize()
                ready.set()
                try:
                    while True:
                        item = q.get()
                        if item is None:
                            break
                        fn, fut = item
                        try:
                            res = fn()
                            if not fut.cancelled():
                                fut.set_result(res)
                        except BaseException as exc:
                            if not fut.cancelled():
                                fut.set_exception(exc)
                finally:
                    try:
                        comtypes.CoUninitialize()
                    except Exception:
                        pass

            self._thread = threading.Thread(target=_loop, daemon=True, name="uno-com-ui")
            self._thread.start()
            ready.wait(timeout=3.0)

    def submit(self, fn, timeout: float | None = None):
        self._ensure_started()
        assert self._q is not None
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._q.put((fn, fut))
        wait_s = float(timeout if timeout is not None else config.UI_COM_TIMEOUT_SECONDS)
        try:
            return fut.result(timeout=wait_s)
        except concurrent.futures.TimeoutError as exc:
            fut.cancel()
            raise TimeoutError(f"Timeout UI Automation ({wait_s:.1f}s)") from exc

    def shutdown(self) -> None:
        with self._lock:
            q = self._q
            t = self._thread
            self._q = None
            self._thread = None
        if q is not None:
            q.put(None)
        if t is not None and t.is_alive():
            t.join(timeout=2.0)


_com_worker = _COMWorker()
_id_counter = itertools.count(1)
_elements_lock = threading.Lock()
_elements: dict[int, UIElementSnapshot] = {}


def _save_snapshot(snap: UIElementSnapshot) -> None:
    with _elements_lock:
        _elements[snap.eid] = snap
        if len(_elements) > 300:
            oldest = sorted(_elements.keys())[:-200]
            for k in oldest:
                _elements.pop(k, None)


def _get_snapshot(eid: int) -> UIElementSnapshot | None:
    with _elements_lock:
        return _elements.get(eid)


def reset_for_tests() -> None:
    with _elements_lock:
        _elements.clear()
    _com_worker.shutdown()


def shutdown() -> None:
    _com_worker.shutdown()


def _ctrl_role(ctrl) -> str:
    raw = str(getattr(ctrl, "ControlTypeName", "") or "")
    return raw[:-7] if raw.endswith("Control") else raw


def _ctrl_runtime_id(ctrl) -> tuple:
    try:
        rid = ctrl.GetRuntimeId()
        return tuple(rid) if rid else ()
    except Exception:
        return ()


def _ctrl_is_password(ctrl) -> bool:
    try:
        return bool(getattr(ctrl, "IsPassword", False))
    except Exception:
        return False


def _ctrl_supports_value(ctrl) -> bool:
    try:
        import uiautomation as auto

        pat = ctrl.GetPattern(auto.PatternId.ValuePattern)
        return pat is not None
    except Exception:
        return bool(getattr(ctrl, "_supports_value", False))


def _resolve_target_window_com(finestra: str = ""):
    import uiautomation as auto

    target_q = (finestra or "").strip().lower()
    if not target_q:
        hwnd = _get_foreground_hwnd()
        if not hwnd:
            raise RuntimeError("nessuna finestra attiva")
        return _radice_controlli(hwnd), hwnd

    root = auto.GetRootControl()
    for child in root.GetChildren():
        name = str(getattr(child, "Name", "") or "")
        if target_q in name.lower():
            hwnd = int(getattr(child, "NativeWindowHandle", 0) or 0)
            return (_radice_controlli(hwnd) if _finestra_ospitata(hwnd) else child), hwnd
    raise RuntimeError(f"finestra '{finestra}' non trovata")


def _walk_controls_com(win, hwnd: int, pid: int, proc_name: str, win_title: str, query: str = "") -> list[UIElementSnapshot]:
    q_low = (query or "").strip().lower()
    snaps: list[UIElementSnapshot] = []
    stack = [(win, 0)]
    while stack and len(snaps) < config.UI_MAX_NODES:
        ctrl, depth = stack.pop(0)
        if depth > config.UI_MAX_DEPTH:
            continue
        try:
            children = ctrl.GetChildren()
        except Exception:
            children = []
        for ch in children:
            if depth + 1 <= config.UI_MAX_DEPTH:
                stack.append((ch, depth + 1))
            role = _ctrl_role(ch)
            if role not in _INTERACTIVE_ROLES:
                continue
            try:
                if getattr(ch, "IsOffscreen", False):
                    continue
            except Exception:
                pass
            name = _clean_text(getattr(ch, "Name", "") or "")
            if not name:
                continue
            if q_low and q_low not in name.lower() and q_low not in role.lower():
                continue
            elem_pid = int(getattr(ch, "ProcessId", 0) or pid)
            snap = UIElementSnapshot(
                eid=next(_id_counter),
                hwnd=hwnd,
                pid=pid,
                elem_pid=elem_pid,
                process=proc_name,
                window_title=win_title,
                role=role,
                name=name,
                runtime_id=_ctrl_runtime_id(ch),
                is_password=_ctrl_is_password(ch),
                supports_value=_ctrl_supports_value(ch),
            )
            _save_snapshot(snap)
            snaps.append(snap)
            if len(snaps) >= config.UI_MAX_NODES:
                break
    return snaps


def _inspect_com(finestra: str, query: str) -> str:
    win, hwnd = _resolve_target_window_com(finestra)
    pid = _get_window_pid(hwnd) or int(getattr(win, "ProcessId", 0) or 0)
    proc_name = _get_process_name(pid)
    title = _clean_text(_get_window_title(hwnd) or getattr(win, "Name", ""), 80)
    cls = _get_window_class(hwnd)
    blocked, reason = _is_read_blocked(proc_name, pid, title=title, class_name=cls)
    if blocked:
        return f"Bloccato: {reason}."
    snaps = _walk_controls_com(win, hwnd, pid, proc_name, title, query=query)
    if not snaps:
        return security.frame_untrusted(
            "UI_CONTROL",
            f"Finestra: {title} ({proc_name}) — nessun controllo interattivo trovato.",
            limite=config.BROWSER_READ_MAX_CHARS,
            taint=False,
        )
    lines = [
        f"[{s.eid}] {s.role} \"{s.name}\""
        + (" [PASSWORD]" if s.is_password else "")
        for s in snaps
    ]
    return security.frame_untrusted(
        "UI_CONTROL",
        f"Finestra: {title} ({proc_name})\n" + "\n".join(lines),
        limite=config.BROWSER_READ_MAX_CHARS,
        taint=False,
    )


def _focus_com(finestra: str) -> str:
    win, hwnd = _resolve_target_window_com(finestra)
    pid = _get_window_pid(hwnd) or int(getattr(win, "ProcessId", 0) or 0)
    proc_name = _get_process_name(pid)
    title = _clean_text(_get_window_title(hwnd) or getattr(win, "Name", ""), 80)
    cls = _get_window_class(hwnd)
    blocked, reason = _is_read_blocked(proc_name, pid, title=title, class_name=cls)
    if blocked:
        return f"Bloccato: {reason}."
    if not _focus_hwnd(hwnd):
        return f"Errore: impossibile portare in primo piano '{title}'."
    return f"Finestra '{title}' in primo piano."


def _find_matching_control_com(win, snap: UIElementSnapshot):
    stack = [(win, 0)]
    while stack:
        ctrl, depth = stack.pop(0)
        if depth > config.UI_MAX_DEPTH:
            continue
        if snap.runtime_id and _ctrl_runtime_id(ctrl) == snap.runtime_id:
            return ctrl
        if (
            _ctrl_role(ctrl) == snap.role
            and _clean_text(getattr(ctrl, "Name", "") or "") == snap.name
            and int(getattr(ctrl, "ProcessId", 0) or snap.pid) == snap.elem_pid
        ):
            return ctrl
        try:
            for ch in ctrl.GetChildren():
                stack.append((ch, depth + 1))
        except Exception:
            pass
    return None


def _reverify_window_and_find_com(snap: UIElementSnapshot):
    import uiautomation as auto

    if not _focus_hwnd(snap.hwnd):
        raise RuntimeError("impossibile riportare il focus sulla finestra bersaglio")
    time.sleep(0.05)
    fg_hwnd = _get_foreground_hwnd()
    if fg_hwnd != snap.hwnd:
        raise RuntimeError("finestra in primo piano cambiata")
    fg_pid = _get_window_pid(fg_hwnd)
    fg_proc = _get_process_name(fg_pid)
    fg_title = _clean_text(_get_window_title(fg_hwnd), 80)
    fg_cls = _get_window_class(fg_hwnd)
    if fg_pid != snap.pid:
        raise RuntimeError("PID finestra cambiato")
    ok, reason = _is_write_allowed(fg_proc, fg_pid, elem_pid=snap.elem_pid, title=fg_title, class_name=fg_cls)
    if not ok:
        raise PermissionError(reason)
    win = _radice_controlli(fg_hwnd)
    ctrl = _find_matching_control_com(win, snap)
    if ctrl is None:
        raise RuntimeError("elemento non piu' presente o cambiato")
    if _ctrl_is_password(ctrl):
        raise PermissionError("campo password vietato")
    if _ctrl_role(ctrl) != snap.role or _clean_text(getattr(ctrl, "Name", "") or "") != snap.name:
        raise RuntimeError("ruolo o nome elemento cambiato")
    elem_pid = int(getattr(ctrl, "ProcessId", 0) or fg_pid)
    ok_elem, reason_elem = _is_write_allowed(fg_proc, fg_pid, elem_pid=elem_pid, title=fg_title, class_name=fg_cls)
    if not ok_elem:
        raise PermissionError(reason_elem)
    return ctrl


def _execute_click_com(snap: UIElementSnapshot) -> str:
    import uiautomation as auto

    ctrl = _reverify_window_and_find_com(snap)
    pat = ctrl.GetPattern(auto.PatternId.InvokePattern)
    if pat is not None:
        pat.Invoke()
    else:
        ctrl.Click(simulateMove=False)
    return f"Cliccato {snap.role} '{snap.name}' in '{snap.window_title}'."


def _execute_type_com(snap: UIElementSnapshot, testo: str) -> str:
    import uiautomation as auto

    ctrl = _reverify_window_and_find_com(snap)
    pat = ctrl.GetPattern(auto.PatternId.ValuePattern)
    if pat is None:
        return f"Bloccato: {snap.role} '{snap.name}' non supporta ValuePattern."
    pat.SetValue(testo)
    return f"Contenuto impostato su {snap.role} '{snap.name}' in '{snap.window_title}'."


def _send_pynput_shortcut(combo: str) -> None:
    from pynput.keyboard import Controller, Key

    kb = Controller()
    specials = {
        "ctrl": Key.ctrl, "shift": Key.shift, "enter": Key.enter, "tab": Key.tab,
        "escape": Key.esc, "up": Key.up, "down": Key.down, "left": Key.left,
        "right": Key.right, "home": Key.home, "end": Key.end,
        "pageup": Key.page_up, "pagedown": Key.page_down,
    }
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    mods = [specials[p] for p in parts[:-1]]
    last = specials.get(parts[-1], parts[-1])
    for m in mods:
        kb.press(m)
    try:
        kb.press(last)
        kb.release(last)
    finally:
        for m in reversed(mods):
            kb.release(m)


def _execute_shortcut_checked(hwnd: int, pid: int, proc: str, title: str, combo: str, clip_hash: str | None) -> str:
    if clip_hash is not None:
        cur_clip = _leggi_appunti_win32()
        cur_hash = hashlib.sha256(cur_clip.encode("utf-8")).hexdigest()
        if cur_hash != clip_hash:
            return "Operazione annullata: gli appunti sono cambiati dopo la richiesta di conferma."
    if not _focus_hwnd(hwnd):
        return f"Errore: impossibile riportare il focus su '{title}'."
    time.sleep(0.05)
    fg_hwnd = _get_foreground_hwnd()
    fg_pid = _get_window_pid(fg_hwnd)
    fg_proc = _get_process_name(fg_pid)
    fg_title = _clean_text(_get_window_title(fg_hwnd), 80)
    fg_cls = _get_window_class(fg_hwnd)
    if fg_hwnd != hwnd or fg_pid != pid:
        return "Operazione annullata: la finestra in primo piano e' cambiata."
    ok, reason = _is_write_allowed(fg_proc, fg_pid, title=fg_title, class_name=fg_cls)
    if not ok:
        return f"Bloccato: {reason}"
    _send_pynput_shortcut(combo)
    return f"Scorciatoia '{combo}' inviata a '{title}'."


def _resolve_shortcut_target_com(finestra: str) -> tuple[int, int, str, str]:
    win, hwnd = _resolve_target_window_com(finestra)
    pid = _get_window_pid(hwnd) or int(getattr(win, "ProcessId", 0) or 0)
    proc = _get_process_name(pid)
    title = _clean_text(_get_window_title(hwnd) or getattr(win, "Name", ""), 80)
    cls = _get_window_class(hwnd)
    return hwnd, pid, proc, title, cls


def ui_control(azione, finestra="", query="", elemento=None, testo="", combinazione=""):
    """Tool LLM: ispezione selettiva e interazione protetta su finestre Windows via UI Automation."""
    az = str(azione or "").strip().lower()
    try:
        if az in ("inspect_window", "find_elements"):
            res = _com_worker.submit(lambda: _inspect_com(finestra, query if az == "find_elements" else ""))
            if res.startswith("[UI_CONTROL"):
                state.mark_tainted("ui_control")
            return res

        if az == "focus":
            return _com_worker.submit(lambda: _focus_com(finestra))

        if az in ("click", "type_text"):
            try:
                eid = int(elemento)
            except (TypeError, ValueError):
                return "Errore: specifica l'ID numerico dell'elemento da inspect_window/find_elements."
            snap = _get_snapshot(eid)
            if snap is None:
                return f"Errore: elemento {eid} non trovato o scaduto. Riesegui inspect_window."
            if snap.is_password:
                return "Bloccato: i campi password non sono accessibili."
            ok, reason = _is_write_allowed(snap.process, snap.pid, elem_pid=snap.elem_pid, title=snap.window_title)
            if not ok:
                return f"Bloccato: {reason}."

            if az == "click":
                summary = f"cliccare {snap.role} '{snap.name}' nella finestra '{snap.window_title}'"
                return _chiedi(
                    summary,
                    lambda: _com_worker.submit(lambda: _execute_click_com(snap)),
                    tool_name="ui_control",
                    args={"azione": "click", "elemento": eid, "hwnd": snap.hwnd, "name": snap.name},
                )

            txt = str(testo if testo is not None else "")
            if any(ord(c) < 32 or ord(c) == 127 for c in txt):
                return "Bloccato: caratteri di controllo (a capo, tab, ecc.) non consentiti in type_text."
            if not snap.supports_value:
                return f"Bloccato: {snap.role} '{snap.name}' non supporta ValuePattern (niente fallback SendKeys)."
            literal = f"sostituire il contenuto di {snap.role} '{snap.name}' nella finestra '{snap.window_title}' con: {txt}"
            voice = f"sostituire il contenuto di {snap.role} '{snap.name}' nella finestra '{snap.window_title}' ({len(txt)} caratteri)"
            return _chiedi(
                literal,
                lambda: _com_worker.submit(lambda: _execute_type_com(snap, txt)),
                tool_name="ui_control",
                args={"azione": "type_text", "elemento": eid, "hwnd": snap.hwnd, "testo": txt},
                voice_summary=voice,
                ui_only=(len(txt) > 200),
            )

        if az == "shortcut":
            combo = str(combinazione or "").strip().lower()
            if combo not in _ALLOWED_SHORTCUTS:
                return f"Bloccato: scorciatoia '{combo}' non in allowlist."
            hwnd, pid, proc, title, cls = _com_worker.submit(lambda: _resolve_shortcut_target_com(finestra))
            ok, reason = _is_write_allowed(proc, pid, title=title, class_name=cls)
            if not ok:
                return f"Bloccato: {reason}."
            clip_hash = None
            if combo == "ctrl+v":
                try:
                    clip = _leggi_appunti_win32()
                except Exception as e:
                    return f"Errore lettura appunti per ctrl+v: {e}"
                clip_hash = hashlib.sha256(clip.encode("utf-8")).hexdigest()
                literal = f"incollare gli appunti (ctrl+v) nella finestra '{title}':\n{clip}"
                voice = f"incollare gli appunti (ctrl+v) nella finestra '{title}'"
            else:
                literal = f"inviare scorciatoia '{combo}' nella finestra '{title}'"
                voice = literal
            return _chiedi(
                literal,
                lambda: _execute_shortcut_checked(hwnd, pid, proc, title, combo, clip_hash),
                tool_name="ui_control",
                args={"azione": "shortcut", "combinazione": combo, "hwnd": hwnd, "clip_hash": clip_hash or ""},
                voice_summary=voice,
            )

        return f"Errore: azione ui_control '{azione}' sconosciuta."
    except Exception as e:
        tools_logger.warning(f"[UI_CONTROL] errore ({az}): {e}")
        return f"Errore ui_control: {e}"


SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "ui_control",
            "description": "Controlla app desktop Windows consentite via UI Automation. Prima leggi con "
                           "'inspect_window' o 'find_elements' per ottenere gli ID numerici, poi usa "
                           "'focus', 'click', 'type_text' o 'shortcut'. Non funziona su browser o terminali.",
            "parameters": {
                "type": "object",
                "properties": {
                    "azione": {
                        "type": "string",
                        "enum": ["inspect_window", "find_elements", "focus", "click", "type_text", "shortcut"],
                    },
                    "finestra": {"type": "string", "description": "Titolo parziale finestra (opzionale)."},
                    "query": {"type": "string", "description": "Filtro nome/ruolo per find_elements."},
                    "elemento": {"type": "integer", "description": "ID numerico restituito da inspect_window/find_elements."},
                    "testo": {"type": "string", "description": "Testo singolo (senza a capo) per type_text."},
                    "combinazione": {"type": "string", "description": "Scorciatoia consentita (es. ctrl+s, enter)."},
                },
                "required": ["azione"],
            },
        },
    }
]

STRUMENTI = {"ui_control": ui_control}
