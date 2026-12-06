"""Watcher locale di contesto Windows (0 token): fullscreen, microfono occupato
da altri processi e anomalie risorse sostenute."""
import asyncio
import ctypes
from ctypes import wintypes
import functools
import os
import re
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


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32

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
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
_user32.GetLastInputInfo.restype = wintypes.BOOL
_user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_user32.OpenInputDesktop.restype = ctypes.c_void_p
_user32.CloseDesktop.argtypes = [ctypes.c_void_p]
_user32.CloseDesktop.restype = wintypes.BOOL
_kernel32.GetTickCount.argtypes = []
_kernel32.GetTickCount.restype = wintypes.DWORD

_CONSENT_RE = re.compile(r"\bconsent\b")


def _finestra_attiva() -> tuple[int, str, str, bool]:
    """Restituisce (hwnd, proc_name, raw_title_in_ram, is_fullscreen)."""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return 0, "", "", False

    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc_name = ""
    if pid.value:
        try:
            proc_name = psutil.Process(pid.value).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            proc_name = ""

    raw_title = ""
    length = _user32.GetWindowTextLengthW(hwnd)
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        raw_title = buf.value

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

    return int(hwnd), proc_name, raw_title, is_fs


def _is_foreground_fullscreen() -> bool:
    """True se la finestra in primo piano (shell esclusa) copre tutto il monitor."""
    return _finestra_attiva()[3]


_default_is_foreground_fullscreen = _is_foreground_fullscreen


def _inattivo_secondi() -> float:
    """Secondi dall'ultimo input utente, sicuro sul wraparound 32-bit di GetTickCount."""
    lii = _LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not _user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    tick = int(_kernel32.GetTickCount())
    return float(((tick - int(lii.dwTime)) & 0xFFFFFFFF) / 1000.0)


def _schermo_bloccato(proc_name: str = "") -> bool:
    """True se la sessione Windows e' bloccata (chiude sempre l'handle OpenInputDesktop)."""
    if proc_name.lower() == "lockapp.exe":
        return True
    hdesk = _user32.OpenInputDesktop(0, False, 0x0001)
    if not hdesk:
        return True
    try:
        return False
    finally:
        _user32.CloseDesktop(hdesk)


def _pulisci_titolo(titolo: str) -> str:
    """Rimuove delimitatori e caratteri di controllo; limita a 60 caratteri."""
    pulito = "".join(
        " " if ord(c) < 32 or ord(c) == 127 or c in "[]{}<>" else c
        for c in (titolo or "")
    )
    return " ".join(pulito.split())[:60].strip()


def _titolo_privato(titolo: str) -> bool:
    """True se il titolo contiene indicatori sensibili/bancari/UAC."""
    low = (titolo or "").lower()
    if any(w in low for w in config.CONTEXT_PRIVATE_TITLE_WORDS):
        return True
    return bool(_CONSENT_RE.search(low))


def _sanitizza_finestra(proc_name: str, raw_title: str) -> tuple[str, str]:
    """Filtra app/titoli sensibili: i browser non espongono mai il titolo fuori da questa funzione."""
    proc_low = (proc_name or "").strip().lower()
    if proc_low in config.CONTEXT_PRIVATE_APPS or _titolo_privato(raw_title):
        return "[privata]", ""
    app = proc_low[:-4] if proc_low.endswith(".exe") else proc_low
    titolo = _pulisci_titolo(raw_title) if proc_low in config.CONTEXT_TITLE_APPS else ""
    return app, titolo


def _classifica_attivita(
    *,
    bloccato: bool,
    mic_in_use_by_others: bool,
    is_fullscreen: bool,
    proc_name: str,
    inattivo_s: float,
) -> str:
    if bloccato:
        return "bloccato"
    if mic_in_use_by_others:
        return "chiamata"
    proc_low = (proc_name or "").strip().lower()
    if is_fullscreen and proc_low not in config.CONTEXT_MEDIA_APPS:
        return "gioco"
    if proc_low in config.CONTEXT_MEDIA_APPS:
        return "media"
    if inattivo_s > config.CONTEXT_ABSENT_SECONDS:
        return "assente"
    return "lavoro"


def contesto_breve(pc: state.PCState | None = None) -> str:
    """Una riga sintetica (~15-30 token) per Gemini Live, mai esposta se non inizializzata."""
    pc = state.pc_state if pc is None else pc
    if not pc.app_attiva and pc.updated_at <= 0:
        return ""
    app_str = f"{pc.app_attiva} ({pc.titolo_attivo})" if pc.titolo_attivo else (pc.app_attiva or "n/d")
    parts = [f"app: {app_str}", f"attività: {pc.attivita}"]
    if pc.inattivo_s >= 60:
        parts.append(f"inattivo da {int(pc.inattivo_s // 60)} min")
    if pc.cpu_pct >= 80:
        parts.append(f"CPU {int(round(pc.cpu_pct))}%")
    return "[CONTESTO PC] " + " · ".join(parts)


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
    _hwnd, proc_name, raw_title, fs_win = _finestra_attiva()
    is_fs = (
        _is_foreground_fullscreen()
        if _is_foreground_fullscreen is not _default_is_foreground_fullscreen
        else fs_win
    )
    mic_others = _is_mic_in_use_by_others()
    inattivo = _inattivo_secondi()
    bloccato = _schermo_bloccato(proc_name)
    app_attiva, titolo_attivo = _sanitizza_finestra(proc_name, raw_title)
    attivita = _classifica_attivita(
        bloccato=bloccato,
        mic_in_use_by_others=mic_others,
        is_fullscreen=is_fs,
        proc_name=proc_name,
        inattivo_s=inattivo,
    )
    return state.PCState(
        is_fullscreen=is_fs,
        mic_in_use_by_others=mic_others,
        ram_pct=float(psutil.virtual_memory().percent),
        updated_at=time.monotonic(),
        cpu_pct=float(psutil.cpu_percent(interval=None)),
        app_attiva=app_attiva,
        titolo_attivo=titolo_attivo,
        inattivo_s=inattivo,
        attivita=attivita,
    )


