"""Watcher locale di contesto Windows (0 token): fullscreen, microfono occupato
da altri processi e anomalie risorse sostenute."""
import asyncio
import ctypes
from ctypes import wintypes
import functools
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


_user32 = ctypes.windll.user32

_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.MonitorFromWindow.restype = ctypes.c_void_p
_user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MONITORINFO)]
_user32.GetMonitorInfoW.restype = wintypes.BOOL


def _is_foreground_fullscreen() -> bool:
    """True se la finestra in primo piano (shell esclusa) copre tutto il monitor."""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return False

    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc_name = ""
    if pid.value:
        try:
            proc_name = psutil.Process(pid.value).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            proc_name = ""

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

    return is_fs


@functools.lru_cache(maxsize=1)
def _self_exe_paths() -> set[str]:
    paths = [sys.executable, os.path.realpath(sys.executable)]
    try:
        paths.append(psutil.Process().exe())
    except (psutil.Error, OSError):
        pass
    return {os.path.normcase(p) for p in paths if p}


def _is_self_mic_entry(subkey_name: str) -> bool:
    norm_entry = os.path.normcase(subkey_name.replace("#", os.sep))
    if norm_entry in _self_exe_paths():
        return True
    repo_root = os.path.normcase(os.path.dirname(os.path.realpath(config.BASE_DIR)))
    return repo_root in norm_entry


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


_wasapi = None  # interfacce COM costruite al primo uso


def _interfacce_wasapi():
    """Le poche interfacce Core Audio che servono, dichiarate con comtypes (gia' tra le dipendenze)."""
    global _wasapi
    if _wasapi is not None:
        return _wasapi
    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    P = ctypes.POINTER

    class IAudioSessionControl2(IUnknown):
        _iid_ = GUID("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetState", (["out"], P(ctypes.c_int), "s")),
            *[COMMETHOD([], HRESULT, n) for n in ("GetDisplayName", "SetDisplayName", "GetIconPath", "SetIconPath",
                                                  "GetGroupingParam", "SetGroupingParam",
                                                  "RegisterAudioSessionNotification",
                                                  "UnregisterAudioSessionNotification",
                                                  "GetSessionIdentifier", "GetSessionInstanceIdentifier")],
            COMMETHOD([], HRESULT, "GetProcessId", (["out"], P(wintypes.DWORD), "pid")),
        ]

    class IAudioSessionEnumerator(IUnknown):
        _iid_ = GUID("{E2F5BB11-0570-40CA-ACDD-3AA01277DEE8}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetCount", (["out"], P(ctypes.c_int), "n")),
            COMMETHOD([], HRESULT, "GetSession", (["in"], ctypes.c_int, "i"), (["out"], P(P(IUnknown)), "s")),
        ]

    class IAudioSessionManager2(IUnknown):
        _iid_ = GUID("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetAudioSessionControl"),
            COMMETHOD([], HRESULT, "GetSimpleAudioVolume"),
            COMMETHOD([], HRESULT, "GetSessionEnumerator", (["out"], P(P(IAudioSessionEnumerator)), "e")),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [
            COMMETHOD([], HRESULT, "Activate", (["in"], P(GUID), "iid"), (["in"], wintypes.DWORD, "ctx"),
                      (["in"], ctypes.c_void_p, "params"), (["out"], P(P(IAudioSessionManager2)), "out")),
        ]

    class IMMDeviceCollection(IUnknown):
        _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-CC5392387B5E}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetCount", (["out"], P(ctypes.c_uint), "n")),
            COMMETHOD([], HRESULT, "Item", (["in"], ctypes.c_uint, "i"), (["out"], P(P(IMMDevice)), "d")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], ctypes.c_int, "flow"),
                      (["in"], wintypes.DWORD, "mask"), (["out"], P(P(IMMDeviceCollection)), "c")),
        ]

    _wasapi = (comtypes, GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), IMMDeviceEnumerator,
               IAudioSessionManager2, IAudioSessionControl2)
    return _wasapi


def _microfono_attivo_altrove_wasapi() -> bool:
    """True se un altro processo ha una sessione di acquisizione attiva su un microfono qualsiasi.

    Il registro di Windows (sotto) su questo PC non annota l'uso del microfono, nemmeno
    quello di UNO: senza questo controllo una chiamata non attivava il silenzio."""
    comtypes, clsid, IEnum, IMgr2, ICtl2 = _interfacce_wasapi()
    comtypes.CoInitialize()
    try:
        enum = comtypes.CoCreateInstance(clsid, IEnum, comtypes.CLSCTX_ALL)
        dispositivi = enum.EnumAudioEndpoints(1, 1)  # eCapture, DEVICE_STATE_ACTIVE
        mio = os.getpid()
        for i in range(dispositivi.GetCount()):
            mgr = dispositivi.Item(i).Activate(ctypes.byref(IMgr2._iid_), comtypes.CLSCTX_ALL, None)
            sessioni = mgr.GetSessionEnumerator()
            for j in range(sessioni.GetCount()):
                ctl = sessioni.GetSession(j).QueryInterface(ICtl2)
                if ctl.GetState() == 1 and ctl.GetProcessId() not in (0, mio):  # AudioSessionStateActive
                    return True
        return False
    finally:
        comtypes.CoUninitialize()


def _is_mic_in_use_by_others() -> bool:
    try:
        if _microfono_attivo_altrove_wasapi():
            return True
    except Exception as e:
        logger.debug(f"[CONTEXT] controllo WASAPI microfono fallito: {e!r}")
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    return _check_mic_key(winreg.HKEY_CURRENT_USER, base)


def snapshot_pc_state() -> state.PCState:
    """Raccoglie uno snapshot locale sincrono dello stato del PC (0 token)."""
    return state.PCState(
        is_fullscreen=_is_foreground_fullscreen(),
        mic_in_use_by_others=_is_mic_in_use_by_others(),
        ram_pct=float(psutil.virtual_memory().percent),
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
