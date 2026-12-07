"""Finestre Win32 layered (UpdateLayeredWindow) per overlay antialiasati nel thread Tk."""
import ctypes
from ctypes import wintypes
import numpy as np

from ..logging_setup import logger

# DLL isolate per non toccare argtypes/restype su ctypes.windll condivisi (uno/win32.py, pystray).
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
HWND = wintypes.HWND
HDC = wintypes.HDC
HBITMAP = wintypes.HBITMAP
HINSTANCE = wintypes.HINSTANCE
HGDIOBJ = wintypes.HANDLE

_WS_POPUP = 0x80000000
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000

_SW_HIDE = 0
_SW_SHOWNOACTIVATE = 4
_HWND_TOPMOST = ctypes.c_void_p(-1)
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010

_ULW_ALPHA = 0x00000002
_AC_SRC_OVER = 0x00
_AC_SRC_ALPHA = 0x01
_DIB_RGB_COLORS = 0
_BI_RGB = 0
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_MONITOR_DEFAULTTOPRIMARY = 1
_GR_GDIOBJECTS = 0
_ERROR_CLASS_ALREADY_EXISTS = 1410

_CLASS_NAME = "UNO_Overlay_Win32"


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


_WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, wintypes.UINT, WPARAM, LPARAM)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", HINSTANCE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


_kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetModuleHandleW.restype = HINSTANCE
_kernel32.GetCurrentProcess.argtypes = []
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE

