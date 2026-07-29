"""
roi_selector.py
================
ROI Selector dùng Windows Raw Input API (ctypes).
Không dùng Tkinter events — bắt chuột trực tiếp từ Windows.

Cách dùng:
    from roi_selector import ROISelector
    roi = ROISelector()  # Hoặc truyền monitor rectangle
    result = roi.select()  # Blocking — đợi user chọn xong
    # result = {"x": int, "y": int, "width": int, "height": int} hoặc None
"""

import ctypes
from ctypes import wintypes
import time
import sys

# ── Windows Constants ──────────────────────────────────────────────────────────
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP   = 0x0202
WM_MOUSEMOVE   = 0x0200
VK_ESCAPE      = 0x1B

GWL_WNDPROC    = -4
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST   = 0x00000008
WS_EX_LAYERED   = 0x00080000

# ── Structures ────────────────────────────────────────────────────────────────
class RECT(ctypes.Structure):
    _fields_ = [
        ("left",   wintypes.LONG),
        ("top",    wintypes.LONG),
        ("right",  wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]
    @property
    def width(self):  return self.right  - self.left
    @property
    def height(self): return self.bottom - self.top

class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd",    wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam",  wintypes.WPARAM),
        ("lParam",  wintypes.LPARAM),
        ("time",    wintypes.DWORD),
        ("pt",      POINT),
    ]

# ── Win32 API Prototypes ───────────────────────────────────────────────────────
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

GetMessageW        = user32.GetMessageW
GetMessageW.argtypes = (ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
GetMessageW.restype = wintypes.BOOL

PeekMessageW       = user32.PeekMessageW
PeekMessageW.argtypes = (ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT)
PeekMessageW.restype = wintypes.BOOL

TranslateMessage   = user32.TranslateMessage
TranslateMessage.argtypes = (ctypes.POINTER(MSG),)
TranslateMessage.restype = wintypes.BOOL

DispatchMessageW  = user32.DispatchMessageW
DispatchMessageW.argtypes = (ctypes.POINTER(MSG),)
DispatchMessageW.restype = wintypes.LPARAM

SetWindowsHookExW = user32.SetWindowsHookExW
SetWindowsHookExW.argtypes = (wintypes.INT, wintypes.HANDLE, wintypes.HINSTANCE, wintypes.DWORD)
SetWindowsHookExW.restype = wintypes.HANDLE

UnhookWindowsHookEx = user32.UnhookWindowsHookEx
UnhookWindowsHookEx.argtypes = (wintypes.HANDLE,)

CallNextHookEx    = user32.CallNextHookEx
CallNextHookEx.argtypes = (wintypes.HANDLE, wintypes.INT, wintypes.WPARAM, wintypes.LPARAM)
CallNextHookEx.restype = wintypes.LPARAM

GetAsyncKeyState  = user32.GetAsyncKeyState
GetAsyncKeyState.argtypes = (wintypes.INT,)
GetAsyncKeyState.restype = wintypes.SHORT

GetCursorPos      = user32.GetCursorPos
GetCursorPos.argtypes = (ctypes.POINTER(POINT),)
GetCursorPos.restype = wintypes.BOOL

SetCapture        = user32.SetCapture
SetCapture.argtypes = (wintypes.HWND,)
SetCapture.restype = wintypes.HWND

ReleaseCapture    = user32.ReleaseCapture
ReleaseCapture.restype = wintypes.BOOL

GetClientRect     = user32.GetClientRect
GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(RECT))
GetClientRect.restype = wintypes.BOOL

ScreenToClient    = user32.ScreenToClient
ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(POINT))
ScreenToClient.restype = wintypes.BOOL

CreateWindowExW   = user32.CreateWindowExW
CreateWindowExW.argtypes = (
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
    wintypes.DWORD, wintypes.INT, wintypes.INT, wintypes.INT, wintypes.INT,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID
)
CreateWindowExW.restype = wintypes.HWND

