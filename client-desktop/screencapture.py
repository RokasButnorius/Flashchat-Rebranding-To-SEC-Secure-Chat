"""client-desktop/screencapture.py

Screen and window discovery + capture for screen sharing.

Two back-ends, picked automatically:
  * mss  -- very fast desktop duplication (preferred, used for whole screens)
  * ctypes GDI PrintWindow -- captures a single window even when it is
    partly covered by other windows

Everything here returns plain numpy arrays in RGB byte order, which is
what aiortc's VideoFrame.from_ndarray(format="rgb24") wants.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

import numpy as np

try:
    import mss
except Exception:      # pragma: no cover - optional dependency
    mss = None

try:
    import cv2
except Exception:      # pragma: no cover - optional dependency
    cv2 = None


# ---------------------------------------------------------------------------
# Win32 plumbing for window capture
# ---------------------------------------------------------------------------

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
try:
    _dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
except Exception:      # pragma: no cover
    _dwmapi = None

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_GW_OWNER = 4
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_DWMWA_CLOAKED = 14
_PW_RENDERFULLCONTENT = 2

_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongW.restype = ctypes.c_long
_user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
_user32.GetAncestor.restype = wintypes.HWND
_user32.GetWindowDC.argtypes = [wintypes.HWND]
_user32.GetWindowDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsIconic.argtypes = [wintypes.HWND]

_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
_gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.GetDIBits.argtypes = [
    wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
    ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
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
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def _window_title(hwnd: int) -> str:
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def _is_cloaked(hwnd: int) -> bool:
    if _dwmapi is None:
        return False
    try:
        value = ctypes.c_int(0)
        _dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd), ctypes.c_uint(_DWMWA_CLOAKED),
            ctypes.byref(value), ctypes.sizeof(value),
        )
        return bool(value.value)
    except Exception:
        return False


def _window_rect(hwnd: int):
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return None
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def _capture_window_gdi(hwnd: int, width: int, height: int):
    """PrintWindow into an off-screen DIB. Returns an RGB array or None."""
    if width <= 0 or height <= 0:
        return None
    src_dc = _user32.GetWindowDC(wintypes.HWND(hwnd))
    if not src_dc:
        return None
    mem_dc = _gdi32.CreateCompatibleDC(src_dc)
    bitmap = _gdi32.CreateCompatibleBitmap(src_dc, width, height)
    old = None
    try:
        if not mem_dc or not bitmap:
            return None
        old = _gdi32.SelectObject(mem_dc, bitmap)
        if not _user32.PrintWindow(wintypes.HWND(hwnd), mem_dc, _PW_RENDERFULLCONTENT):
            return None

        info = _BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height       # top-down rows
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = 0        # BI_RGB

        buf = (ctypes.c_ubyte * (width * height * 4))()
        copied = _gdi32.GetDIBits(mem_dc, bitmap, 0, height, buf,
                                  ctypes.byref(info), 0)
        if not copied:
            return None
        bgra = np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 4)
        if not bgra.any():
            return None                          # PrintWindow produced black
        if cv2 is not None:
            return cv2.cvtColor(bgra, cv2.COLOR_BGRA2RGB)
        return bgra[:, :, 2::-1].copy()
    finally:
        if old:
            _gdi32.SelectObject(mem_dc, old)
        if bitmap:
            _gdi32.DeleteObject(bitmap)
        if mem_dc:
            _gdi32.DeleteDC(mem_dc)
        if src_dc:
            _user32.ReleaseDC(wintypes.HWND(hwnd), src_dc)


# ---------------------------------------------------------------------------
# Public discovery helpers
# ---------------------------------------------------------------------------

def list_screens() -> list[dict]:
    """Every physical monitor, as {"id": "screen:1", "name": ...}."""
    screens: list[dict] = []
    if mss is None:
        return screens
    try:
        with _mss_session() as sct:
            for index, monitor in enumerate(sct.monitors[1:], start=1):
                width, height = monitor["width"], monitor["height"]
                label = f"Screen {index}"
                if len(sct.monitors) > 2:
                    label += f"  ({width} x {height})"
                screens.append({
                    "id": f"screen:{index}",
                    "index": index,
                    "name": label,
                    "width": width,
                    "height": height,
                })
    except Exception as e:
        print(f"[screencapture] could not list screens: {e}")
    return screens


def list_windows() -> list[dict]:
    """Visible top-level windows with a title, as {"id": "window:1234", ...}."""
    found: list[dict] = []
    seen: set[str] = set()

    def _callback(hwnd, _lparam):
        try:
            if not _user32.IsWindowVisible(hwnd):
                return True
            if _user32.GetAncestor(hwnd, _GW_OWNER):
                return True                        # owned dialogs/tooltips
            if _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW:
                return True
            if _user32.IsIconic(hwnd) or _is_cloaked(hwnd):
                return True
            title = _window_title(hwnd)
            if not title or title in seen:
                return True
            rect = _window_rect(hwnd)
            if not rect:
                return True
            left, top, width, height = rect
            if width < 120 or height < 90:
                return True
            seen.add(title)
            found.append({
                "id": f"window:{int(hwnd)}",
                "hwnd": int(hwnd),
                "name": title[:90],
                "width": width,
                "height": height,
            })
        except Exception:
            pass
        return True

    try:
        _user32.EnumWindows(_WNDENUMPROC(_callback), 0)
    except Exception as e:
        print(f"[screencapture] could not list windows: {e}")
    found.sort(key=lambda item: item["name"].lower())
    return found


def capture_supported() -> bool:
    return mss is not None


def _mss_session():
    """mss renamed its factory in 10.x but kept the old name as a shim."""
    factory = getattr(mss, "MSS", None) or getattr(mss, "mss")
    return factory()


# ---------------------------------------------------------------------------
# Grabber used by the outgoing screen-share track
# ---------------------------------------------------------------------------

class ScreenGrabber:
    """Grabs one screen or one window, returning RGB numpy arrays."""

    def __init__(self, source_id: str):
        self.source_id = str(source_id)
        self.kind, _, raw = self.source_id.partition(":")
        self.target = int(raw) if raw.isdigit() else 0
        self._sct = None
        self.closed = False

    # -- mss handles ------------------------------------------------------
    def _session(self):
        if self._sct is None:
            self._sct = _mss_session()
            self._sct.__enter__()
        return self._sct

    def _monitor(self):
        if mss is None:
            return None
        monitors = self._session().monitors
        index = max(1, min(self.target, len(monitors) - 1))
        return monitors[index]

    def _grab_region(self, left, top, width, height):
        if width <= 0 or height <= 0:
            return None
        if mss is not None:
            shot = self._session().grab({
                "left": int(left), "top": int(top),
                "width": int(width), "height": int(height),
            })
            bgra = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(
                shot.height, shot.width, 4)
            if cv2 is not None:
                return cv2.cvtColor(bgra, cv2.COLOR_BGRA2RGB)
            return bgra[:, :, 2::-1].copy()

        # Last-resort back-end (no mss installed).
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab(bbox=(int(left), int(top),
                                       int(left + width), int(top + height)))
            return np.asarray(img.convert("RGB"))
        except Exception as e:
            print(f"[screencapture] grab failed: {e}")
            return None

    # -- public -----------------------------------------------------------
    def native_size(self):
        """Current source size, so the sender can keep its aspect ratio."""
        if self.kind == "window":
            rect = _window_rect(self.target)
            if rect:
                return rect[2], rect[3]
            return None
        monitor = self._monitor()
        if monitor is None:
            return None
        return monitor["width"], monitor["height"]

    def grab(self):
        if self.closed:
            return None
        if self.kind == "window":
            rect = _window_rect(self.target)
            if rect:
                left, top, width, height = rect
                frame = _capture_window_gdi(self.target, width, height)
                if frame is not None:
                    return frame
                # Some windows refuse PrintWindow (hardware accelerated
                # surfaces). Fall back to reading that area off the screen.
                return self._grab_region(left, top, width, height)
            return None
        monitor = self._monitor()
        if monitor is None:
            return None
        return self._grab_region(monitor["left"], monitor["top"],
                                 monitor["width"], monitor["height"])

    def close(self):
        self.closed = True
        if self._sct is not None:
            try:
                self._sct.__exit__(None, None, None)
            except Exception:
                pass
            self._sct = None