_user32.DefWindowProcW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
_user32.DefWindowProcW.restype = LRESULT
_user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
_user32.RegisterClassW.restype = wintypes.ATOM
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    HWND, wintypes.HMENU, HINSTANCE, ctypes.c_void_p,
]
_user32.CreateWindowExW.restype = HWND
_user32.DestroyWindow.argtypes = [HWND]
_user32.DestroyWindow.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL
_user32.SetWindowPos.argtypes = [HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
_user32.SetWindowPos.restype = wintypes.BOOL
_user32.SetWindowDisplayAffinity.argtypes = [HWND, wintypes.DWORD]
_user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
_user32.UpdateLayeredWindow.argtypes = [
    HWND, HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
    HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
    ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
]
_user32.UpdateLayeredWindow.restype = wintypes.BOOL
_user32.GetDC.argtypes = [HWND]
_user32.GetDC.restype = HDC
_user32.ReleaseDC.argtypes = [HWND, HDC]
_user32.ReleaseDC.restype = ctypes.c_int
_user32.GetDpiForWindow.argtypes = [HWND]
_user32.GetDpiForWindow.restype = wintypes.UINT
_user32.GetDpiForSystem.argtypes = []
_user32.GetDpiForSystem.restype = wintypes.UINT
_user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
_user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
_user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
_user32.MonitorFromPoint.restype = wintypes.HMONITOR
_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
_user32.GetMonitorInfoW.restype = wintypes.BOOL
_user32.GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_user32.GetGuiResources.restype = wintypes.DWORD

_gdi32.CreateCompatibleDC.argtypes = [HDC]
_gdi32.CreateCompatibleDC.restype = HDC
_gdi32.DeleteDC.argtypes = [HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL
_gdi32.CreateDIBSection.argtypes = [
    HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
_gdi32.CreateDIBSection.restype = HBITMAP
_gdi32.SelectObject.argtypes = [HDC, HGDIOBJ]
_gdi32.SelectObject.restype = HGDIOBJ
_gdi32.DeleteObject.argtypes = [HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL


def _wndproc(hwnd, msg, wparam, lparam):
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


# Riferimento tenuto a livello di modulo: se il GC lo libera, crash nativo al primo messaggio.
_WNDPROC_REF = _WNDPROC(_wndproc)
_classe_registrata = False


def _registra_classe() -> HINSTANCE:
    global _classe_registrata
    hinst = _kernel32.GetModuleHandleW(None)
    if _classe_registrata:
        return hinst
    wc = _WNDCLASSW()
    wc.lpfnWndProc = _WNDPROC_REF
    wc.hInstance = hinst
    wc.lpszClassName = _CLASS_NAME
    if not _user32.RegisterClassW(ctypes.byref(wc)):
        err = ctypes.get_last_error()
        if err != _ERROR_CLASS_ALREADY_EXISTS:
            raise ctypes.WinError(err)
    _classe_registrata = True
    return hinst


def abilita_dpi_awareness() -> None:
    """Abilita DPI awareness Per-Monitor v2 prima della creazione di finestre Tk/Win32."""
    try:
        if _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def scala_dpi(hwnd: int = 0) -> float:
    """Ritorna il fattore di scala DPI (1.0 = 96 DPI) per la finestra o il sistema."""
    try:
        dpi = int(_user32.GetDpiForWindow(hwnd)) if hwnd else int(_user32.GetDpiForSystem())
        if dpi > 0:
            return dpi / 96.0
    except Exception:
        pass
    return 1.0


def area_monitor_principale() -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Ritorna ((left, top, right, bottom) monitor, (left, top, right, bottom) workarea)."""
    mon = _user32.MonitorFromPoint(wintypes.POINT(0, 0), _MONITOR_DEFAULTTOPRIMARY)
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if not _user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        raise ctypes.WinError(ctypes.get_last_error())
    m, w = mi.rcMonitor, mi.rcWork
    return (m.left, m.top, m.right, m.bottom), (w.left, w.top, w.right, w.bottom)


def conta_oggetti_gdi() -> int:
    """Ritorna il numero corrente di oggetti GDI del processo (verifica leak)."""
    return int(_user32.GetGuiResources(_kernel32.GetCurrentProcess(), _GR_GDIOBJECTS))


def rgba_a_bgra_premoltiplicato(rgba: np.ndarray) -> np.ndarray:
    """Converte un array uint8 RGBA (h, w, 4) in BGRA premoltiplicato contiguo."""
    arr = np.asarray(rgba, dtype=np.uint8)
    if arr.ndim != 3 or arr.shape[2] != 4:
        raise ValueError(f"Atteso array RGBA (h, w, 4), ricevuto {arr.shape}")
    out = np.empty_like(arr)
    a = arr[:, :, 3].astype(np.uint16)
    out[:, :, 0] = ((arr[:, :, 2].astype(np.uint16) * a + 127) // 255).astype(np.uint8)
    out[:, :, 1] = ((arr[:, :, 1].astype(np.uint16) * a + 127) // 255).astype(np.uint8)
    out[:, :, 2] = ((arr[:, :, 0].astype(np.uint16) * a + 127) // 255).astype(np.uint8)
    out[:, :, 3] = arr[:, :, 3]
    return np.ascontiguousarray(out)


class Overlay:
    """Finestra Win32 layered trasparente ai clic, topmost, senza focus."""

    def __init__(self) -> None:
        hinst = _registra_classe()
        ex_style = _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
        self.hwnd = _user32.CreateWindowExW(
            ex_style, _CLASS_NAME, "", _WS_POPUP,
            0, 0, 1, 1, None, None, hinst, None,
        )
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self._hdc_mem = None
        self._hbmp = None
        self._old_bmp = None
        self._bits = None
        self._size = (0, 0)
        self._visibile = False

    def _libera_dib(self) -> None:
        if self._hdc_mem:
            if self._old_bmp:
                _gdi32.SelectObject(self._hdc_mem, self._old_bmp)
            if self._hbmp:
                _gdi32.DeleteObject(self._hbmp)
            _gdi32.DeleteDC(self._hdc_mem)
        self._hdc_mem = None
        self._hbmp = None
        self._old_bmp = None
        self._bits = None
        self._size = (0, 0)

    def _alloca_dib(self, w: int, h: int) -> None:
        self._libera_dib()
        hdc_mem = _gdi32.CreateCompatibleDC(None)
        if not hdc_mem:
            raise ctypes.WinError(ctypes.get_last_error())
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # negativo = top-down (stesso ordine di numpy)
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = _BI_RGB
        bits = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), _DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            _gdi32.DeleteDC(hdc_mem)
            raise ctypes.WinError(ctypes.get_last_error())
        old_bmp = _gdi32.SelectObject(hdc_mem, hbmp)
        self._hdc_mem = hdc_mem
        self._hbmp = hbmp
        self._old_bmp = old_bmp
        self._bits = bits.value
        self._size = (w, h)

    def mostra(self, immagine_bgra: np.ndarray, x: int, y: int) -> None:
        """Aggiorna la finestra con pixel BGRA premoltiplicati (h, w, 4) alle coordinate (x, y)."""
        if not self.hwnd:
            return
        arr = np.ascontiguousarray(immagine_bgra, dtype=np.uint8)
        if arr.ndim != 3 or arr.shape[2] != 4:
            raise ValueError(f"Atteso array BGRA (h, w, 4), ricevuto {arr.shape}")
        h, w = int(arr.shape[0]), int(arr.shape[1])
        if w <= 0 or h <= 0:
            return
        if (w, h) != self._size:
            self._alloca_dib(w, h)
        ctypes.memmove(self._bits, arr.ctypes.data, arr.nbytes)
        pt_dst = wintypes.POINT(int(x), int(y))
        sz = wintypes.SIZE(w, h)
        pt_src = wintypes.POINT(0, 0)
        blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, 255, _AC_SRC_ALPHA)
        hdc_screen = _user32.GetDC(None)
        try:
            ok = _user32.UpdateLayeredWindow(
                self.hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz),
                self._hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), _ULW_ALPHA,
            )
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if hdc_screen:
                _user32.ReleaseDC(None, hdc_screen)
        if not self._visibile:
            _user32.ShowWindow(self.hwnd, _SW_SHOWNOACTIVATE)
            self._visibile = True

    def nascondi(self) -> None:
        """Nasconde l'overlay senza ridisegnare frame vuoti."""
        if self.hwnd and self._visibile:
            _user32.ShowWindow(self.hwnd, _SW_HIDE)
            self._visibile = False

    def in_primo_piano(self) -> None:
        """Riporta l'overlay in primo piano senza rubare il focus."""
        if self.hwnd and self._visibile:
            _user32.SetWindowPos(self.hwnd, _HWND_TOPMOST, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE)

    def escludi_da_cattura(self) -> bool:
        """Esclude la finestra da screenshot e condivisione schermo (Windows 10 2004+)."""
        if not self.hwnd:
            return False
        if _user32.SetWindowDisplayAffinity(self.hwnd, _WDA_EXCLUDEFROMCAPTURE):
            return True
        err = ctypes.get_last_error()
        logger.warning(f"[UI] SetWindowDisplayAffinity fallita (err={err}): overlay visibile negli screenshot")
        return False

    def chiudi(self) -> None:
        """Distrugge la finestra e libera DIB e DC in modo idempotente."""
        self._libera_dib()
        if self.hwnd:
            _user32.DestroyWindow(self.hwnd)
            self.hwnd = None
        self._visibile = False
