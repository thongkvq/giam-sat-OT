"""
scraper/vision_monitor.py
=========================
Hybrid Vision Monitor — Giám sát SDH trên bản đồ VNC/MobaXterm.

Hai chế độ phát hiện:
  - "simple"  : Pillow lấy màu trung bình vùng ROI (nhanh, nhẹ CPU)
  - "opencv"  : mss + OpenCV Hough Line (chính xác, nặng hơn)

Thread-safe thumbnail_queue để gửi ảnh preview sang UI thread.
Poll interval mặc định: 5 giây.
"""

import ctypes
import math
import threading
import time
import queue
import os
import sys
from datetime import datetime
from typing import Optional, Callable

_WIN32GUI_AVAILABLE = False
try:
    import win32gui
    _WIN32GUI_AVAILABLE = True
except ImportError:
    pass

# ─── Dependencies ──────────────────────────────────────────────────────────────
_PIL_AVAILABLE = False
try:
    from PIL import Image, ImageChops, ImageStat
    _PIL_AVAILABLE = True
except ImportError:
    pass

_NP_AVAILABLE = False
try:
    import numpy as np
    _NP_AVAILABLE = True
except ImportError:
    pass

_CV2_AVAILABLE = False
try:
    import cv2
    _CV2_AVAILABLE = True
except ImportError:
    pass

_MSS_AVAILABLE = False
try:
    import mss as _mss_mod
    _MSS_AVAILABLE = True
except ImportError:
    pass

# ─── Chụp thẳng nội dung một cửa sổ (không qua toạ độ màn hình) ─────────────
_PW_CLIENT_FULL = 0x1 | 0x2     # PW_CLIENTONLY | PW_RENDERFULLCONTENT
_capture_api = None


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32),
    ]


def _load_capture_api():
    """Nạp user32/gdi32 bằng bản riêng (không đụng prototype của thư viện khác)."""
    global _capture_api
    if _capture_api is None:
        user32 = ctypes.WinDLL("user32")
        gdi32 = ctypes.WinDLL("gdi32")
        vp, i, u = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint
        for func, restype, argtypes in (
            (user32.GetClientRect, i, [vp, vp]),
            (user32.GetDC, vp, [vp]),
            (user32.ReleaseDC, i, [vp, vp]),
            (user32.PrintWindow, i, [vp, vp, u]),
            (gdi32.CreateCompatibleDC, vp, [vp]),
            (gdi32.CreateCompatibleBitmap, vp, [vp, i, i]),
            (gdi32.SelectObject, vp, [vp, vp]),
            (gdi32.GetDIBits, i, [vp, vp, u, u, vp, vp, u]),
            (gdi32.DeleteObject, i, [vp]),
            (gdi32.DeleteDC, i, [vp]),
        ):
            func.restype, func.argtypes = restype, argtypes
        try:    # Windows 10 1607 trở lên
            user32.GetWindowDpiAwarenessContext.restype = vp
            user32.GetWindowDpiAwarenessContext.argtypes = [vp]
            user32.SetThreadDpiAwarenessContext.restype = vp
            user32.SetThreadDpiAwarenessContext.argtypes = [vp]
            dpi_ok = True
        except AttributeError:
            dpi_ok = False
        _capture_api = (user32, gdi32, dpi_ok)
    return _capture_api


def capture_window_bgra(hwnd):
    """
    Chụp vùng client của cửa sổ `hwnd` bằng PrintWindow.

    Lấy đúng nội dung cửa sổ dù nó bị cửa sổ khác che, nằm lấn ra ngoài màn hình
    hay ở màn hình có tỉ lệ khác. Trả (rộng, cao, bytes BGRA từ trên xuống) hoặc
    None khi không chụp được (cửa sổ thu nhỏ, ứng dụng không chịu vẽ...).
    """
    user32, gdi32, dpi_ok = _load_capture_api()
    old_ctx = None
    if dpi_ok:
        # Đo và vẽ theo đúng hệ toạ độ của chính cửa sổ đó.
        old_ctx = user32.SetThreadDpiAwarenessContext(user32.GetWindowDpiAwarenessContext(hwnd))
    screen_dc = mem_dc = bitmap = None
    try:
        rect = (ctypes.c_long * 4)()
        if not user32.GetClientRect(hwnd, rect):
            return None
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        if width < 20 or height < 20:
            return None
        screen_dc = user32.GetDC(None)
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
        if not (screen_dc and mem_dc and bitmap):
            return None
        previous = gdi32.SelectObject(mem_dc, bitmap)
        printed = user32.PrintWindow(hwnd, mem_dc, _PW_CLIENT_FULL)
        gdi32.SelectObject(mem_dc, previous)
        if not printed:
            return None
        header = _BitmapInfoHeader()
        header.biSize = ctypes.sizeof(header)
        header.biWidth, header.biHeight = width, -height      # âm = dòng đầu ở trên
        header.biPlanes, header.biBitCount = 1, 32
        pixels = ctypes.create_string_buffer(width * height * 4)
        if gdi32.GetDIBits(mem_dc, bitmap, 0, height, pixels, ctypes.byref(header), 0) != height:
            return None
        return width, height, pixels.raw
    except Exception:
        return None
    finally:
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        if screen_dc:
            user32.ReleaseDC(None, screen_dc)
        if old_ctx:
            user32.SetThreadDpiAwarenessContext(old_ctx)


# ─── Các lớp cửa sổ nằm trên cửa sổ đang gắn ─────────────────────────────────
_WS_EX_TRANSPARENT = 0x20
_layer_api = None


def _load_layer_api():
    global _layer_api
    if _layer_api is None:
        user32 = ctypes.WinDLL("user32")
        vp, u = ctypes.c_void_p, ctypes.c_uint32
        user32.GetWindowThreadProcessId.restype, user32.GetWindowThreadProcessId.argtypes = u, [vp, vp]
        user32.GetWindowLongW.restype, user32.GetWindowLongW.argtypes = ctypes.c_long, [vp, ctypes.c_int]
        try:
            dwmapi = ctypes.WinDLL("dwmapi")
            dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
            dwmapi.DwmGetWindowAttribute.argtypes = [vp, u, vp, u]
        except OSError:
            dwmapi = None
        _layer_api = (user32, dwmapi)
    return _layer_api


def _window_pid(hwnd) -> int:
    pid = ctypes.c_uint32(0)
    _load_layer_api()[0].GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _is_see_through(hwnd) -> bool:
    """Cửa sổ không thật sự che gì: bị Windows ẩn (cloaked) hoặc trong suốt cho chuột xuyên qua."""
    user32, dwmapi = _load_layer_api()
    if dwmapi is not None:
        cloaked = ctypes.c_uint32(0)
        if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4) == 0 and cloaked.value:
            return True
    return bool(user32.GetWindowLongW(hwnd, -20) & _WS_EX_TRANSPARENT)


def _visible_rect(hwnd):
    """
    Vùng THẬT SỰ hiện ra của một cửa sổ (trái, trên, phải, dưới).
    GetWindowRect của cửa sổ phóng to lấn thêm 8px viền vô hình sang màn hình bên cạnh,
    nên phải hỏi DWM; không hỏi được thì dùng GetWindowRect.
    """
    dwmapi = _load_layer_api()[1]
    if dwmapi is not None:
        bounds = (ctypes.c_long * 4)()
        if dwmapi.DwmGetWindowAttribute(hwnd, 9, bounds, 16) == 0 and bounds[2] > bounds[0] and bounds[3] > bounds[1]:
            return tuple(bounds)
    return tuple(win32gui.GetWindowRect(hwnd))


def _overlap(a, b):
    """(rộng, cao) phần giao của hai vùng; số âm hoặc 0 nghĩa là không giao."""
    return min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])


_MIN_COVER_PX = 16      # đè ít hơn mức này ở một chiều thì coi như không đè


def front_surface(hwnd):
    """
    Cửa sổ đang THẬT SỰ hiển thị nội dung của ứng dụng chứa `hwnd`.

    Vài ứng dụng (MobaXterm khi tách tab) vẽ nội dung trong một cửa sổ riêng KHÔNG CÓ TÊN
    phủ lên cửa sổ chính; cửa sổ chính có tên nhưng chỉ còn là lớp nền. Nếu có cửa sổ
    cùng tiến trình nằm trên và phủ hơn nửa cửa sổ đã chọn thì trả cửa sổ đó (cái trên cùng).
    """
    order = []
    win32gui.EnumWindows(lambda h, _: order.append(h) or True, None)      # từ trên xuống
    if hwnd not in order:
        return hwnd
    base = _visible_rect(hwnd)
    base_area = max(1, (base[2] - base[0]) * (base[3] - base[1]))
    pid = _window_pid(hwnd)
    for other in order[:order.index(hwnd)]:
        try:
            if not win32gui.IsWindowVisible(other) or win32gui.IsIconic(other) or _window_pid(other) != pid:
                continue
            if _is_see_through(other):
                continue
            width, height = _overlap(_visible_rect(other), base)
            if width > 0 and height > 0 and width * height * 2 >= base_area:
                return other
        except Exception:
            continue
    return hwnd


def window_layers(target, rect):
    """
    Xét các cửa sổ nằm TRÊN cửa sổ `target` và đè lên vùng `rect` (trái, trên, phải, dưới).

    Trả (layers, covered):
      covered - True khi chính ỨNG DỤNG GIÁM SÁT NÀY đang đè lên vùng đó (thứ duy nhất
                chắc chắn không phải nội dung SDH);
      layers  - mọi cửa sổ khác nằm trên, xếp từ dưới lên trên. Chúng được coi là một
                phần của hình đang hiển thị (ví dụ khung VNC nổi trên nền MobaXterm,
                có thể thuộc một tiến trình khác hẳn).
    """
    order = []
    win32gui.EnumWindows(lambda hwnd, _: order.append(hwnd) or True, None)   # từ trên xuống
    if target not in order:
        return [], False
    own_pid = os.getpid()
    layers, covered = [], False
    for hwnd in order[:order.index(target)]:
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                continue
            width, height = _overlap(_visible_rect(hwnd), rect)
            if width < _MIN_COVER_PX or height < _MIN_COVER_PX:
                continue
            if _is_see_through(hwnd):
                continue
            if _window_pid(hwnd) == own_pid:
                covered = True
            else:
                layers.append(hwnd)
        except Exception:
            continue
    layers.reverse()
    return layers, covered