class ContextWatcher:
    """Polla localmente il contesto del PC, transizioni e processi lunghi."""

    def __init__(self, bus, poll_seconds: float = config.CONTEXT_POLL_SECONDS):
        self.bus = bus
        self.poll_seconds = poll_seconds
        self._ram_high_since: float | None = None
        self._disk_low_since: float | None = None
        self._ram_alerted = False
        self._disk_alerted = False
        self._prev_pc: state.PCState | None = None
        self._max_inattivo_assenza = 0.0
        self._wer_dir = r"C:\ProgramData\Microsoft\Windows\WER\ReportArchive"
        self._wer_known: set[str] | None = None
        self._long_last_check = 0.0
        self._tracked_procs: dict[tuple[int, float], tuple[str, float]] = {}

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

    def _check_transitions(self, pc: state.PCState) -> list[str]:
        """Ritorna gli eventi di transizione emessi al cambio di stato."""
        prev = self._prev_pc
        self._prev_pc = pc
        if pc.attivita == "assente" or pc.inattivo_s > 0:
            if pc.inattivo_s >= config.CONTEXT_RETURN_MIN_ABSENT_SECONDS or pc.attivita == "assente":
                self._max_inattivo_assenza = max(self._max_inattivo_assenza, pc.inattivo_s)
        if prev is None:
            return []

        events: list[str] = []
        if prev.attivita == "bloccato" and pc.attivita != "bloccato":
            events.append("schermo_sbloccato")
            self._max_inattivo_assenza = 0.0
        elif pc.attivita not in ("assente", "bloccato") and pc.inattivo_s < 10.0:
            if self._max_inattivo_assenza >= config.CONTEXT_RETURN_MIN_ABSENT_SECONDS:
                events.append("utente_tornato")
            self._max_inattivo_assenza = 0.0

        if prev.is_fullscreen and not pc.is_fullscreen:
            events.append("fine_fullscreen")
        if prev.mic_in_use_by_others and not pc.mic_in_use_by_others:
            events.append("fine_chiamata")
        return events

    def _list_wer_reports(self) -> set[str]:
        """Elenca solo nomi cartella AppCrash_/AppHang_ in WER (mai legge Report.wer)."""
        try:
            entries = os.listdir(self._wer_dir)
        except OSError:
            return set()
        return {e for e in entries if e.startswith(("AppCrash_", "AppHang_"))}

    def _check_long_processes(self, now: float) -> list[tuple[str, str]]:
        """Controllo throttled (10 s) su processi lunghi in config.LONG_PROCESS_WATCH."""
        if (
            self._long_last_check > 0.0
            and (now - self._long_last_check) < config.LONG_PROCESS_POLL_SECONDS
        ):
            return []
        self._long_last_check = now
        if self._wer_known is None:
            self._wer_known = self._list_wer_reports()

        watch = {n.lower() for n in config.LONG_PROCESS_WATCH}
        correnti: dict[tuple[int, float], str] = {}
        try:
            for proc in psutil.process_iter(["pid", "name", "create_time"]):
                info = getattr(proc, "info", {}) or {}
                nome = str(info.get("name") or "").lower()
                if nome not in watch:
                    continue
                pid = info.get("pid")
                ct = info.get("create_time")
                if pid is not None and ct is not None:
                    correnti[(int(pid), float(ct))] = nome
        except Exception as e:
            logger.debug(f"[CONTEXT] scan processi lunghi fallito: {e}")
            return []

        for key, nome in correnti.items():
            if key not in self._tracked_procs:
                self._tracked_procs[key] = (nome, now)

        scomparsi = [k for k in list(self._tracked_procs) if k not in correnti]
        alerts: list[tuple[str, str]] = []
        if scomparsi:
            wer_ora = self._list_wer_reports()
            nuovi_wer = wer_ora - self._wer_known
            self._wer_known = wer_ora
            for key in scomparsi:
                nome, first_seen = self._tracked_procs.pop(key)
                dur = now - first_seen
                if dur < config.LONG_PROCESS_MIN_SECONDS:
                    continue
                stem = nome[:-4] if nome.endswith(".exe") else nome
                label = stem.capitalize()
                if any(stem in entry.lower() for entry in nuovi_wer):
                    msg = f"{label} si è chiuso, forse in modo anomalo."
                elif dur >= 90:
                    msg = f"{label} ha finito dopo {int(round(dur / 60))} minuti."
                else:
                    msg = f"{label} ha finito dopo {int(round(dur))} secondi."
                alerts.append((f"long_proc:{stem}:{key[0]}", msg))
        return alerts

    async def run(self, stop_event: asyncio.Event) -> None:
        logger.info("[DAEMON] ContextWatcher avviato")
        while not stop_event.is_set():
            try:
                pc = await asyncio.to_thread(snapshot_pc_state)
                state.pc_state = pc
                for kind in self._check_transitions(pc):
                    await self.bus.emit(
                        Priority.SYSTEM,
                        kind,
                        {},
                        source="context_watcher",
                    )
                for key, text in self._check_anomalies(pc, pc.updated_at):
                    await self.bus.emit(
                        Priority.PROACTIVE_INFO,
                        "proactive_notice",
                        {"text": text, "key": key},
                        source="context_watcher",
                    )
                for key, text in await asyncio.to_thread(self._check_long_processes, pc.updated_at):
                    await self.bus.emit(
                        Priority.PROACTIVE_URGENT,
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