DestroyWindow     = user32.DestroyWindow
DestroyWindow.argtypes = (wintypes.HWND,)

SetLayeredWindowAttributes = user32.SetLayeredWindowAttributes
SetLayeredWindowAttributes.argtypes = (wintypes.HWND, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD)

SetWindowLongW    = user32.SetWindowLongW
SetWindowLongW.argtypes = (wintypes.HWND, wintypes.INT, wintypes.LONG)
SetWindowLongW.restype = wintypes.LONG

SetWindowPos       = user32.SetWindowPos
SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, wintypes.INT, wintypes.INT, wintypes.INT, wintypes.INT, wintypes.UINT)
SetWindowPos.restype = wintypes.BOOL

ShowCursor        = user32.ShowCursor
ShowCursor.argtypes = (wintypes.BOOL,)

GetSystemMetrics  = user32.GetSystemMetrics
GetSystemMetrics.argtypes = (wintypes.INT,)
GetSystemMetrics.restype = wintypes.INT

SW_MAXIMIZE       = 3
SW_SHOWNOACTIVATE = 4
SWP_NOACTIVATE    = 0x0010
SWP_SHOWWINDOW    = 0x0040

GWL_STYLE         = -16
WS_VISIBLE        = 0x10000000
WS_CHILD          = 0x40000000
WS_BORDER         = 0x00800000

LWA_ALPHA         = 0x00000002

# ── Monitor Enum ──────────────────────────────────────────────────────────────
user32.EnumDisplayMonitors.argtypes = (wintypes.HDC, ctypes.POINTER(RECT), ctypes.WINFUNCTYPE, wintypes.LPARAM)
user32.EnumDisplayMonitors.restype = wintypes.BOOL

def _get_all_monitors():
    """Lấy danh sách tất cả monitor bounds (physical coords)."""
    monitors = []
    def callback(hdc, lprcClip, lprcDevice, userData):
        monitors.append(RECT.from_buffer_copy(lprcClip.contents) if lprcClip else None)
        return True
    MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM)
    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(callback), 0)
    return [m for m in monitors if m]

# ── Simple Win32 Overlay Class ─────────────────────────────────────────────────
class Win32Overlay:
    """
    Fullscreen transparent overlay dùng pure Win32 API.
    Không dùng Tkinter — tránh bị CTk intercept events.
    """
    def __init__(self, x=0, y=0, width=None, height=None):
        self.hwnd = None
        self._alive = True

        # Auto-detect screen bounds
        if width is None or height is None:
            self._x = GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
            self._y = GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
            self._w = GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
            self._h = GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
        else:
            self._x, self._y, self._w, self._h = x, y, width, height

    def show(self):
        """Tạo và hiện overlay window."""
        # Register window class (simple)
        wc = ctypes.Structure
        # Use CreateWindowEx directly
        hwnd = CreateWindowExW(
            WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_LAYERED,  # ExStyle
            "STATIC",                            # ClassName
            "ROI Selector",                      # WindowName
            WS_VISIBLE,             # Style
            self._x, self._y, self._w, self._h,  # Position/Size
            None,                                # Parent
            None,                                # Menu
            None,                                # Instance
            None                                 # Param
        )
        self.hwnd = hwnd

        # Set semi-transparent (alpha=1 → full transparency in layered mode but clickable)
        SetLayeredWindowAttributes(hwnd, 0, 1, LWA_ALPHA)
        
        # Bring to front
        SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_NOACTIVATE | SWP_SHOWWINDOW | 0x0004)
        
        # Hide cursor initially
        ShowCursor(False)
        return hwnd

    def hide(self):
        if self.hwnd:
            ShowCursor(True)  # Restore cursor
            DestroyWindow(self.hwnd)
            self.hwnd = None

    def is_alive(self):
        return self._alive