# ─── Ngưỡng phát hiện OpenCV ──────────────────────────────────────────────────
_DEFAULT_MIN_LINE_LENGTH = 90   # px; mức người trực chọn cho bản đồ thật (tuyến lộ ra ngắn hơn sẽ không báo)
_MAX_LINE_GAP    = 20

# ─── Ngưỡng phát hiện Simple (Pillow) ─────────────────────────────────────────
# Pixel trung bình được coi là "đỏ" khi: R > threshold_r, G < threshold_g, B < threshold_b
_DEFAULT_RED_THRESHOLD = 140   # Giá trị R tối thiểu
_DEFAULT_G_MAX         = 110   # Giá trị G tối đa
_DEFAULT_B_MAX         = 110   # Giá trị B tối đa

# ─── Thumbnail size gửi cho UI ────────────────────────────────────────────────
# Ảnh xem trước giữ đúng tỉ lệ vùng ROI, chỉ thu nhỏ cho vừa khung này.
_THUMB_W = 1280
_THUMB_H = 800
_DEFAULT_FREEZE_SCAN_THRESHOLD = 60
_MIN_CHANGED_PIXELS = 8
_FREEZE_SAMPLE_STEP = 8

# Số lượt quét liên tiếp một cụm đã biết được phép vắng mặt trước khi coi là
# đã phục hồi (xoá cooldown/ACK). Tránh mất dấu 1 lượt do nhiễu mà báo lại.
# Từ khi có luật "chỉ phục hồi khi ĐỌC ĐƯỢC tuyến đã xanh", hằng số này là số
# lượt liên tiếp đọc được XANH cần thiết để gỡ cô lập một tuyến.
_CLUSTER_MISS_LIMIT = 3

# ─── Ngưỡng màu của tuyến (đỏ tươi / xanh lá) ─────────────────────────────────
# Bản đồ có một tỉnh tô đỏ sẫm/mận (HSV V 110-160, S 70-185, ví dụ RGB (110,30,31)).
# Chỗ tuyến XANH chạy qua vùng đó, các pixel viền trộn xanh-với-đỏ-sẫm rơi đúng
# dải hue đỏ và bị mask cũ (V >= 80) nhận là "đường đỏ" → báo động giả (09:51,
# 10:44, 11:03) rồi "phục hồi" giả khi nó biến mất (11:04). Tuyến đứt thật thì
# đỏ tươi: lõi RGB (255,0,0) — V >= 230, S >= 235; pixel viền mờ cũng còn V >= 206.
# Vì vậy chỉ nhận màu đỏ từ V >= 200 trở lên để bỏ hẳn vùng đỏ sẫm của bản đồ.
_RED_MIN_VALUE = 200            # V tối thiểu của mask đỏ (trước đây 80)
_RED_MIN_SAT   = 80             # S tối thiểu — giữ như cũ
_RED_HUE_LOW   = (0, 12)        # dải hue đỏ 1 (giữ như cũ)
_RED_HUE_HIGH  = (160, 180)     # dải hue đỏ 2 (giữ như cũ)
# Tuyến bình thường trên bản đồ luôn XANH: RGB (0,255,0) — H 60.
_GREEN_HUE     = (45, 75)
_GREEN_MIN_SAT = 150
_GREEN_MIN_VAL = 150

# Đọc trạng thái một tuyến: bỏ ~15px mỗi đầu (chỗ biểu tượng node), lấy mẫu dọc
# phần còn lại, mỗi vị trí soi cả dải ±3px ngang tuyến (tuyến vẽ dày, mép lệch).
_READ_END_SKIP_PX   = 15
_READ_CROSS_BAND_PX = 3
_READ_MIN_FRACTION  = 0.6       # >= 60% vị trí lấy mẫu có màu đó thì coi là màu đó

# Tuyến đang bị cô lập mà đọc mãi không ra màu (cửa sổ bị che, nội dung khác,
# ảnh trắng) thì bỏ theo dõi sau ~30 phút — KHÔNG phát event phục hồi, vì chưa
# hề thấy nó phục hồi.
_UNREADABLE_DROP_SECONDS = 30 * 60

# Khởi động lại (chọn lại ROI: stop → set_region → start) không phải là phục hồi:
# trong confirm_scans + 2 lượt quét đầu còn nhận lại tuyến đang cô lập, không báo
# động lại.
_RESTART_ADOPT_EXTRA_SCANS = 2

# ─── Log quyết định của Vision ───────────────────────────────────────────────
_VISION_LOG_NAME      = "vision_sdh.log"
_VISION_LOG_MAX_BYTES = 1024 * 1024     # ~1 MB
_VISION_LOG_BACKUPS   = 3               # giữ vision_sdh.log.1 … .3
# Số lần lấy cửa sổ nguồn thất bại liên tiếp trước khi báo mất cửa sổ.
_SOURCE_FAIL_LIMIT = 3
# Ảnh chụp ngầm được coi là giống ảnh màn hình khi độ lệch trung bình (thang 0..255) dưới mức này.
_COMPOSE_MAX_DIFF = 10.0

TYPE_SDH_STUCK = "SDH_STUCK"
TYPE_UP = "NODE_UP"


def _log(message: str):
    try:
        print(message)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
        sys.stdout.buffer.write((message + "\n").encode(encoding, errors="backslashreplace"))
        sys.stdout.flush()


def _line_length(coords) -> float:
    """Tính độ dài pixel của một đường HoughLinesP [x1, y1, x2, y2]."""
    x1, y1, x2, y2 = coords
    return ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5


# ─── Hình học tuyến ───────────────────────────────────────────────────────────
# Gộp các đoạn Hough thuộc CÙNG một đường thẳng (hai mép của một tuyến, các mảnh
# nối tiếp nhau). Dung sai chặt để hai tuyến khác nhau không bị gộp.
_GROUP_ANGLE_TOL = 10.0     # độ
_GROUP_PERP_TOL  = 16.0     # px lệch vuông góc (đủ gộp hai mép của cáp vẽ dày ~10px)
_GROUP_GAP_TOL   = 30.0     # px khe hở dọc trục
# Nhận ra "vẫn là tuyến đó" giữa các lượt quét: nới hơn vì ảnh có thể bị che một
# phần, bị nhãn đè lên, hoặc xê dịch vài pixel.
_TRACK_ANGLE_TOL = 15.0
_TRACK_PERP_TOL  = 25.0
_TRACK_MARGIN    = 20.0     # px cho phép lấn ra ngoài hai đầu tuyến đã biết
_TRACK_MIN_OVERLAP = 0.6    # phần của đoạn mới phải nằm trong tuyến đã biết
_POINT_MATCH_DIST  = 100.0  # px, cho cụm dạng điểm (chế độ Simple)
# Mép của một KHỐI đỏ đặc (nút bấm, ô chữ) có màu đỏ dày ở một bên; tuyến thì không.
_MAX_SIDE_THICKNESS = 12.0  # px
# Tuyến thật có màu đỏ gần như liền suốt chiều dài. Chữ (kể cả chữ không đỏ: viền
# ClearType có ánh đỏ) chỉ là các mảnh rời rạc nên tỉ lệ phủ thấp hơn hẳn.
_MIN_LINE_COVERAGE = 0.70
# Một tuyến đỏ mới phải thấy liên tiếp đủ số lượt này mới báo (lọc đốm nháy 1 lượt).
_CONFIRM_SCANS = 2


def _seg_length(seg) -> float:
    x1, y1, x2, y2 = seg
    return math.hypot(x2 - x1, y2 - y1)


def _seg_angle(seg) -> float:
    """Góc của đoạn thẳng, quy về [0, 180) độ (không phân biệt chiều)."""
    x1, y1, x2, y2 = seg
    return math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180.0


def _angle_diff(a: float, b: float) -> float:
    d = abs(a - b) % 180.0
    return min(d, 180.0 - d)


def _project(ref, point) -> tuple:
    """Trả về (t, d): toạ độ dọc trục tính từ đầu `ref`, và khoảng lệch vuông góc."""
    x1, y1, x2, y2 = ref
    length = _seg_length(ref)
    if length < 1e-6:
        return 0.0, math.hypot(point[0] - x1, point[1] - y1)
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    px, py = point[0] - x1, point[1] - y1
    return px * ux + py * uy, abs(-px * uy + py * ux)


def _collinear(ref, other, angle_tol: float, perp_tol: float) -> bool:
    """`other` có nằm trên cùng đường thẳng với `ref` không."""
    if _angle_diff(_seg_angle(ref), _seg_angle(other)) > angle_tol:
        return False
    _, d1 = _project(ref, other[:2])
    _, d2 = _project(ref, other[2:])
    return d1 <= perp_tol and d2 <= perp_tol


def _segments_joinable(a, b, angle_tol: float, perp_tol: float, gap_tol: float) -> bool:
    """Hai đoạn có thuộc cùng một tuyến (thẳng hàng và sát nhau) không."""
    ref, other = (a, b) if _seg_length(a) >= _seg_length(b) else (b, a)
    if not _collinear(ref, other, angle_tol, perp_tol):
        return False
    length = _seg_length(ref)
    t1, _ = _project(ref, other[:2])
    t2, _ = _project(ref, other[2:])
    lo, hi = min(t1, t2), max(t1, t2)
    gap = max(0.0, lo - length, 0.0 - hi)
    return gap <= gap_tol


def _merge_segments(a, b) -> tuple:
    """Gộp hai đoạn thẳng hàng thành một đoạn phủ cả hai, nằm trên trục của đoạn dài hơn."""
    ref, other = (a, b) if _seg_length(a) >= _seg_length(b) else (b, a)
    length = _seg_length(ref)
    if length < 1e-6:
        return tuple(other)
    x1, y1, x2, y2 = ref
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    ts = [0.0, length, _project(ref, other[:2])[0], _project(ref, other[2:])[0]]
    lo, hi = min(ts), max(ts)
    return (
        int(round(x1 + ux * lo)), int(round(y1 + uy * lo)),
        int(round(x1 + ux * hi)), int(round(y1 + uy * hi)),
    )


