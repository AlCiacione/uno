"""Watcher locale di contesto Windows (0 token): finestra attiva, fullscreen,
microfono occupato da altri processi, idle utente e anomalie risorse sostenute."""
import asyncio
import ctypes
from ctypes import wintypes
import os
import shutil
import sys
import time
import winreg

import psutil

from .. import config
from ..core import state
from ..core.events import Priority
from ..logging_setup import logger

_SENSITIVE_PROCESSES = {
    "keepass", "keepassxc", "bitwarden", "1password",
    "dashlane", "lastpass", "enpass",
}
_PRIVATE_KEYWORDS = ("inprivate", "incognito", "navigazione in incognito", "private browsing")
_SHELL_PROCESSES = {"explorer.exe", "progman", "workerw", "shellexperiencehost.exe"}


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32

_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.MonitorFromWindow.restype = ctypes.c_void_p
_user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MONITORINFO)]
_user32.GetMonitorInfoW.restype = wintypes.BOOL
_user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
_user32.GetLastInputInfo.restype = wintypes.BOOL
_kernel32.GetTickCount64.argtypes = []
_kernel32.GetTickCount64.restype = ctypes.c_uint64


def sanitize_window_title(title: str, process_name: str = "") -> str:
    """Maschera in RAM titoli di password manager o finestre private."""
    proc_base = os.path.splitext((process_name or "").strip().lower())[0]
    if proc_base in _SENSITIVE_PROCESSES:
        return "[privato]"
    clean = " ".join((title or "").split())
    low = clean.lower()
    if any(kw in low for kw in _PRIVATE_KEYWORDS):
        return "[privato]"
    return clean[:120]


def _get_foreground_info() -> tuple[str, str, bool]:
    """Ritorna (process_name, sanitized_title, is_fullscreen)."""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return "", "", False

    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc_name = ""
    if pid.value:
        try:
            proc_name = psutil.Process(pid.value).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            proc_name = ""

    length = _user32.GetWindowTextLengthW(hwnd)
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
    safe_title = sanitize_window_title(title, proc_name)

    is_fs = False
    if proc_name.lower() not in _SHELL_PROCESSES:
        wrect = _RECT()
        if _user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
            mon = _user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
            if mon:
                mi = _MONITORINFO()
                mi.cbSize = ctypes.sizeof(_MONITORINFO)
                if _user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                    mr = mi.rcMonitor
                    if (
                        wrect.left <= mr.left
                        and wrect.top <= mr.top
                        and wrect.right >= mr.right
                        and wrect.bottom >= mr.bottom
                    ):
                        is_fs = True

    return proc_name, safe_title, is_fs


def _get_idle_seconds() -> float:
    lii = _LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not _user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    tick = _kernel32.GetTickCount64()
    elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
    return max(0.0, elapsed_ms / 1000.0)


def _is_self_mic_entry(subkey_name: str) -> bool:
    norm_entry = os.path.normcase(subkey_name.replace("#", os.sep))
    self_exe = os.path.normcase(os.path.realpath(sys.executable))
    if norm_entry == self_exe:
        return True
    base_dir = os.path.normcase(os.path.realpath(config.BASE_DIR))
    return base_dir in norm_entry


def _check_mic_key(root_key, sub_path: str) -> bool:
    try:
        with winreg.OpenKey(root_key, sub_path) as key:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(key, i)
                except OSError:
                    break
                i += 1
                if name == "NonPackaged":
                    if _check_mic_key(root_key, f"{sub_path}\\NonPackaged"):
                        return True
                    continue
                if _is_self_mic_entry(name):
                    continue
                try:
                    with winreg.OpenKey(key, name) as app_key:
                        start, _ = winreg.QueryValueEx(app_key, "LastUsedTimeStart")
                        stop, _ = winreg.QueryValueEx(app_key, "LastUsedTimeStop")
                        if int(start) > 0 and int(stop) == 0:
                            return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def _is_mic_in_use_by_others() -> bool:
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    return _check_mic_key(winreg.HKEY_CURRENT_USER, base)


def snapshot_pc_state() -> state.PCState:
    """Raccoglie uno snapshot locale sincrono dello stato del PC (0 token)."""
    proc, title, is_fs = _get_foreground_info()
    ram_pct = float(psutil.virtual_memory().percent)
    cpu_pct = float(psutil.cpu_percent(interval=None))
    idle_s = _get_idle_seconds()
    mic_others = _is_mic_in_use_by_others()
    return state.PCState(
        active_window_title=title,
        active_process=proc,
        is_fullscreen=is_fs,
        mic_in_use_by_others=mic_others,
        cpu_pct=cpu_pct,
        ram_pct=ram_pct,
        idle_seconds=idle_s,
        updated_at=time.monotonic(),
    )


class ContextWatcher:
    """Polla localmente il contesto del PC e segnala anomalie sostenute."""

    def __init__(self, bus, poll_seconds: float = config.CONTEXT_POLL_SECONDS):
        self.bus = bus
        self.poll_seconds = poll_seconds
        self._ram_high_since: float | None = None
        self._disk_low_since: float | None = None
        self._ram_alerted = False
        self._disk_alerted = False

    def _check_anomalies(self, pc: state.PCState, now: float) -> list[tuple[str, str]]:
        alerts: list[tuple[str, str]] = []
        if pc.ram_pct > 92.0:
            if self._ram_high_since is None:
                self._ram_high_since = now
            elif not self._ram_alerted and (now - self._ram_high_since) >= 60.0:
                self._ram_alerted = True
                alerts.append(("sys_ram_high", f"Attenzione: la RAM è sopra il {pc.ram_pct:.0f}% da oltre un minuto."))
        else:
            self._ram_high_since = None
            self._ram_alerted = False

        try:
            root_drive = os.path.splitdrive(config.BASE_DIR)[0] + os.sep
            free_gb = shutil.disk_usage(root_drive).free / (1024 ** 3)
        except OSError:
            free_gb = 100.0

        if free_gb < 5.0:
            if self._disk_low_since is None:
                self._disk_low_since = now
            elif not self._disk_alerted and (now - self._disk_low_since) >= 60.0:
                self._disk_alerted = True
                alerts.append(("sys_disk_low", f"Spazio su disco quasi esaurito: restano {free_gb:.1f} gigabyte."))
        else:
            self._disk_low_since = None
            self._disk_alerted = False

        return alerts

    async def run(self, stop_event: asyncio.Event) -> None:
        logger.info("[DAEMON] ContextWatcher avviato")
        psutil.cpu_percent(interval=None)
        while not stop_event.is_set():
            try:
                pc = await asyncio.to_thread(snapshot_pc_state)
                state.pc_state = pc
                for key, text in self._check_anomalies(pc, pc.updated_at):
                    await self.bus.emit(
                        Priority.PROACTIVE_INFO,
                        "proactive_notice",
                        {"text": text, "key": key},
                        source="context_watcher",
                    )
            except Exception as e:
                logger.debug(f"[DAEMON] ContextWatcher errore: {e}")

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.poll_seconds)
            except asyncio.TimeoutError:
                pass