# ── Main ROI Selector ──────────────────────────────────────────────────────────
class ROISelector:
    """
    Chọn ROI bằng Win32 Raw Input — không bị CTk/Tkinter chặn.
    Supports multi-monitor.
    """
    def __init__(self, monitor_index=0):
        """
        Args:
            monitor_index: Chỉ định monitor. 0 = tất cả (virtual screen).
                           1+ = monitor vật lý thứ 1, 2...
        """
        self._monitors = _get_all_monitors()
        self._selected = None   # Final ROI dict
        self._state = "idle"   # idle / selecting / done
        self._start = None     # POINT
        self._current = None   # Current cursor POS
        self._overlay_hwnd = None
        self._running = False

    def select(self):
        """
        Blocking — chờ user chọn ROI.
        Returns: {"x": int, "y": int, "width": int, "height": int} hoặc None nếu cancel.
        """
        self._selected = None
        self._state = "idle"
        self._start = None
        self._running = True

        # Mute cursor trong lúc chọn
        user32.ShowCursor(False)

        self._overlay_hwnd = Win32Overlay()
        self._overlay_hwnd.show()

        try:
            self._run_message_loop()
        finally:
            self._overlay_hwnd.hide()
            user32.ShowCursor(True)

        return self._selected

    def _run_message_loop(self):
        """Pump Windows messages — dùng PeekMessage để non-blocking nhưng vẫn track mouse."""
        msg = MSG()
        wm_mode = 0x0001  # PM_REMOVE

        while self._running:
            # PeekMessage — non-blocking
            if PeekMessageW(ctypes.byref(msg), None, 0, 0, wm_mode):
                TranslateMessage(ctypes.byref(msg))
                DispatchMessageW(ctypes.byref(msg))

                # Exit on ESC or window destroy
                if msg.message == 0x0010:  # WM_QUIT
                    break

                if msg.message == WM_LBUTTONDOWN:
                    self._on_mouse_down(msg.pt.x, msg.pt.y)
                elif msg.message == WM_LBUTTONUP:
                    self._on_mouse_up(msg.pt.x, msg.pt.y)
                elif msg.message == WM_MOUSEMOVE:
                    self._on_mouse_move(msg.pt.x, msg.pt.y)

                # Check ESC key
                if msg.message == 0x0102:  # WM_KEYDOWN
                    if msg.wParam == VK_ESCAPE:
                        self._cancel()
                        break
            else:
                # Idle — update cursor position periodically
                pt = POINT()
                if GetCursorPos(ctypes.byref(pt)):
                    self._on_mouse_move(pt.x, pt.y)
                # Small sleep to prevent 100% CPU
                time.sleep(0.01)

    def _on_mouse_down(self, x, y):
        if self._state != "idle":
            return
        self._start = POINT(x, y)
        self._current = POINT(x, y)
        self._state = "selecting"
        print(f"[ROI] Start drag at ({x}, {y})")

    def _on_mouse_move(self, x, y):
        self._current = POINT(x, y)

    def _on_mouse_up(self, x, y):
        if self._state != "selecting" or self._start is None:
            return
        self._state = "done"

        end_x, end_y = x, y
        sx, sy = self._start.x, self._start.y

        # Normalize
        x1, x2 = min(sx, end_x), max(sx, end_x)
        y1, y2 = min(sy, end_y), max(sy, end_y)
        w, h = x2 - x1, y2 - y1

        if w >= 20 and h >= 20:
            self._selected = {
                "x": x1,
                "y": y1,
                "width": w,
                "height": h,
            }
            print(f"[ROI] Selected: {w}x{h} at ({x1}, {y1})")
        else:
            print(f"[ROI] Region too small ({w}x{h}), ignored.")

        self._running = False

    def _cancel(self):
        print("[ROI] Cancelled by user.")
        self._selected = None
        self._running = False


# ── Standalone Test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("[ROI] Standalone test — click & drag to select ROI, ESC to cancel")
    selector = ROISelector()
    result = selector.select()
    if result:
        print(f"[ROI] Final ROI: {result}")
    else:
        print("[ROI] No ROI selected.")