def _group_segments(segments, angle_tol: float = _GROUP_ANGLE_TOL,
                    perp_tol: float = _GROUP_PERP_TOL, gap_tol: float = _GROUP_GAP_TOL) -> list:
    """Gộp danh sách đoạn Hough thành các tuyến riêng biệt (mỗi tuyến một đoạn)."""
    groups: list = []
    for seg in sorted((tuple(s) for s in segments), key=_seg_length, reverse=True):
        for i, group in enumerate(groups):
            if _segments_joinable(group, seg, angle_tol, perp_tol, gap_tol):
                groups[i] = _merge_segments(group, seg)
                break
        else:
            groups.append(seg)

    # Gộp tiếp các nhóm với nhau cho tới khi không còn gộp được.
    changed = True
    while changed:
        changed = False
        merged: list = []
        for group in groups:
            for i, other in enumerate(merged):
                if _segments_joinable(other, group, angle_tol, perp_tol, gap_tol):
                    merged[i] = _merge_segments(other, group)
                    changed = True
                    break
            else:
                merged.append(group)
        groups = merged
    return groups


def _overlap_fraction(tracked, det, margin: float = _TRACK_MARGIN) -> float:
    """Phần (0..1) của đoạn `det` nằm trong phạm vi tuyến `tracked` (nới `margin` hai đầu)."""
    det_len = _seg_length(det)
    if det_len < 1e-6:
        return 0.0
    length = _seg_length(tracked)
    t1, _ = _project(tracked, det[:2])
    t2, _ = _project(tracked, det[2:])
    lo, hi = min(t1, t2), max(t1, t2)
    inside = min(hi, length + margin) - max(lo, -margin)
    span = hi - lo
    if span < 1e-6:
        return 0.0
    return max(0.0, inside) / span


