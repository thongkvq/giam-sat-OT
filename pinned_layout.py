"""
pinned_layout.py
=============================
Logic bố cục/sắp xếp THUẦN PYTHON cho khung "SỰ CỐ ĐANG DIỄN RA".

Không import tkinter/customtkinter để có thể test trên máy không có GUI
(xem tests/test_pinned_layout.py). ui_dashboard.py chỉ gọi lại các hàm ở đây.
"""

import math
import re
from datetime import datetime

# Loại sự cố được coi là nghiêm trọng (ưu tiên hiển thị lên đầu khung pin).
CRITICAL_TYPES = ("NODE_DOWN", "SDH_DOWN", "SDH_STUCK")

# Thời gian trong entry thường có dạng "dd/mm/YYYY HH:MM:SS", đôi khi thiếu giây.
_TIME_FORMATS = ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M")

# Tìm HH:MM đầu tiên trong chuỗi thời gian bất kỳ.
_CLOCK_RE = re.compile(r"\d{1,2}:\d{2}")


def _get(entry, field, default=None):
    """Đọc field từ entry (dict) một cách an toàn."""
    if isinstance(entry, dict):
        return entry.get(field, default)
    return default


def _types_of(entry):
    """Trả về tập loại sự cố của entry (rỗng nếu thiếu)."""
    types = _get(entry, "types")
    return types if types else set()


def _is_critical(types):
    return any(t in types for t in CRITICAL_TYPES)


def _parse_time(raw):
    """Parse 'dd/mm/YYYY HH:MM:SS' hoặc 'dd/mm/YYYY HH:MM'; None nếu không parse được."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _recency_key(entry):
    """Khoá sắp xếp theo thời gian GIẢM dần; không parse được -> cũ nhất (cuối)."""
    parsed = _parse_time(_get(entry, "time", ""))
    if parsed is None:
        return float("inf")
    return -parsed.timestamp()


def sort_entries(entries):
    """Sắp xếp entry cho khung sự cố.

    - status "down" trước, "recovered" sau.
    - trong nhóm down: có loại nghiêm trọng (CRITICAL_TYPES) trước.
    - cùng nhóm: mới nhất trước; thời gian không parse được coi là cũ nhất.
    - sắp xếp ổn định (sorted của Python).
    """
    def key(entry):
        is_down = _get(entry, "status") == "down"
        critical_rank = 0 if (is_down and _is_critical(_types_of(entry))) else 1
        return (0 if is_down else 1, critical_rank, _recency_key(entry))

    return sorted(entries, key=key)


def summary_text(entries):
    """Chuỗi tổng hợp cho nhãn cạnh tiêu đề khung sự cố.

    Chỉ đếm entry status "down":
      node = có NODE_DOWN; sdh = có SDH_DOWN/SDH_STUCK (và không có NODE_DOWN);
      port = còn lại. Nhóm bằng 0 bị bỏ khỏi chuỗi.
    """
    items = list(entries)
    if not items:
        return ""

    node = sdh = port = 0
    for entry in items:
        if _get(entry, "status") != "down":
            continue
        types = _types_of(entry)
        if "NODE_DOWN" in types:
            node += 1
        elif ("SDH_DOWN" in types) or ("SDH_STUCK" in types):
            sdh += 1
        else:
            port += 1

    total = node + sdh + port
    if total == 0:
        return "ĐÃ PHỤC HỒI"

    parts = ["ĐANG TỒN TẠI {}".format(total)]
    if node:
        parts.append("NODE {}".format(node))
    if sdh:
        parts.append("SDH {}".format(sdh))
    if port:
        parts.append("CỔNG {}".format(port))
    return " · ".join(parts)


def column_count(n_entries, panel_width_px):
    """2 cột khi có nhiều hơn 6 sự cố VÀ khung đủ rộng (>= 460 px), ngược lại 1 cột."""
    try:
        n = int(n_entries)
        width = int(panel_width_px)
    except (TypeError, ValueError):
        return 1
    if n > 6 and width >= 460:
        return 2
    return 1


def band_columns(width_px, min_chip_px=250, max_cols=6):
    """Số cột ô sự cố vừa với bề rộng dải ngang (tối thiểu 1, tối đa max_cols)."""
    try:
        width = int(width_px)
    except (TypeError, ValueError):
        return 1
    try:
        min_chip = int(min_chip_px)
    except (TypeError, ValueError):
        return 1
    try:
        limit = int(max_cols)
    except (TypeError, ValueError):
        return 1
    if min_chip < 1:
        min_chip = 1
    if limit < 1:
        limit = 1
    return max(1, min(limit, width // min_chip))


def band_visible_rows(n_entries, cols, max_rows=4):
    """Số hàng ô cần hiện trong dải trước khi phải cuộn (0 khi không có sự cố)."""
    try:
        n = int(n_entries)
    except (TypeError, ValueError):
        return 0
    if n <= 0:
        return 0
    try:
        c = int(cols)
    except (TypeError, ValueError):
        c = 1
    if c < 1:
        c = 1
    try:
        limit = int(max_rows)
    except (TypeError, ValueError):
        limit = 1
    if limit < 1:
        limit = 1
    return min(limit, int(math.ceil(n / float(c))))


def short_time(time_str):
    """Lấy HH:MM đầu tiên trong chuỗi thời gian; '' nếu không có."""
    if not isinstance(time_str, str):
        return ""
    match = _CLOCK_RE.search(time_str)
    return match.group(0) if match else ""


def short_label(types):
    """Nhãn ngắn cho chế độ 2 cột (theo đúng thứ tự ưu tiên)."""
    types = types or ()
    if "MONITOR_LOST" in types:
        return "MẤT GIÁM SÁT"
    if "SDH_STUCK" in types:
        return "SDH TREO"
    if "SDH_DOWN" in types:
        return "SDH ĐỨT"
    if "NODE_DOWN" in types:
        return "NODE"
    if "INTERFACE_DOWN" in types:
        return "CỔNG"
    return "SỰ CỐ"


def recovery_label(types):
    """Nhãn lúc mục ghim ĐÃ PHỤC HỒI, riêng cho SDH: "SDH UP" (tuyến) /
    "SDH SCREEN UP" (màn hình ROI) và cho cảnh báo mất giám sát: "GIÁM SÁT LẠI";
    None khi không phải hai loại đó — giao diện dùng chữ chung ("ĐÃ UP" /
    "ĐÃ PHỤC HỒI") như trước."""
    types = types or ()
    if "MONITOR_LOST" in types:
        return "GIÁM SÁT LẠI"
    if "SDH_STUCK" in types:
        return "SDH SCREEN UP"
    if "SDH_DOWN" in types:
        return "SDH UP"
    return None


def thumbnail_size(container_w, container_h, aspect=500 / 310):
    """Kích thước ảnh xem trước lớn nhất vừa khung, giữ tỉ lệ; tối thiểu (160, 100)."""
    try:
        max_w = int(container_w) - 8
        max_h = int(container_h) - 8
    except (TypeError, ValueError):
        max_w = max_h = 0
    if max_w < 1:
        max_w = 1
    if max_h < 1:
        max_h = 1

    width = max_w
    height = int(round(width / aspect))
    if height > max_h:
        height = max_h
        width = int(round(height * aspect))

    return (max(width, 160), max(height, 100))