class VisionMonitor:
    """
    Giám sát vùng màn hình chỉ định, phát hiện dấu hiệu SDH Down.
    Thread-safe. Gửi ảnh thumbnail qua queue để UI hiển thị.
    """

    def __init__(
        self,
        on_sdh_event: Optional[Callable] = None,
        detection_mode: str = "opencv",     # "simple" | "opencv"
        poll_interval: int = 5,             # giây
        red_threshold: int = _DEFAULT_RED_THRESHOLD,
        min_line_length: int = _DEFAULT_MIN_LINE_LENGTH,
        freeze_scan_threshold: int = _DEFAULT_FREEZE_SCAN_THRESHOLD,
        recheck_interval_min: int = 180,    # không còn dùng (giữ để mã cũ gọi không lỗi)
        cluster_cooldown_seconds: int | None = None,   # không còn dùng
        confirm_scans: int = _CONFIRM_SCANS,
    ):
        self.on_sdh_event   = on_sdh_event
        self.detection_mode = detection_mode
        self.poll_interval  = poll_interval
        self.red_threshold  = red_threshold
        self.min_line_length = min_line_length
        self.freeze_scan_threshold = max(2, int(freeze_scan_threshold))
        # Số lượt quét liên tiếp phải thấy một tuyến đỏ mới thì mới báo động.
        self.confirm_scans = max(1, int(confirm_scans))
        # Hai giá trị dưới đây KHÔNG còn tác dụng: mỗi tuyến đứt chỉ báo một lần và
        # không báo lại theo thời gian. Giữ thuộc tính để mã cũ đọc/ghi không lỗi.
        self.recheck_interval_min = max(1, int(recheck_interval_min))
        self.freeze_detection_enabled = True
        self.cluster_cooldown_seconds = (
            self.recheck_interval_min * 60
            if cluster_cooldown_seconds is None
            else max(60, int(cluster_cooldown_seconds))
        )

        self._thread: Optional[threading.Thread] = None
        self._is_running  = False
        self._stop_event  = threading.Event()

        # Vùng giám sát: dict mss-compatible {top, left, width, height}
        self.monitor_region: Optional[dict] = None
        self.capture_source = ""      # "window" = chụp thẳng cửa sổ, "screen" = chụp vùng màn hình
        self.window_offscreen = False  # cửa sổ đang gắn lấn ra ngoài màn hình
        self.window_covered = False    # cửa sổ đang gắn bị chính ứng dụng giám sát đè lên
        self.selected_window_hwnd = None   # cửa sổ có tên mà người trực đã chọn
        self._pending_shot = None      # ảnh chụp ngầm đã ghép sẵn cho lượt quét này
        self._visible_layers = None    # các lớp nổi lúc cửa sổ đang lộ ra (để đối chiếu)
        self._compose_trusted = None   # None = chưa đối chiếu; True/False = chụp ngầm có giống màn hình không
        self.target_window_keyword: str = ""
        self.target_window_title: str = ""
        self.target_window_hwnd: Optional[int] = None

        # Thread-safe queues
        # thumbnail_queue: giữ tối đa 1 ảnh mới nhất (UI lấy ra rồi bỏ)
        self.thumbnail_queue: queue.Queue = queue.Queue(maxsize=1)

        # Trạng thái nội bộ
        self._is_currently_down = False
        self._is_stuck          = False
        self._incident_count    = 0
        self._clear_count       = 0
        self._previous_sample = None
        self._unchanged_scans = 0
        self._last_error = ""
        self._last_frame_time = 0.0
        # Các tuyến đỏ đang theo dõi. Mỗi phần tử: {seg, seen, missing, alarmed,
        # green_scans, unreadable_since, last_read}.
        #   seg              : (x1, y1, x2, y2) phạm vi đã biết của tuyến trong ảnh ROI
        #   seen             : số lượt quét đã thấy; đủ confirm_scans thì báo động một lần
        #   missing          : số lượt quét liên tiếp không thấy tuyến trong ảnh
        #   alarmed          : đã báo động (và đang bị cô lập) hay chưa
        #   green_scans      : số lượt liên tiếp ĐỌC ĐƯỢC tuyến đã xanh trở lại
        #   unreadable_since : mốc thời gian bắt đầu đọc không ra màu (None nếu đang đọc được)
        #   last_read        : lần đọc gần nhất ("seen" khi còn thấy trong ảnh) để chỉ ghi log khi đổi
        self._lines: list = []
        self._pending_debug = None
        # Nhận lại tuyến đang cô lập sau khi khởi động lại (xem start()).
        self._adopting_restart = False
        self._scans_since_start = 0
        self._vision_log_max_bytes = _VISION_LOG_MAX_BYTES
        # Trạng thái cửa sổ nguồn (khi gắn ROI theo cửa sổ)
        self._source_lost = False
        self._source_fail_count = 0
        self._state_lock = threading.Lock()

        # Log path
        if getattr(sys, 'frozen', False):
            _base = os.path.dirname(sys.executable)
        else:
            _base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self._log_dir = os.path.join(_base, "logs")
        os.makedirs(self._log_dir, exist_ok=True)

    # ──────────────────────────────────────────────────────────────────────────
    #   PUBLIC API
    # ──────────────────────────────────────────────────────────────────────────

    def set_region(self, top: int, left: int, width: int, height: int):
        """Thiết lập vùng màn hình cần giám sát."""
        self.target_window_keyword = ""
        self.target_window_title = ""
        self.target_window_hwnd = None
        self.window_offscreen = False
        self.monitor_region = {
            "top":    top,
            "left":   left,
            "width":  width,
            "height": height,
        }
        _log(f"[Vision] Vùng giám sát: top={top}, left={left}, w={width}, h={height}")
        self._vlog(f"Đặt vùng giám sát: top={top}, left={left}, w={width}, h={height}")

    def set_detection_mode(self, mode: str):
        """Chuyển chế độ phát hiện: 'simple' hoặc 'opencv'."""
        if mode in ("simple", "opencv"):
            self.detection_mode = mode
            _log(f"[Vision] Detection mode: {mode.upper()}")

    def set_poll_interval(self, seconds: int):
        """Đổi tần suất quét (giây)."""
        self.poll_interval = max(2, int(seconds))

    def set_red_threshold(self, value: int):
        """Đổi ngưỡng phát hiện đỏ (Simple mode)."""
        self.red_threshold = max(50, min(255, int(value)))

    def set_min_line_length(self, value: int):
        """Đổi độ dài pixel tối thiểu của đường thẳng (OpenCV mode)."""
        self.min_line_length = max(10, int(value))

    def set_freeze_scan_threshold(self, value: int):
        """Đổi số lượt quét liên tiếp không đổi để coi ROI bị treo."""
        self.freeze_scan_threshold = max(2, int(value))

    def set_recheck_interval_min(self, minutes: int):
        """Không còn tác dụng: tuyến đứt chỉ báo một lần, không báo lại theo thời gian."""
        self.recheck_interval_min = max(1, int(minutes))
        self.cluster_cooldown_seconds = self.recheck_interval_min * 60

    def set_cluster_cooldown_seconds(self, seconds: int):
        """Không còn tác dụng (xem set_recheck_interval_min)."""
        self.cluster_cooldown_seconds = max(60, int(seconds))
        self.recheck_interval_min = max(1, self.cluster_cooldown_seconds // 60)

    def ack_all_active(self):
        """Giao diện gọi khi người trực xác nhận.

        Không cần làm gì thêm ở đây: tuyến nào đã báo thì vốn đã bị cô lập cho
        tới khi phục hồi, dù có xác nhận hay không.
        """
        with self._state_lock:
            active = sum(1 for line in self._lines if line["alarmed"])
        _log(f"[Vision] Đã xác nhận; {active} tuyến đang bị cô lập tới khi phục hồi.")

    def set_freeze_detection_enabled(self, enabled: bool):
        """Bật/tắt tính năng phát hiện ROI đứng hình."""
        was_stuck = self._is_stuck
        self.freeze_detection_enabled = bool(enabled)
        self._unchanged_scans = 0
        self._is_stuck = False
        self._previous_sample = None
        if was_stuck and not self.freeze_detection_enabled:
            self._trigger_recovery_event(
                "Phần mềm SDH / ROI Vision",
                "[Vision] Đã tắt giám sát treo ROI; kết thúc cảnh báo đứng hình",
            )

    def bind_to_window(self, title_keyword: str) -> tuple[bool, str]:
        """Bind ROI to the client area of a window matched by title keyword."""
        keyword = (title_keyword or "").strip()
        if not keyword:
            self.target_window_keyword = ""
            self.target_window_title = ""
            self.target_window_hwnd = None
            return False, "Empty window keyword"
        self.target_window_keyword = keyword
        return self._refresh_region_from_window()

    def clear_window_binding(self):
        """Stop tracking a specific window title."""
        self.target_window_keyword = ""
        self.target_window_title = ""
        self.target_window_hwnd = None

    def list_visible_windows(self) -> list[str]:
        """Return visible desktop window titles that can be used for ROI binding."""
        if not _WIN32GUI_AVAILABLE:
            return []

        titles: list[str] = []
        seen: set[str] = set()

        def _enum_cb(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return
                title = (win32gui.GetWindowText(hwnd) or "").strip()
                if not title or title in seen:
                    return
                rect = win32gui.GetClientRect(hwnd)
                width = max(0, rect[2] - rect[0])
                height = max(0, rect[3] - rect[1])
                if width < 20 or height < 20:
                    return
                seen.add(title)
                titles.append(title)
            except Exception:
                return

        try:
            win32gui.EnumWindows(_enum_cb, None)
        except Exception:
            return []

        titles.sort(key=str.lower)
        return titles

    def start(self):
        """Khởi động thread giám sát."""
        if self._is_running and self._thread is not None and self._thread.is_alive():
            _log("[Vision] Đã đang chạy, bỏ qua lệnh start.")
            return
        if not self.monitor_region:
            self._last_error = "Chưa thiết lập vùng giám sát"
            _log("[Vision] Chưa thiết lập vùng giám sát!")
            return
        if not _MSS_AVAILABLE:
            self._last_error = "Thiếu thư viện mss"
            _log("[Vision] Thiếu thư viện 'mss'. Vui lòng cài: pip install mss")
            return

        self._stop_event.clear()
        self._is_running        = True
        # Tuyến còn đứt thì chọn lại ROI (stop → set_region → start) KHÔNG phải là
        # phục hồi. Nếu cảnh báo SDH còn mở, giữ nguyên trạng thái đang đứt và nhận
        # lại các tuyến đang cô lập trong vài lượt quét đầu — không báo động lại.
        still_down = bool(self._is_currently_down or any(line["alarmed"] for line in self._lines))
        self._is_currently_down = still_down
        self._adopting_restart  = still_down
        self._scans_since_start = 0
        self._incident_count    = 0
        self._clear_count       = 0
        self._lines             = []    # Bắt đầu lại: chưa theo dõi tuyến nào
        self._last_error        = ""
        self._last_frame_time   = 0.0
        self._source_lost       = False
        self._source_fail_count = 0

        self._previous_sample   = None
        self._unchanged_scans   = 0
        self._is_stuck          = False
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="VisionMonitor"
        )
        self._thread.start()
        _log(f"[Vision] Đã khởi động — mode={self.detection_mode}, poll={self.poll_interval}s")
        self._vlog(f"Khởi động giám sát — mode={self.detection_mode}, poll={self.poll_interval}s, "
                   f"vùng={self.monitor_region}")
        if still_down:
            _log("[Vision] Cảnh báo SDH vẫn đang mở — nhận lại tuyến đang cô lập sau khi khởi động lại.")
            self._vlog(f"Còn cảnh báo SDH đang mở khi khởi động lại — nhận lại tuyến đang cô lập "
                       f"trong {self.confirm_scans + _RESTART_ADOPT_EXTRA_SCANS} lượt quét đầu, không báo động lại")

    def stop(self):
        """Dừng thread giám sát."""
        self._stop_event.set()
        self._is_running = False
        if self._thread and self._thread.is_alive():
            try: self._thread.join(timeout=1.0)
            except: pass
        self._thread = None
        _log("[Vision] Đã dừng giám sát SDH.")
        self._vlog(f"Dừng giám sát SDH (còn {self._incident_count} tuyến đang cô lập)")

    def is_running(self) -> bool:
        return self._is_running and (self._thread is not None and self._thread.is_alive())

    def get_last_error(self) -> str:
        """Return the latest Vision capture/analysis error for UI diagnostics."""
        return self._last_error

    def get_last_frame_age(self) -> Optional[float]:
        """Return seconds since the latest captured frame, or None if no frame arrived."""
        if not self._last_frame_time:
            return None
        return max(0.0, time.time() - self._last_frame_time)

    def get_latest_thumbnail(self) -> Optional["Image.Image"]:
        """
        Lấy ảnh thumbnail mới nhất (non-blocking).
        Trả về PIL Image hoặc None nếu chưa có.
        """
        try:
            return self.thumbnail_queue.get_nowait()
        except queue.Empty:
            return None

    # ──────────────────────────────────────────────────────────────────────────
    #   INTERNAL — MAIN LOOP
    # ──────────────────────────────────────────────────────────────────────────

    def _rotate_vision_log(self, path: str):
        """File log Vision > ~1 MB thì đổi thành .1, .2, .3 (bản .3 cũ nhất bị bỏ)."""
        try:
            if not os.path.exists(path) or os.path.getsize(path) < self._vision_log_max_bytes:
                return
            for index in range(_VISION_LOG_BACKUPS - 1, 0, -1):
                older, newer = f"{path}.{index + 1}", f"{path}.{index}"
                if os.path.exists(newer):
                    os.replace(newer, older)
            os.replace(path, path + ".1")
        except Exception:
            pass

    def _vlog(self, message: str):
        """Ghi một quyết định của Vision ra logs/vision_sdh.log (stdout vẫn in như cũ)."""
        entry = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {message}\n"
        try:
            path = os.path.join(self._log_dir, _VISION_LOG_NAME)
            self._rotate_vision_log(path)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(entry)
        except Exception:
            pass

    def _run_loop(self):
        """Vòng lặp chính — chụp ảnh và phân tích mỗi poll_interval giây."""
        with _mss_mod.mss() as sct:
            while not self._stop_event.is_set():
                # Kiểm tra cửa sổ nguồn (nếu có gắn theo cửa sổ). Mất cửa sổ thì
                # KHÔNG chụp vùng cũ (sẽ chụp nhầm thứ khác) mà chờ lượt sau.
                if not self._check_window_source():
                    self._stop_event.wait(self.poll_interval)
                    continue
                if self.monitor_region:
                    try:
                        # _analyze_frame trả False khi không phân tích được → giữ
                        # nguyên _last_error để UI biết lỗi, không coi là "hết đỏ".
                        if self._analyze_frame(sct):
                            self._last_error = ""
                    except Exception as e:
                        self._last_error = str(e)
                        _log(f"[Vision] Lỗi phân tích frame: {e}")
                        self._vlog(f"LỖI phân tích frame: {e}")

                # Chờ đến lần tiếp theo (có thể bị interrupt bởi stop_event)
                self._stop_event.wait(self.poll_interval)

    # ──────────────────────────────────────────────────────────────────────────
    #   INTERNAL — ANALYSIS
    # ──────────────────────────────────────────────────────────────────────────

    def _analyze_frame(self, sct) -> bool:
        """
        Chụp ảnh và phân tích theo chế độ được chọn.
        Trả True khi phân tích xong, False khi KHÔNG phân tích được (lỗi) —
        caller phải giữ nguyên _last_error thay vì coi là "hết đỏ".
        """
        # 1. Chụp. Cửa sổ đang gắn mà không bị che thì chụp vùng màn hình (đúng những gì
        #    người trực nhìn thấy, đủ mọi lớp). Bị chính ứng dụng này đè lên thì chụp ngầm.
        screenshot, self._pending_shot = self._pending_shot, None
        previous_source = self.capture_source
        self.capture_source = "window" if screenshot is not None else "screen"
        if previous_source and previous_source != self.capture_source:
            self._vlog(f"Đổi cách chụp: {previous_source} → {self.capture_source}")
        if screenshot is None:
            screenshot = sct.grab(self.monitor_region)
            self._learn_compose_trust(screenshot)
        self._last_frame_time = time.time()
        self._track_roi_freeze(screenshot)

        # 2. Convert sang PIL Image (luôn cần cho thumbnail)
        if _PIL_AVAILABLE:
            pil_img = Image.frombytes(
                "RGB",
                (screenshot.width, screenshot.height),
                screenshot.rgb
            )
            # Gửi thumbnail cho UI (discard ảnh cũ nếu queue đầy)
            try:
                # Không bắt buộc dùng LANCZOS, dùng default cho an toàn
                thumb = pil_img.copy()
                if hasattr(Image, 'Resampling'):
                    thumb.thumbnail((_THUMB_W, _THUMB_H), Image.Resampling.LANCZOS)
                else:
                    thumb.thumbnail((_THUMB_W, _THUMB_H))
                
                # Bỏ ảnh cũ nếu còn
                while not self.thumbnail_queue.empty():
                    try:
                        self.thumbnail_queue.get_nowait()
                    except queue.Empty:
                        break
                
                # Cho ảnh mới vào
                self.thumbnail_queue.put_nowait(thumb)
            except Exception as e:
                _log(f"[Vision] Lỗi thumbnail: {e}")
        else:
            pil_img = None

        # 3. Phân tích — trả về list[(cx, cy)] cho từng cụm phát hiện
        #    `analysed` là đúng khung hình đã phân tích, để bước sau ĐỌC LẠI màu
        #    dọc tuyến đang bị cô lập (chỉ chế độ OpenCV mới có hình học tuyến).
        analysed = None
        if self.detection_mode == "simple" and _PIL_AVAILABLE and _NP_AVAILABLE and pil_img:
            clusters = self._analyze_simple(pil_img)
        elif self.detection_mode == "opencv" and _CV2_AVAILABLE:
            clusters = self._analyze_opencv(screenshot)
            analysed = screenshot
        elif _PIL_AVAILABLE and _NP_AVAILABLE and pil_img:
            # Fallback về simple nếu opencv chưa có
            clusters = self._analyze_simple(pil_img)
        else:
            # Không có thư viện phân tích nào → không phải "không có tuyến đứt"
            clusters = None

        # 4. Lỗi phân tích (None) KHÔNG được coi là đã hết đỏ
        if clusters is None:
            self._last_error = "Lỗi phân tích ảnh ROI"
            _log("[Vision] Lỗi phân tích ảnh ROI — bỏ qua lượt quét này.")
            self._vlog("LỖI phân tích ảnh ROI — bỏ qua lượt quét này, không kết luận phục hồi")
            return False

        # 5. Logic báo động theo từng cụm
        self._process_detection(clusters, analysed)
        return True

    def _track_roi_freeze(self, screenshot):
        """Detect when the ROI image remains unchanged for too many scans."""
        if not self.freeze_detection_enabled:
            self._unchanged_scans = 0
            self._is_stuck = False
            self._previous_sample = None
            return
        if not _NP_AVAILABLE:
            return

        try:
            img_np = np.array(screenshot)
            sample = img_np[::_FREEZE_SAMPLE_STEP, ::_FREEZE_SAMPLE_STEP, :3].copy()
        except Exception as e:
            _log(f"[Vision] Không thể lấy mẫu ROI freeze: {e}")
            return

        if self._previous_sample is None or self._previous_sample.shape != sample.shape:
            self._previous_sample = sample
            self._unchanged_scans = 0
            self._is_stuck = False
            return

        changed_pixels = int(np.count_nonzero(np.any(sample != self._previous_sample, axis=2)))
        if changed_pixels <= _MIN_CHANGED_PIXELS:
            self._unchanged_scans += 1
            if self._unchanged_scans >= self.freeze_scan_threshold and not self._is_stuck:
                self._is_stuck = True
                self._trigger_stuck_event(self._unchanged_scans)
        else:
            was_stuck = self._is_stuck
            self._unchanged_scans = 0
            self._is_stuck = False
            if was_stuck:
                self._trigger_recovery_event(
                    "Phần mềm SDH / ROI Vision",
                    "[Vision] ROI đã thay đổi trở lại; phần mềm SDH không còn đứng hình",
                )

        self._previous_sample = sample

    @staticmethod
    def _is_outside_screen(left: int, top: int, width: int, height: int) -> bool:
        """True khi vùng cửa sổ lấn ra ngoài toàn bộ vùng màn hình (phần đó có thể không chụp được)."""
        try:
            metrics = ctypes.windll.user32.GetSystemMetrics
            sx, sy, sw, sh = metrics(76), metrics(77), metrics(78), metrics(79)   # màn hình ảo
        except Exception:
            return False
        return left < sx - 8 or top < sy - 8 or left + width > sx + sw + 8 or top + height > sy + sh + 8

    def capture_report(self) -> str:
        """Tình trạng chụp cửa sổ đang gắn, viết ra chữ để gửi đi khi cần chẩn đoán."""
        lines = [
            f"Thời điểm: {datetime.now():%d/%m/%Y %H:%M:%S}",
            f"Tên đã chọn: {self.target_window_keyword!r}",
            f"Cửa sổ đã chọn: {self.target_window_title!r} (hwnd {self.selected_window_hwnd});"
            f" cửa sổ đang chụp: hwnd {self.target_window_hwnd}",
            f"Vùng chụp: {self.monitor_region}",
            f"Cách chụp lượt gần nhất: {self.capture_source or 'chưa chụp'}",
            f"Bị ứng dụng giám sát che: {self.window_covered} | lấn ngoài màn hình: {self.window_offscreen}"
            f" | chụp ngầm tin được: {self._compose_trusted}",
            f"Lỗi gần nhất: {self._last_error or 'không'}",
        ]
        try:
            metrics = ctypes.windll.user32.GetSystemMetrics
            lines.append(f"Màn hình chính {metrics(0)}x{metrics(1)}; toàn bộ vùng màn hình: góc ({metrics(76)},{metrics(77)})"
                         f" cỡ {metrics(78)}x{metrics(79)}; tỉ lệ {ctypes.windll.user32.GetDpiForSystem() * 100 // 96}%")
        except Exception:
            pass
        if _WIN32GUI_AVAILABLE:
            keyword = (self.target_window_keyword or "").strip().lower()
            order = []
            try:
                win32gui.EnumWindows(lambda hwnd, _: order.append(hwnd) or True, None)
            except Exception:
                pass
            lines.append("Các cửa sổ đang hiện, từ trên xuống (* = khớp tên đã chọn, > = đang chụp, ! = của ứng dụng giám sát; vùng là phần thật sự hiện ra):")
            for hwnd in order:
                try:
                    if not win32gui.IsWindowVisible(hwnd):
                        continue
                    title = win32gui.GetWindowText(hwnd) or ""
                    rect = _visible_rect(hwnd)
                    if rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
                        continue
                    mark = (">" if hwnd == self.target_window_hwnd else "*" if keyword and keyword in title.lower() else " ")
                    own = "!" if _window_pid(hwnd) == os.getpid() else " "
                    hidden = " (ẩn/xuyên)" if _is_see_through(hwnd) else ""
                    small = " (thu nhỏ)" if win32gui.IsIconic(hwnd) else ""
                    lines.append(f" {mark}{own} {rect} pid {_window_pid(hwnd)} [{win32gui.GetClassName(hwnd)}] {title[:70]!r}{hidden}{small}")
                except Exception:
                    continue
        return "\n".join(lines) + "\n"

    def _bound_rect(self):
        """Vùng client của cửa sổ đang gắn theo toạ độ màn hình, hoặc None nếu không gắn/thiếu thư viện."""
        region = self.monitor_region
        if not self.target_window_hwnd or not region or not (self.target_window_keyword or "").strip():
            return None
        if not (_MSS_AVAILABLE and _PIL_AVAILABLE and _WIN32GUI_AVAILABLE):
            return None
        return (region["left"], region["top"],
                region["left"] + region["width"], region["top"] + region["height"])

    def _plan_capture(self) -> str:
        """
        Quyết định cách chụp lượt này cho cửa sổ đang gắn.

        - Ứng dụng giám sát không đè lên: chụp vùng màn hình (đúng những gì người trực
          thấy, đủ mọi lớp) - y như cách làm gốc.
        - Ứng dụng giám sát đang đè lên: chụp ngầm cửa sổ SDH và các cửa sổ khác nằm trên
          nó rồi ghép lại, NHƯNG chỉ khi cách chụp ngầm đã được đối chiếu là giống màn
          hình lúc chưa bị đè.
        Trả chuỗi lý do khi lượt này không thể giám sát (bị đè mà không chụp ngầm được), "" khi ổn.
        """
        self._pending_shot = None
        self._visible_layers = None
        self.window_covered = False
        rect = self._bound_rect()
        if rect is None:
            return ""
        try:
            layers, covered = window_layers(self.target_window_hwnd, rect)
        except Exception:
            return ""
        self.window_covered = covered
        if not covered and not self.window_offscreen:
            self._visible_layers = layers
            return ""
        shot = self._compose_window(self.target_window_hwnd, rect, layers)
        if covered and (shot is None or self._compose_trusted is not True):
            return "cửa sổ SDH đang bị ứng dụng giám sát che, không chụp ngầm được"
        self._pending_shot = shot
        return ""

    def _learn_compose_trust(self, screen_shot):
        """Cửa sổ đang lộ ra: so ảnh chụp ngầm với ảnh màn hình để biết lúc bị che có tin được không."""
        layers = self._visible_layers
        self._visible_layers = None
        rect = self._bound_rect()
        if layers is None or rect is None:
            return
        try:
            composed = self._compose_window(self.target_window_hwnd, rect, layers)
            if composed is None:
                self._compose_trusted = False
                return
            small = (64, 64)
            on_screen = Image.frombytes("RGB", (screen_shot.width, screen_shot.height), screen_shot.rgb)
            hidden = Image.frombytes("RGB", (composed.width, composed.height), composed.rgb)
            diff = ImageChops.difference(on_screen.convert("L").resize(small), hidden.convert("L").resize(small))
            self._compose_trusted = ImageStat.Stat(diff).mean[0] < _COMPOSE_MAX_DIFF
        except Exception:
            self._compose_trusted = False

    @staticmethod
    def _capture_image(hwnd, size=None):
        """Ảnh PIL của vùng client một cửa sổ (đưa về `size` nếu có); None khi hỏng hoặc đen."""
        shot = capture_window_bgra(hwnd)
        if shot is None:
            return None
        width, height, raw = shot
        image = Image.frombuffer("RGB", (width, height), raw, "raw", "BGRX", 0, 1)
        if image.getbbox() is None:
            return None        # vài ứng dụng trả ảnh đen khi bị yêu cầu tự vẽ
        if size and image.size != tuple(size):
            image = image.resize(tuple(size))
        return image

    def _compose_window(self, hwnd, rect, layers):
        """Ghép nền của cửa sổ đang gắn với các cửa sổ khác đang nằm trên nó."""
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        canvas = self._capture_image(hwnd, (width, height))
        if canvas is None:
            return None
        canvas = canvas.copy()
        for layer in layers:
            try:
                origin = win32gui.ClientToScreen(layer, (0, 0))
                client = win32gui.GetClientRect(layer)
                size = (client[2] - client[0], client[3] - client[1])
                if size[0] < 2 or size[1] < 2:
                    continue
                image = self._capture_image(layer, size)
            except Exception:
                continue
            if image is not None:
                canvas.paste(image, (origin[0] - rect[0], origin[1] - rect[1]))
        from mss.screenshot import ScreenShot
        return ScreenShot(bytearray(canvas.tobytes("raw", "BGRX")),
                          {"left": 0, "top": 0, "width": width, "height": height})

    def _refresh_region_from_window(self) -> tuple[bool, str]:
        """Refresh the ROI from the tracked window's client rectangle."""
        if not _WIN32GUI_AVAILABLE:
            return False, "win32gui unavailable"
        keyword = (self.target_window_keyword or "").strip().lower()
        if not keyword:
            return False, "No window keyword"

        matches: list[tuple[int, str]] = []
        areas: dict = {}

        def _enum_cb(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return
                title = win32gui.GetWindowText(hwnd) or ""
                if title and keyword in title.lower():
                    client = win32gui.GetClientRect(hwnd)
                    areas[hwnd] = max(0, client[2] - client[0]) * max(0, client[3] - client[1])
                    matches.append((hwnd, title))
            except Exception:
                return

        try:
            win32gui.EnumWindows(_enum_cb, None)
        except Exception as e:
            return False, f"EnumWindows failed: {e}"

        if not matches:
            self.target_window_hwnd = None
            self.target_window_title = ""
            return False, (f"không còn cửa sổ nào tên '{self.target_window_keyword}' "
                           "(bấm LÀM MỚI DANH SÁCH CỬA SỔ rồi chọn lại)")

        # Một ứng dụng có thể có nhiều cửa sổ cùng tên (khung chính + lớp nổi bên trong):
        # lấy cửa sổ TO NHẤT để có trọn khung, ưu tiên tên trùng khít với tên đã chọn.
        exact = [item for item in matches if item[1].strip().lower() == keyword]
        hwnd, title = max(exact or matches, key=lambda item: areas.get(item[0], 0))
        self.selected_window_hwnd = hwnd
        try:
            hwnd = front_surface(hwnd)     # cửa sổ không tên đang phủ lên và hiện nội dung thật
        except Exception:
            pass
        try:
            if win32gui.IsIconic(hwnd):
                # Cửa sổ thu nhỏ: client rect vẫn còn nhưng không hiển thị nội dung
                self.target_window_hwnd = hwnd
                self.target_window_title = title
                return False, "Cửa sổ đang bị thu nhỏ"
        except Exception:
            pass
        try:
            left_top = win32gui.ClientToScreen(hwnd, (0, 0))
            rect = win32gui.GetClientRect(hwnd)
            width = max(0, rect[2] - rect[0])
            height = max(0, rect[3] - rect[1])
        except Exception as e:
            return False, f"GetClientRect failed: {e}"

        if width < 20 or height < 20:
            return False, f"cửa sổ quá nhỏ ({width}x{height})"

        if hwnd != self.target_window_hwnd:
            self._compose_trusted = None       # cửa sổ khác: phải đối chiếu lại
        self.target_window_hwnd = hwnd
        self.target_window_title = title
        self.window_offscreen = self._is_outside_screen(left_top[0], left_top[1], width, height)
        self.monitor_region = {
            "top": left_top[1],
            "left": left_top[0],
            "width": width,
            "height": height,
        }
        return True, title

    def _check_window_source(self) -> bool:
        """
        Kiểm tra cửa sổ nguồn trước mỗi lượt quét.
        Trả True nếu còn giám sát được (hoặc không gắn theo cửa sổ),
        False nếu mất cửa sổ — caller phải bỏ qua lượt quét này.
        """
        if not (self.target_window_keyword or "").strip():
            return True

        ok, detail = self._refresh_region_from_window()
        if ok:
            blocked = self._plan_capture()
            if blocked:
                ok, detail = False, blocked
        if not ok:
            self._source_fail_count += 1
            self._last_error = f"Mất cửa sổ SDH: {detail}"
            if self._source_fail_count >= _SOURCE_FAIL_LIMIT and not self._source_lost:
                self._source_lost = True
                _log(f"[Vision] MẤT CỬA SỔ SDH: {detail} — đang không giám sát được.")
                self._vlog(f"MẤT CỬA SỔ SDH: {detail} — không giám sát được "
                           f"(sau {self._source_fail_count} lượt thất bại)")
                if self.on_sdh_event:
                    ev = {
                        "time":       datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                        "node":       "Phần mềm SDH / ROI Vision",
                        "message":    f"[Vision] Không chụp được cửa sổ SDH ({detail}); đang không giám sát được",
                        "event_type": TYPE_SDH_STUCK,
                        "severity":   "Critical",
                    }
                    self.on_sdh_event([ev])
            return False

        self._source_fail_count = 0
        if self._source_lost:
            self._source_lost = False
            _log("[Vision] Đã thấy lại cửa sổ SDH — tiếp tục giám sát.")
            self._vlog("Đã thấy lại cửa sổ SDH — tiếp tục giám sát")
            self._trigger_recovery_event(
                "Phần mềm SDH / ROI Vision",
                "[Vision] Đã thấy lại cửa sổ SDH; tiếp tục giám sát",
            )
        return True

    def _analyze_simple(self, pil_img: "Image.Image"):
        """
        Phát hiện màu đỏ bằng Numpy (tối ưu hiệu năng cực cao).
        Trả về list[(cx, cy)] — Simple mode coi toàn ROI là 1 cụm tại (0, 0).
        Trả về None khi có ngoại lệ (lỗi phân tích, KHÔNG phải "không có tuyến đứt").
        """
        try:
            img_arr = np.array(pil_img)
            r = img_arr[:, :, 0].astype(np.int16)
            g = img_arr[:, :, 1].astype(np.int16)
            b = img_arr[:, :, 2].astype(np.int16)

            mask = (r >= self.red_threshold) & (r > g + 15) & (r > b - 40)
            red_pixels = np.sum(mask)
            total_pixels = img_arr.shape[0] * img_arr.shape[1]
            red_ratio = red_pixels / total_pixels if total_pixels > 0 else 0

            is_red = (red_pixels >= 30) and (red_ratio > 0.008)

            if is_red:
                _log(f"[Vision/Simple] ⚠️  RED DETECTED: {red_pixels} px ({red_ratio*100:.2f}%)")

            # Simple mode không xác định được vị trí cụm, dùng (0, 0) làm đại diện
            return [(0, 0)] if is_red else []

        except Exception as e:
            _log(f"[Vision/Simple] Lỗi phân tích Numpy: {e}")
            self._vlog(f"LỖI phân tích Simple: {e}")
            return None

    def _analyze_opencv(self, screenshot):
        """
        Phát hiện đường thẳng màu đỏ bằng OpenCV Hough Line.
        Xử lý chặt hơn để tránh false positive.
        Trả về None khi có ngoại lệ (lỗi phân tích, KHÔNG phải "không có tuyến đứt").
        """
        try:
            img_np  = np.array(screenshot)
            img_bgr = cv2.cvtColor(img_np, cv2.COLOR_BGRA2BGR)
            hsv     = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)

            # Chỉ nhận ĐỎ TƯƠI của tuyến đứt. Tỉnh tô đỏ sẫm/mận trên bản đồ
            # (V 110-160) và các pixel viền trộn xanh-với-đỏ-sẫm của một tuyến
            # XANH chạy qua vùng đó đều có V thấp: mask cũ (V >= 80) nhận chúng
            # thành "đường đỏ" nên báo động giả. Xem _RED_MIN_VALUE ở đầu file.
            lower_red_1 = np.array([_RED_HUE_LOW[0],  _RED_MIN_SAT, _RED_MIN_VALUE])
            upper_red_1 = np.array([_RED_HUE_LOW[1],  255, 255])
            lower_red_2 = np.array([_RED_HUE_HIGH[0], _RED_MIN_SAT, _RED_MIN_VALUE])
            upper_red_2 = np.array([_RED_HUE_HIGH[1], 255, 255])

            mask1 = cv2.inRange(hsv, lower_red_1, upper_red_1)
            mask2 = cv2.inRange(hsv, lower_red_2, upper_red_2)
            mask  = cv2.bitwise_or(mask1, mask2)
            raw_mask = mask.copy()      # trước khi nối/làm dày: dùng để đo độ liền của tuyến

            # KHONG dung MORPH_OPEN (co truoc) vi no xoa mat duong do manh 1-2px.
            # Thay bang MORPH_CLOSE (noi doan dut) + dilate (lam day duong manh)
            # de Canny/Hough bat duoc.
            kernel = np.ones((3, 3), np.uint8)
            mask   = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=1)
            mask   = cv2.dilate(mask, kernel, iterations=1)
            
            # Chụp ảnh ROI debug lần đầu nếu chưa có
            debug_path = os.path.join(self._log_dir, "roi_debug_shot.png")
            if not os.path.exists(debug_path):
                cv2.imwrite(debug_path, img_bgr)

            # Chạy dò đường thẳng (HoughLinesP)
            edges = cv2.Canny(mask, 50, 150, apertureSize=3)
            lines = cv2.HoughLinesP(
                edges, 1, np.pi / 180,
                threshold=30,              # Ha xuong 30 de bat duoc tuyen do ngan/manh
                minLineLength=self.min_line_length,
                maxLineGap=_MAX_LINE_GAP,
            )

            if lines is None:
                return []

            # Giữ lại các đoạn đủ dài
            segments = [
                tuple(int(v) for v in l[0])
                for l in lines if _line_length(l[0]) >= self.min_line_length
            ]
            if not segments:
                return []

            # Gộp theo TỪNG ĐƯỜNG THẲNG (không gộp theo vùng liền nhau): hai tuyến
            # cắt nhau hoặc chung một node vẫn là hai tuyến riêng. Cách cũ vẽ dày
            # rồi lấy contour làm các tuyến chạm nhau dính thành một khối và bị
            # loại hết, tức là node rớt (mọi tuyến nối vào nó đỏ) thì không báo gì.
            detected = []
            kept_segments = []
            for seg in _group_segments(segments):
                if _seg_length(seg) < self.min_line_length:
                    continue
                # Loại dòng chữ: các mảnh đỏ rời rạc bị Hough nối lại thành "đường".
                if self._line_coverage(raw_mask, seg) < _MIN_LINE_COVERAGE:
                    continue
                # Loại cạnh của khung vuông viền đỏ (biểu tượng node đang cảnh báo).
                if self._is_box_edge(raw_mask, seg):
                    continue
                # Loại mép của khối đỏ đặc (nút bấm, ô chữ): đỏ dày ở một bên.
                if self._side_thickness(mask, seg) > _MAX_SIDE_THICKNESS:
                    continue
                x1, y1, x2, y2 = seg
                detected.append(((x1 + x2) // 2, (y1 + y2) // 2, x1, y1, x2, y2))
                kept_segments.append(seg)

            if detected:
                _log(f"[Vision/OpenCV] Phát hiện {len(detected)} tuyến đỏ: {kept_segments}")
                self._vlog(f"Thấy {len(detected)} tuyến đỏ trong ảnh: {kept_segments}")
            # Giữ khung hình này lại; ảnh debug chỉ được ghi ra đĩa khi có báo động
            # MỚI (xem _save_incident_image), không ghi mỗi lượt quét.
            self._pending_debug = (img_bgr, kept_segments)

            return detected

        except Exception as e:
            _log(f"[Vision/OpenCV] Lỗi phân tích: {e}")
            self._vlog(f"LỖI phân tích OpenCV: {e}")
            return None

    def _save_incident_image(self):
        """Ghi ảnh ROI lúc vừa có báo động mới: bản có đánh dấu và bản RAW.

        Bản đánh dấu (incident_<t>.png) vẽ đè lên chính tuyến nên không đọc lại
        được màu tuyến; bản RAW (incident_<t>_raw.png) giữ nguyên ảnh gốc.
        """
        pending = getattr(self, "_pending_debug", None)
        if not pending or not _CV2_AVAILABLE:
            return
        try:
            img_bgr, segments = pending
            stamp = int(time.time())
            debug_img = img_bgr.copy()
            for (x1, y1, x2, y2) in segments:
                cv2.line(debug_img, (x1, y1), (x2, y2), (255, 255, 0), 2)
                cv2.circle(debug_img, (x1, y1), 6, (255, 255, 0), 2)
                cv2.circle(debug_img, (x2, y2), 6, (255, 255, 0), 2)
            cv2.imwrite(os.path.join(self._log_dir, f"incident_{stamp}.png"), debug_img)
            cv2.imwrite(os.path.join(self._log_dir, f"incident_{stamp}_raw.png"), img_bgr)
        except Exception as e:
            _log(f"[Vision] Không lưu được ảnh sự cố: {e}")

    def _save_recovery_image(self):
        """Ghi ảnh ROI KHÔNG đánh dấu lúc tuyến phục hồi (recovery_<t>_raw.png)."""
        pending = getattr(self, "_pending_debug", None)
        if not pending or not _CV2_AVAILABLE:
            return
        try:
            img_bgr = pending[0]
            cv2.imwrite(os.path.join(self._log_dir, f"recovery_{int(time.time())}_raw.png"), img_bgr)
        except Exception as e:
            _log(f"[Vision] Không lưu được ảnh phục hồi: {e}")

    @staticmethod
    def _colour_masks(frame):
        """(mask đỏ tươi, mask xanh lá) của một khung hình mss; None khi không đọc được."""
        if frame is None or not (_CV2_AVAILABLE and _NP_AVAILABLE):
            return None
        try:
            img_np = np.array(frame)
            if img_np.ndim != 3 or img_np.shape[2] < 3:
                return None
            img_bgr = (cv2.cvtColor(img_np, cv2.COLOR_BGRA2BGR)
                       if img_np.shape[2] == 4 else img_np[:, :, :3])
            hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
            red = cv2.bitwise_or(
                cv2.inRange(hsv, np.array([_RED_HUE_LOW[0], _RED_MIN_SAT, _RED_MIN_VALUE]),
                            np.array([_RED_HUE_LOW[1], 255, 255])),
                cv2.inRange(hsv, np.array([_RED_HUE_HIGH[0], _RED_MIN_SAT, _RED_MIN_VALUE]),
                            np.array([_RED_HUE_HIGH[1], 255, 255])),
            )
            green = cv2.inRange(hsv, np.array([_GREEN_HUE[0], _GREEN_MIN_SAT, _GREEN_MIN_VAL]),
                                np.array([_GREEN_HUE[1], 255, 255]))
            return red, green
        except Exception as e:
            _log(f"[Vision] Không đọc được màu khung hình: {e}")
            return None

    @staticmethod
    def _line_colour(masks, seg):
        """Đọc màu của một tuyến trong ảnh: ("red"|"green"|"unreadable", mô tả).

        Bỏ ~15px ở mỗi đầu (chỗ biểu tượng node), lấy mẫu dọc phần còn lại, mỗi vị
        trí soi cả dải ±3px ngang tuyến. Trả (None, "") khi không có khung hình
        hoặc tuyến quá ngắn để lấy mẫu (khi đó dùng lại luật cũ).
        """
        if not masks:
            return None, ""
        red_mask, green_mask = masks
        x1, y1, x2, y2 = seg
        length = _seg_length(seg)
        if length < 1:
            return None, ""
        skip = min(float(_READ_END_SKIP_PX), length * 0.2)
        usable = length - 2 * skip
        if usable < 2:
            return None, ""
        count = max(2, int(usable))
        positions = np.linspace(skip, length - skip, count)
        ux, uy = (x2 - x1) / length, (y2 - y1) / length
        nx, ny = -uy, ux
        xs = x1 + ux * positions
        ys = y1 + uy * positions
        height, width = red_mask.shape[:2]
        red_hit = np.zeros(count, dtype=bool)
        green_hit = np.zeros(count, dtype=bool)
        for offset in range(-_READ_CROSS_BAND_PX, _READ_CROSS_BAND_PX + 1):
            xi = np.clip(np.round(xs + nx * offset).astype(int), 0, width - 1)
            yi = np.clip(np.round(ys + ny * offset).astype(int), 0, height - 1)
            red_hit |= red_mask[yi, xi] > 0
            green_hit |= green_mask[yi, xi] > 0
        red_fraction, green_fraction = float(red_hit.mean()), float(green_hit.mean())
        detail = f"đỏ {red_fraction:.2f} / xanh {green_fraction:.2f}"
        if red_fraction >= _READ_MIN_FRACTION:
            return "red", detail
        if green_fraction >= _READ_MIN_FRACTION:
            return "green", detail
        return "unreadable", detail

    @staticmethod
    def _line_read_vi(state: str) -> str:
        return {"red": "CÒN ĐỎ", "green": "ĐÃ XANH", "unreadable": "KHÔNG ĐỌC ĐƯỢC"}.get(state, state)

    @staticmethod
    def _line_coverage(raw_mask, seg, half_width: int = 4) -> float:
        """Tỉ lệ (0..1) chiều dài đoạn thẳng có màu đỏ trong phạm vi ±half_width px."""
        x1, y1, x2, y2 = seg
        length = _seg_length(seg)
        if length < 1:
            return 0.0
        count = max(2, int(length))
        xs = np.linspace(x1, x2, count)
        ys = np.linspace(y1, y2, count)
        nx, ny = -(y2 - y1) / length, (x2 - x1) / length
        height, width = raw_mask.shape[:2]
        hit = np.zeros(count, dtype=bool)
        for offset in range(-half_width, half_width + 1):
            xi = np.clip(np.round(xs + nx * offset).astype(int), 0, width - 1)
            yi = np.clip(np.round(ys + ny * offset).astype(int), 0, height - 1)
            hit |= raw_mask[yi, xi] > 0
        return float(hit.mean())

    @staticmethod
    def _is_box_edge(raw_mask, seg, max_length: int = 90, reach: int = 12) -> bool:
        """Đoạn ngắn nằm ngang/dọc có phải là một cạnh của khung vuông viền đỏ không.

        Cạnh của khung có hình chữ L ở CẢ HAI đầu, cùng quay về một phía (hai cạnh
        bên của khung). Tuyến thật nối hai node viền đỏ thì chạm vào giữa cạnh
        của biểu tượng, tức là hình chữ T (đỏ ở cả hai phía) nên không bị loại.
        """
        length = _seg_length(seg)
        if length < 1 or length > max_length:
            return False
        angle = _seg_angle(seg)
        if min(_angle_diff(angle, 0.0), _angle_diff(angle, 90.0)) > 8.0:
            return False

        x1, y1, x2, y2 = seg
        ux, uy = (x2 - x1) / length, (y2 - y1) / length
        nx, ny = -uy, ux
        height, width = raw_mask.shape[:2]

        def red_run(px, py, sign) -> int:
            """Số điểm đỏ dọc theo hướng vuông góc tính từ đầu mút (dung sai ±4px dọc trục)."""
            count = 0
            for k in range(4, 4 + reach):
                for along in range(-4, 5):
                    x = int(round(px + nx * sign * k + ux * along))
                    y = int(round(py + ny * sign * k + uy * along))
                    if 0 <= x < width and 0 <= y < height and raw_mask[y, x] > 0:
                        count += 1
                        break
            return count

        need = int(reach * 0.75)
        for sign in (1, -1):
            corner_both_ends = True
            for (px, py) in ((x1, y1), (x2, y2)):
                same, other = red_run(px, py, sign), red_run(px, py, -sign)
                # Viền khung dày vài px nên phía ngoài vẫn có thể dính 3–5 điểm đỏ:
                # chỉ cần lệch rõ về một phía (chữ L), không đòi phía kia phải trống.
                if not (same >= need and other <= need - 3):
                    corner_both_ends = False
                    break
            if corner_both_ends:
                return True
        return False

    @staticmethod
    def _side_thickness(mask, seg) -> float:
        """Độ dày trung bình (px) của màu đỏ nằm LỆCH một bên đoạn thẳng, lấy bên lớn hơn.

        Tuyến (kể cả cáp vẽ dày ~10px) gần như không có đỏ ngoài lõi; mép của một
        khối đỏ đặc thì có đỏ dày suốt một bên.
        """
        x1, y1, x2, y2 = seg
        length = _seg_length(seg)
        if length < 1:
            return 0.0
        nx, ny = -(y2 - y1) / length, (x2 - x1) / length
        band, core = 20, 4          # dải rộng 20px, bắt đầu cách tâm đường 4px
        offset = core + band / 2
        worst = 0.0
        for sign in (1, -1):
            ox, oy = nx * sign * offset, ny * sign * offset
            side = np.zeros_like(mask)
            cv2.line(
                side,
                (int(round(x1 + ox)), int(round(y1 + oy))),
                (int(round(x2 + ox)), int(round(y2 + oy))),
                255, band,
            )
            red = cv2.countNonZero(cv2.bitwise_and(mask, side))
            worst = max(worst, red / length)
        return worst

    # ──────────────────────────────────────────────────────────────────────────
    #   INTERNAL — ALERT LOGIC
    # ──────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _as_segment(cluster) -> tuple:
        """Chuẩn hoá một kết quả phát hiện về đoạn thẳng (x1, y1, x2, y2).

        Nhận (cx, cy) — cụm dạng điểm của chế độ Simple; (cx, cy, x1, y1, x2, y2)
        — tuyến của chế độ OpenCV; hoặc sẵn (x1, y1, x2, y2).
        """
        values = tuple(int(v) for v in cluster)
        if len(values) == 2:
            return (values[0], values[1], values[0], values[1])
        if len(values) == 6:
            return values[2:]
        return values[:4]

    def _match_line(self, det):
        """Tìm tuyến đang theo dõi mà `det` thuộc về; None nếu là tuyến mới."""
        best, best_score = None, 0.0
        det_len = _seg_length(det)
        det_mid = ((det[0] + det[2]) / 2, (det[1] + det[3]) / 2)
        for line in self._lines:
            seg = line["seg"]
            if det_len < 5 or _seg_length(seg) < 5:
                # Cụm dạng điểm: so theo khoảng cách tâm.
                mid = ((seg[0] + seg[2]) / 2, (seg[1] + seg[3]) / 2)
                dist = math.hypot(det_mid[0] - mid[0], det_mid[1] - mid[1])
                score = 1.0 - dist / _POINT_MATCH_DIST if dist < _POINT_MATCH_DIST else 0.0
            elif _collinear(seg, det, _TRACK_ANGLE_TOL, _TRACK_PERP_TOL):
                score = _overlap_fraction(seg, det)
                if score < _TRACK_MIN_OVERLAP:
                    score = 0.0
            else:
                score = 0.0
            if score > best_score:
                best, best_score = line, score
        return best

    def tracked_lines(self) -> list:
        """Bản sao danh sách tuyến đang theo dõi (cho giao diện và test)."""
        with self._state_lock:
            return [dict(line) for line in self._lines]

    def _process_detection(self, clusters: list, frame=None):
        """
        Theo dõi từng tuyến đỏ và quyết định báo động.

        Nguyên tắc: mỗi tuyến đứt chỉ báo MỘT lần rồi bị cô lập (im lặng) suốt
        thời gian nó còn đứt. Tuyến bị cô lập chỉ được gỡ khi ĐỌC ĐƯỢC nó đã
        XANH trở lại đủ _CLUSTER_MISS_LIMIT lượt liên tiếp: không thấy đỏ trong
        ảnh KHÔNG còn nghĩa là đã phục hồi, vì Hough có thể bỏ sót tuyến hoặc
        cửa sổ bị che. `frame` là đúng khung hình đã phân tích (chế độ OpenCV);
        không có khung hình (chế độ Simple / frame=None) thì giữ luật cũ: vắng
        đủ _CLUSTER_MISS_LIMIT lượt quét là phục hồi.
        """
        detections = [self._as_segment(c) for c in (clusters or [])]
        newly_alarmed = 0
        active_seen = False
        recovered = 0             # số tuyến gỡ cô lập vì XÁC NHẬN đã phục hồi
        dropped_unreadable = 0    # số tuyến bỏ theo dõi vì mãi không đọc được màu
        masks = self._colour_masks(frame)
        adopt_window = (self._adopting_restart
                        and self._scans_since_start <= self.confirm_scans + _RESTART_ADOPT_EXTRA_SCANS)

        with self._state_lock:
            self._scans_since_start += 1
            seen_ids = set()
            for det in detections:
                line = self._match_line(det)
                if line is None:
                    line = {"seg": det, "seen": 0, "missing": 0, "alarmed": False,
                            "green_scans": 0, "unreadable_since": None, "last_read": None}
                    self._lines.append(line)
                    self._vlog(f"Tuyến ứng viên tại {det} — cần {self.confirm_scans} lượt xác nhận")
                elif _seg_length(line["seg"]) >= 5 and _seg_length(det) >= 5:
                    # Cùng tuyến: nới phạm vi đã biết nếu lần này thấy dài hơn.
                    line["seg"] = _merge_segments(line["seg"], det)
                seen_ids.add(id(line))

            survivors = []
            for line in self._lines:
                if id(line) in seen_ids:
                    line["seen"] += 1
                    line["missing"] = 0
                    line["green_scans"] = 0
                    line["unreadable_since"] = None
                    line["last_read"] = "seen"
                    if not line["alarmed"] and line["seen"] >= self.confirm_scans:
                        line["alarmed"] = True
                        if adopt_window:
                            # Khởi động lại khi tuyến còn đứt: nhận lại, không báo lại.
                            _log(f"[Vision] Nhận lại tuyến đang cô lập sau khi khởi động lại: {line['seg']}")
                            self._vlog(f"{line['seg']}: nhận lại tuyến đang cô lập sau khi khởi động lại "
                                       f"(lượt {line['seen']} sau khi khởi động lại) — KHÔNG báo động lại, "
                                       f"không lưu ảnh sự cố")
                        else:
                            newly_alarmed += 1
                            _log(f"[Vision] ⚠️  Tuyến MỚI đứt tại {line['seg']} — báo động một lần rồi cô lập.")
                            self._vlog(f"BÁO ĐỘNG: tuyến đứt tại {line['seg']} (xác nhận {line['seen']} lượt)")
                    if line["alarmed"]:
                        active_seen = True
                    survivors.append(line)
                    continue

                # Không thấy tuyến trong ảnh lượt này.
                line["missing"] += 1
                if not line["alarmed"]:
                    continue    # ứng viên chưa đủ lượt xác nhận mà đã mất: bỏ, không báo

                state, detail = self._line_colour(masks, line["seg"])
                if state is None:
                    # Không có khung hình để đọc màu: giữ luật cũ.
                    if line["missing"] < _CLUSTER_MISS_LIMIT:
                        survivors.append(line)
                    else:
                        self._vlog(f"Gỡ cô lập tuyến {line['seg']}: vắng {line['missing']} lượt "
                                   f"(không có khung hình để đọc màu — luật cũ)")
                        recovered += 1
                    continue

                if line["last_read"] != state:
                    line["last_read"] = state
                    self._vlog(f"Tuyến cô lập {line['seg']} không thấy trong ảnh — đọc được: "
                               f"{self._line_read_vi(state)} ({detail})")

                if state == "green":
                    line["green_scans"] += 1
                    line["unreadable_since"] = None
                    if line["green_scans"] >= _CLUSTER_MISS_LIMIT:
                        _log(f"[Vision] OK: tuyến tại {line['seg']} đã đọc được XANH trở lại — gỡ cô lập.")
                        self._vlog(f"PHỤC HỒI: tuyến {line['seg']} đọc được ĐÃ XANH "
                                   f"{line['green_scans']} lượt liên tiếp ({detail})")
                        recovered += 1
                    else:
                        survivors.append(line)
                elif state == "red":
                    # Vẫn đỏ dù Hough không thấy: tuyến vẫn đứt, không phải phục hồi.
                    line["green_scans"] = 0
                    line["unreadable_since"] = None
                    survivors.append(line)
                else:
                    # Che khuất / nội dung khác / ảnh trắng: giữ cô lập, không báo gì.
                    line["green_scans"] = 0
                    if line["unreadable_since"] is None:
                        line["unreadable_since"] = time.time()
                    waited = time.time() - line["unreadable_since"]
                    if waited >= _UNREADABLE_DROP_SECONDS:
                        _log(f"[Vision] Bỏ theo dõi tuyến tại {line['seg']}: không đọc được màu suốt "
                             f"{int(waited // 60)} phút — KHÔNG báo phục hồi.")
                        self._vlog(f"BỎ THEO DÕI: tuyến {line['seg']} không đọc được màu suốt "
                                   f"{int(waited // 60)} phút ({detail}) — không phát event phục hồi")
                        dropped_unreadable += 1
                    else:
                        survivors.append(line)

            self._lines = survivors
            active = sum(1 for line in self._lines if line["alarmed"])

        self._incident_count = active
        self._clear_count = 0 if active_seen else self._clear_count + 1

        if newly_alarmed:
            self._is_currently_down = True
            self._save_incident_image()
            self._trigger_down_event(active)
        elif active == 0 and self._is_currently_down:
            if recovered and not dropped_unreadable:
                self._is_currently_down = False
                _log("[Vision] OK: SDH line recovered. Alert cleared.")
                self._vlog("KẾT THÚC SỰ CỐ: tuyến cuối cùng đã đọc được XANH trở lại — phát event phục hồi")
                self._save_recovery_image()
                self._trigger_recovery_event(
                    "Tuyến Truyền Dẫn (SDH)",
                    "[Vision] Tuyến SDH đã trở lại bình thường",
                )
            elif dropped_unreadable:
                # Không hề thấy tuyến phục hồi: im lặng, không phát event phục hồi.
                self._is_currently_down = False
                _log("[Vision] Hết tuyến cô lập nhưng KHÔNG xác nhận phục hồi (không đọc được màu) — im lặng.")
                self._vlog("KẾT THÚC SỰ CỐ (im lặng): tuyến cuối cùng bị bỏ theo dõi vì không đọc "
                           "được màu — không phát event phục hồi")
            elif masks is not None:
                # Có khung hình mà không còn tuyến nào để đọc màu: chỉ xảy ra sau khi
                # khởi động lại / chọn lại ROI mà không nhận lại được tuyến nào. Không
                # biết nó đã xanh chưa ⇒ hết thời gian nhận lại thì kết thúc IM LẶNG,
                # tuyệt đối không suy ra "phục hồi" từ việc vắng mặt.
                if not adopt_window:
                    self._is_currently_down = False
                    self._vlog("KẾT THÚC SỰ CỐ (im lặng): khởi động lại xong không nhận lại được "
                               "tuyến nào — không phát event phục hồi")
            elif self._clear_count >= _CLUSTER_MISS_LIMIT:
                # Không có khung hình để đọc màu (chế độ Simple / frame=None): luật cũ.
                self._is_currently_down = False
                _log("[Vision] OK: SDH line recovered. Alert cleared.")
                self._vlog("KẾT THÚC SỰ CỐ: vắng mặt đủ lượt (không có khung hình để đọc màu — "
                           "luật cũ của chế độ Simple)")
                self._save_recovery_image()
                self._trigger_recovery_event(
                    "Tuyến Truyền Dẫn (SDH)",
                    "[Vision] Tuyến SDH đã trở lại bình thường",
                )

    def _trigger_down_event(self, line_count: int = 1):
        """Phát sinh event SDH Down và gọi callback."""
        _log(f"[Vision] ALERT: Detected {line_count} broken line(s) on map!")
        if self.on_sdh_event:
            ev = {
                "time":       datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                "node":       "Tuyến Truyền Dẫn (SDH)",
                "message":    f"[Vision] Phát hiện {line_count} tuyến đứt trên bản đồ VNC",
                "event_type": "SDH_DOWN",
                "severity":   "Critical",
            }
            self.on_sdh_event([ev])

    def _trigger_stuck_event(self, scan_count: int):
        """Emit event when the ROI looks frozen for too many scans."""
        _log(f"[Vision] ROI không thay đổi suốt {scan_count} lượt quét, nghi treo SDH.")
        if self.on_sdh_event:
            ev = {
                "time":       datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                "node":       "Phần mềm SDH / ROI Vision",
                "message":    f"[Vision] ROI không đổi trong {scan_count} lượt quét, nghi phần mềm SDH bị treo",
                "event_type": TYPE_SDH_STUCK,
                "severity":   "Critical",
            }
            self.on_sdh_event([ev])

    def _trigger_recovery_event(self, node: str, message: str):
        """Phát sinh event phục hồi để UI đóng đúng cảnh báo Vision tương ứng."""
        if self.on_sdh_event:
            ev = {
                "time":       datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                "node":       node,
                "message":    message,
                "event_type": TYPE_UP,
                "severity":   "Restored",
            }
            self.on_sdh_event([ev])
