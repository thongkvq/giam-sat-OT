"""
ui_dashboard.py
=============================
Dashboard SCADA Local Monitor — Hybrid v2.0.
Split-View: SolarWinds Event Log (trái) + Vision SDH Live Thumbnail (phải).
"""

import customtkinter as ctk
import os
import sys
import time
import tkinter as tk
import queue
import threading
from tkinter import messagebox
from datetime import datetime, timedelta

# SCADA Dashboard

from ui_style import Style
import pinned_layout

# Imports local SCADA modules
from scraper.solarwinds_scraper import SolarWindsScraper
from filters.event_filter import (
    EventFilter,
    TYPE_INTERFACE,
    TYPE_MONITOR_LOST,
    TYPE_MONITOR_UP,
    TYPE_NODE,
    TYPE_SDH_DOWN,
    TYPE_SDH_SCREEN_UP,
    TYPE_SDH_STUCK,
    TYPE_SDH_UP,
    TYPE_UP,
)
from filters.incident_tracker import IncidentTracker
from alerts.audio_alert import AudioAlert, _DEFAULT_VOICE_VOLUME
from storage.incident_logger import IncidentLogger
from scraper.vision_monitor import (
    VisionMonitor,
    _DEFAULT_FREEZE_SCAN_THRESHOLD as _DEFAULT_FREEZE_SCANS,
    _DEFAULT_MIN_LINE_LENGTH as _DEFAULT_MIN_LINE,
)
from ui_dialogs import MasterPasswordDialog
import security.config_crypto as crypto

# PIL cho Live Thumbnail
_PIL_AVAILABLE = False
try:
    from PIL import Image
    _PIL_AVAILABLE = True
except ImportError:
    pass

# Chiều cao khung xem trước (px): thu gọn cụm CÀI ĐẶT thì cao, mở ra thì nhường chỗ.
# Giá trị mặc định khi mở ứng dụng (người trực chỉnh lại được trong menu cài đặt).
_DEFAULT_SW_URL = "https://172.31.1.14"
_DEFAULT_SW_POLL = 20            # giây giữa hai lần tải lại trang SolarWinds
_PREVIEW_H_COLLAPSED = 240
_PREVIEW_H_EXPANDED = 150
# Bản đồ giãn theo bề rộng khung nhưng không chiếm quá phần này của thẻ SDH.
_PREVIEW_MAX_CARD_SHARE = 0.5

_ALERT_AUDIO_TYPES = (
    (TYPE_NODE, "MẤT KẾT NỐI TRẠM / NODE DOWN"),
    (TYPE_INTERFACE, "INTERFACE DOWN"),
    (TYPE_SDH_DOWN, "SDH ĐỨT TUYẾN"),
    (TYPE_SDH_STUCK, "SDH TREO ROI"),
    (TYPE_MONITOR_LOST, "MẤT GIÁM SÁT"),
    (TYPE_UP, "PHỤC HỒI / UP (TRẠM · CỔNG · SDH)"),
)

_SETTINGS_TAB_TITLES = {
    "filter": "Bộ lọc",
    "solarwinds": "SolarWinds",
    "audio": "Âm thanh",
    "vision": "Vision",
    "test": "Kiểm tra",
}

# Chiều cao khung cài đặt theo từng tab (nội dung dài thì khung cao hơn).
_SETTINGS_DRAWER_HEIGHT = {
    "solarwinds": 0.60,
    "test": 0.66,
    "audio": 0.78,
    "vision": 0.88,
    "filter": 0.68,
}

# --- Colors ---
_COLOR_NODE_DOWN    = "#e74c3c"
_COLOR_IF_DOWN      = "#FF8C00"
_COLOR_SDH_DOWN     = "#9b59b6"
_COLOR_CONNECTED    = "#2ecc71"
_COLOR_DISCONNECTED = "#95a5a6"
_COLOR_ACK_BTN      = "#3498db"
_COLOR_ROW_NODE     = ("#ffb3b3", "#3d1a1a")
_COLOR_ROW_IF       = ("#ffe599", "#3d2a00")
_COLOR_ROW_ACK      = ("#e8f5e9", "#1a3d1a")
_COLOR_ROW_UP       = ("#ccffdd", "#1a3d2a")
_COLOR_ROW_SDH      = ("#e1bee7", "#4a148c")

_MAX_DISPLAY_ROWS = 100
_CRITICAL_EVENT_TYPES = (TYPE_NODE, TYPE_SDH_DOWN, TYPE_SDH_STUCK)
_PINNED_EVENT_TYPES = _CRITICAL_EVENT_TYPES + (TYPE_INTERFACE,)

# ── LOẠT dòng láng giềng = NODE DOWN ─────────────────────────────────────────
# Khi một node rớt, mạng chuyển kênh tín hiệu và SolarWinds sinh ra CẢ MỘT LOẠT
# dòng "The neighbor  on Node <trạm> went down." (mỗi dòng một trạm). Theo người
# vận hành, từ _NEIGHBOR_BURST_COUNT dòng trở lên trong _NEIGHBOR_BURST_WINDOW_SECONDS
# giây là MỘT LOẠT ⇒ MỘT cảnh báo NODE_DOWN cho cả loạt (còi hú một lần). Một dòng
# lẻ loi vẫn là sự cố mức CỔNG (3 tiếng cảnh báo, dòng "NEIGHBOR x1") như trước.
_NEIGHBOR_BURST_COUNT = 2
_NEIGHBOR_BURST_WINDOW_SECONDS = 120

# ── MẤT GIÁM SÁT SOLARWINDS ─────────────────────────────────────────────────
# Phiên SolarWinds hết hạn (máy trực đăng nhập thủ công), mất mạng hoặc cửa sổ
# trình duyệt bị đóng thì app KHÔNG còn theo dõi được gì nữa; trước đây chỉ dòng
# chữ trạng thái đổi và mọi sự cố sau đó im lặng. Theo yêu cầu của NGƯỜI VẬN HÀNH,
# mất giám sát phải ĐƯA MỘT EVENT lên nhật ký và KÊU TIẾNG CẢNH BÁO.
#
# Bộ canh đọc `SolarWindsScraper.get_health()` trên luồng Tk (`self.after`, nhịp
# `_MONITOR_WATCH_INTERVAL_MS`). Thiếu khoá `"state"` (scraper bản cũ / đối tượng
# giả) ⇒ coi như KHÔNG BIẾT: không báo gì, cũng không đóng đợt mất đang mở.
_MONITOR_NODE_NAME = "Giám sát SolarWinds"
_MONITOR_LOST_GRACE_SECONDS = 60        # state khác "connected" liên tục bao lâu thì báo
_MONITOR_LOST_NO_ROWS_SECONDS = 600     # "no_rows" phải kéo dài bao lâu (trang Events rỗng)
_MONITOR_LOST_REPEAT_SECONDS = 120      # còn mất thì nhắc lại tiếng mỗi bao lâu
_MONITOR_WATCH_INTERVAL_MS = 5000       # nhịp của vòng canh trên luồng Tk
_MONITOR_STALE_MIN_SECONDS = 120        # điều kiện an toàn: last_ok cũ hơn mức này...
_MONITOR_STALE_POLL_FACTOR = 6          # ...hoặc cũ hơn 6 lần chu kỳ quét ⇒ vòng quét treo

# Lý do dễ đọc theo `state` của scraper (câu người trực đọc trên nhật ký).
_MONITOR_LOST_REASONS = {
    "waiting_login": "chờ đăng nhập",
    "retrying": "lỗi kết nối, đang thử lại",
    "no_rows": "không đọc được hàng nào từ trang Events",
    "starting": "đang khởi động lại kết nối",
    "stopped": "đã dừng kết nối SolarWinds",
}
_MONITOR_LOST_FALLBACK_REASON = "mất kết nối SolarWinds"
_MONITOR_LOST_EXPIRED_REASON = "phiên hết hạn, chờ đăng nhập lại"
_MONITOR_LOST_STALE_REASON = "vòng quét không phản hồi"


def monitor_stale_limit(poll_interval=None) -> float:
    """`last_ok` cũ hơn mức này (giây) là dấu hiệu VÒNG QUÉT TREO: max(120, 6 × chu kỳ)."""
    try:
        poll = float(poll_interval)
    except (TypeError, ValueError):
        poll = 0.0
    return max(float(_MONITOR_STALE_MIN_SECONDS), _MONITOR_STALE_POLL_FACTOR * max(0.0, poll))


def monitor_health_state(health) -> str:
    """`state` đã chuẩn hoá; "" nghĩa là KHÔNG BIẾT (thiếu khoá `state`)."""
    if not isinstance(health, dict) or "state" not in health:
        return ""
    return str(health.get("state") or "").strip().lower()


def monitor_lost_reason(health) -> str:
    """Lý do dễ đọc của việc mất giám sát theo `health` (kèm `reason` của scraper nếu có)."""
    state = monitor_health_state(health)
    if not state:
        return ""
    if state == "connected":
        reason = _MONITOR_LOST_STALE_REASON
    elif bool(health.get("session_expired")):
        reason = _MONITOR_LOST_EXPIRED_REASON
    else:
        reason = _MONITOR_LOST_REASONS.get(state, _MONITOR_LOST_FALLBACK_REASON)
    extra = str(health.get("reason") or "").strip()
    if extra and extra.casefold() not in reason.casefold():
        return f"{reason} ({extra})"
    return reason


def evaluate_monitor_health(health, now, bad_since=None, poll_interval=None) -> dict:
    """Quyết định THUẦN (không Tk, đồng hồ tiêm được) cho một lần đọc `health`.

    Trả dict:
      * `known`      — False khi health thiếu khoá `"state"` (không biết ⇒ không báo);
      * `lost`       — True khi ĐÃ đủ thời gian coi là mất giám sát;
      * `bad_since`  — mốc (giây) bắt đầu chuỗi trạng thái XẤU đang diễn ra, None khi
                       đang "connected" bình thường. Nhiều trạng thái xấu nối nhau
                       thì mốc này KHÔNG đổi (tính từ lúc rời "connected");
      * `since`      — mốc bắt đầu ĐỢT mất giám sát (để đếm số phút lúc phục hồi);
      * `reason`     — lý do dễ đọc.

    Ngưỡng: `state` khác "connected" liên tục ≥ 60 giây, riêng "no_rows" ≥ 600 giây.
    Điều kiện an toàn: `state == "connected"` nhưng `last_ok` cũ hơn max(120, 6 × poll)
    ⇒ vòng quét bị treo, cũng là mất giám sát.
    """
    state = monitor_health_state(health)
    if not state:
        return {"known": False, "lost": False, "bad_since": bad_since,
                "since": None, "reason": ""}

    if state == "connected":
        last_ok = health.get("last_ok")
        limit = monitor_stale_limit(poll_interval)
        if isinstance(last_ok, (int, float)) and not isinstance(last_ok, bool):
            stale_for = float(now) - float(last_ok) - limit
        else:
            stale_for = -1.0                     # không biết mốc quét ⇒ không kết luận
        if stale_for <= 0:
            return {"known": True, "lost": False, "bad_since": None,
                    "since": None, "reason": ""}
        stale_since = float(now) - stale_for
        since = stale_since if bad_since is None else min(float(bad_since), stale_since)
        return {"known": True, "lost": True, "bad_since": bad_since,
                "since": since, "reason": monitor_lost_reason(health)}

    if bad_since is None:
        state_since = health.get("state_since")
        if isinstance(state_since, (int, float)) and not isinstance(state_since, bool):
            bad_since = float(state_since)
        else:
            bad_since = float(now)

    limit = (_MONITOR_LOST_NO_ROWS_SECONDS if state == "no_rows"
             else _MONITOR_LOST_GRACE_SECONDS)
    if (float(now) - float(bad_since)) >= limit:
        return {"known": True, "lost": True, "bad_since": bad_since,
                "since": float(bad_since), "reason": monitor_lost_reason(health)}
    return {"known": True, "lost": False, "bad_since": bad_since,
            "since": None, "reason": ""}


# Nhãn cột LOẠI cho event PHỤC HỒI, theo đúng thứ tự ưu tiên của bộ phát âm thanh.
# SDH khôi phục KHÔNG bao giờ hiện "NODE UP": tuyến là "SDH UP", màn hình ROI là
# "SDH SCREEN UP".
_RECOVERY_LABELS = {
    TYPE_UP: "NODE UP",
    "INTERFACE_UP": "INTF UP",
    TYPE_SDH_UP: "SDH UP",
    TYPE_SDH_SCREEN_UP: "SDH SCREEN UP",
    TYPE_MONITOR_UP: "GIÁM SÁT LẠI",
}

# Filter modes
_FILTER_ALL  = "all"
_FILTER_DOWN = "down"
_FILTER_UP   = "up"

# Right pane fixed width
_RIGHT_PANE_W = 400


def _pinned_incident_style(entry):
    """Trả về (biểu tượng, nhãn, màu) nhận diện của một sự cố đang pin."""
    event_types = entry.get("types", set())
    if TYPE_MONITOR_LOST in event_types:
        return "🛰", "MẤT GIÁM SÁT", "#0ea5e9"
    if TYPE_SDH_STUCK in event_types:
        return "🧊", "SDH TREO ROI", "#7C3AED"
    if TYPE_SDH_DOWN in event_types:
        return "📡", "SDH ĐỨT TUYẾN", "#A855F7"
    if TYPE_INTERFACE in event_types:
        return "🔌", "INTERFACE DOWN", Style.COLOR_WARNING
    return "●", "NODE DOWN", Style.COLOR_DANGER


def _log_type_label(event, target_type: str = "") -> str:
    """Nhãn cột LOẠI của nhật ký cho một event (nguồn duy nhất cho dòng sự kiện)."""
    etype = event.get("event_type", "")
    if event.get("is_neighbor_group"):
        return f"NEIGHBOR x{event.get('neighbor_count', 1)}"
    if etype == TYPE_NODE:
        return "NODE DOWN"
    if etype == TYPE_INTERFACE:
        return "INTF DOWN"
    if etype == TYPE_MONITOR_LOST:
        return "MẤT GIÁM SÁT"
    if etype == TYPE_SDH_STUCK:
        return "SDH TREO"
    if EventFilter.is_recovery_type(etype):
        kind = EventFilter.recovery_kind(event)
        return _RECOVERY_LABELS.get(kind, _RECOVERY_LABELS[TYPE_UP])
    return etype.upper()


def _pinned_status_text(entry, panel_w: int = 360) -> str:
    """Chữ trạng thái bên phải của một dòng trong khung SỰ CỐ ĐANG DIỄN RA."""
    is_down = entry.get("status") == "down"
    _icon, incident_label, _color = _pinned_incident_style(entry)
    clock = pinned_layout.short_time(entry.get("time", ""))
    # Mục ghim MẤT GIÁM SÁT đã phục hồi phải hiện "GIÁM SÁT LẠI", không lẫn với
    # "ĐÃ PHỤC HỒI" chung của trạm mạng.
    monitor = TYPE_MONITOR_LOST in (entry.get("types") or set())
    # SDH đã phục hồi phải hiện rõ là SDH UP / SDH SCREEN UP, không lẫn với
    # "ĐÃ UP" chung của trạm mạng.
    sdh_up_label = pinned_layout.recovery_label(entry.get("types", set()))
    if panel_w >= 520:
        if is_down:
            return incident_label
        if monitor:
            return "GIÁM SÁT LẠI"
        return f"{incident_label} • {sdh_up_label or 'ĐÃ PHỤC HỒI'}"
    if is_down:
        return f"{pinned_layout.short_label(entry.get('types', set()))} {clock}".strip()
    return f"{sdh_up_label or 'ĐÃ UP'} {clock}".strip()


def _get_runtime_base_dir() -> str:
    """Return the writable runtime directory beside the source or bundled EXE."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


class UIScadaMonitor(ctk.CTkFrame):
    # ── LOẠT dòng láng giềng (xem _NEIGHBOR_BURST_* ở đầu file) ──────────────
    # Để ở MỨC LỚP: đối tượng dựng thẳng bằng `object.__new__` trong test không chạy
    # `__init__` vẫn đọc được giá trị mặc định, và test gán lại trên instance để tiêm
    # ngưỡng / cửa sổ / đồng hồ giả.
    _neighbor_burst = None                  # trạng thái LOẠT đang mở (dict) hoặc None
    _neighbor_burst_count = _NEIGHBOR_BURST_COUNT
    _neighbor_burst_window_seconds = _NEIGHBOR_BURST_WINDOW_SECONDS
    _neighbor_clock = None                  # None ⇒ dùng time.monotonic

    # ── Bộ canh MẤT GIÁM SÁT (xem _MONITOR_* ở đầu file) ─────────────────────
    # Mức LỚP để đối tượng dựng bằng `object.__new__` trong test đọc được mặc định.
    _monitor_bad_since = None               # mốc rời "connected" của chuỗi xấu đang diễn ra
    _monitor_lost_open = None               # đợt mất giám sát ĐANG mở (dict) hoặc None
    _monitor_clock = None                   # None ⇒ dùng time.time

    def __init__(self, master, **kwargs):
        super().__init__(master, fg_color=Style.BG_MAIN, **kwargs)

        # Đường dẫn LOG luôn ở thư mục chứa file EXE (Persistent)
        exe_dir  = _get_runtime_base_dir()
        log_path = os.path.join(exe_dir, "logs", "scada_incidents.csv")
        self._logger = IncidentLogger(log_path)

        # Đường dẫn SOUNDS nằm trong gói resource (đã bundle)
        sounds_dir  = Style.get_resource_path(os.path.join("assets", "sounds"))
        self._audio = AudioAlert(sounds_dir=sounds_dir)

        # Load credentials từ os.environ (đã được giải mã bởi config_crypto trong RAM)
        _secure_config = {
            "url":           (os.environ.get("SOLARWINDS_URL", "") or "").strip() or _DEFAULT_SW_URL,
            "user":          os.environ.get("SOLARWINDS_USER", ""),
            "password":      os.environ.get("SOLARWINDS_PASS", ""),
            # Chu kỳ quét lấy theo mặc định của ứng dụng, không lấy POLL_INTERVAL_SECONDS
            # trong file cấu hình cũ (đang là 30) để mỗi lần mở không phải chỉnh lại.
            "poll_interval": _DEFAULT_SW_POLL,
            "login_mode":    os.environ.get("LOGIN_MODE", "auto"),
        }

        self._scraper = SolarWindsScraper(
            config=_secure_config,
            on_events=self._on_new_events,
            on_status_change=self._on_status_change
        )
        self._vision = VisionMonitor(
            on_sdh_event=self._on_new_events,
            detection_mode="opencv",
            poll_interval=5,
        )

        self._siren_active   = False
        self._active_critical_alerts = set()
        # Nhận ra DÒNG LẶP của cùng một sự cố: một sự cố trạm trên SolarWinds sinh
        # nhiều dòng (timeout rồi nhiều câu "Node … is Down.") nên chỉ dòng MỚI mới
        # được đưa vào bộ phát âm thanh.
        self._incident_tracker = IncidentTracker()
        self._incidents      = []         # tất cả incidents (không filter)
        self._display_rows   = []         # list widget tương ứng hiển thị
        self._pinned_incidents = {}
        self._pinned_remove_jobs = {}
        self._pinned_render_w = 0               # bề ngang đã vẽ lần cuối của khung sự cố
        self._pinned_refresh_suspended = False  # gom nhiều event -> chỉ vẽ lại 1 lần
        self._vision_controls_collapsed = True
        self._blink_state    = False
        self._blink_job      = None
        self.overlays        = []         # Danh sách cửa sổ overlay đa màn hình
        self._event_queue    = queue.Queue()
        self._status_queue   = queue.Queue()
        self._neighbor_group_window_seconds = 3

        # Control Variables
        self.login_mode_var = ctk.StringVar(value="manual")
        self._voice_var     = ctk.BooleanVar(value=True)
        self._pin_active_var = ctk.BooleanVar(value=True)
        
        self._filters_path   = os.path.join(exe_dir, "filters.json")
        self._display_filter = _FILTER_ALL
        self._current_appearance = ctk.get_appearance_mode()
        self._load_filters()

        self._build_ui()
        self._load_recent_incidents()
        self.after(200, self._bind_escape_key)
        self.after(250, self._bind_settings_outside_click)
        self.after(100, self._drain_external_callbacks)
        # Bắt đầu vòng lặp cập nhật thumbnail
        self.after(1000, self._refresh_thumbnail_loop)
        # Bắt đầu vòng canh MẤT GIÁM SÁT (phiên SolarWinds hết hạn / mất mạng /
        # cửa sổ trình duyệt bị đóng): đưa một event lên nhật ký và kêu tiếng.
        self._monitor_bad_since = None
        self._monitor_lost_open = None
        self.after(_MONITOR_WATCH_INTERVAL_MS, self._monitor_watch_loop)

    # ──────────────────────────────────────────────────────────
    #   BUILD UI
    # ──────────────────────────────────────────────────────────

    def _build_ui(self):
        # Flattened Layout (No Sidebar)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ── MAIN WORKSPACE ──
        self.workspace = ctk.CTkFrame(self, fg_color=Style.BG_MAIN, corner_radius=0)
        self.workspace.grid(row=0, column=0, sticky="nsew")
        
        self._build_menu_bar(self.workspace)
        self._build_settings_drawer(self.workspace)

        # Workspace Header (Title + Controls)
        self.header = ctk.CTkFrame(self.workspace, fg_color="transparent", height=70)
        self.header.pack(fill="x", padx=10, pady=(6, 5))
        self.header.pack_propagate(False)
        
        # Title Group
        title_box = ctk.CTkFrame(self.header, fg_color="transparent")
        title_box.pack(side="left")

        self.lbl_title = ctk.CTkLabel(title_box, text="Hệ thống cảnh báo mạng OT", font=Style.FONT_TITLE_24, text_color=Style.TEXT_MAIN)
        self.lbl_title.pack(side="left")
        
        self.lbl_status = ctk.CTkLabel(self.header, text="⚫ TRỰC TUYẾN", font=Style.FONT_BOLD_11, 
                                        fg_color=("#e5e7eb", "#1a2026"), text_color=Style.COLOR_SUCCESS, 
                                        corner_radius=8, width=100, height=28)
        self.lbl_status.pack(side="left", padx=20)

        # Siren Indicator (Fixed missing attribute)
        self.lbl_siren = ctk.CTkLabel(self.header, text="", font=Style.FONT_BOLD_11, text_color=Style.COLOR_DANGER)
        self.lbl_siren.pack(side="left", padx=10)

        # ── TOP RIGHT CONTROLS ──
        ctrl_box = ctk.CTkFrame(self.header, fg_color="transparent")
        ctrl_box.pack(side="right", anchor="e", padx=0)

        self.btn_toggle = ctk.CTkButton(
            ctrl_box, text="▶ BẮT ĐẦU GIÁM SÁT", height=38, width=160,
            font=Style.FONT_BOLD_11, fg_color=Style.COLOR_PRIMARY,
            text_color="#ffffff", corner_radius=10,
            hover_color=Style.adjust_brightness(Style.COLOR_PRIMARY, 0.1),
            command=self._toggle_monitor)
        self.btn_toggle.pack(side="right")

        self.btn_stop_siren = ctk.CTkButton(
            ctrl_box, text="TẮT CHUÔNG", height=38, width=100,
            font=Style.FONT_BOLD_11, fg_color=Style.BUTTON_NEUTRAL,
            hover_color=Style.COLOR_DANGER, corner_radius=10, 
            state="disabled", command=self._kill_all_alerts, text_color=Style.TEXT_SUB)
        self.btn_stop_siren.pack(side="right", padx=10)

        self.btn_theme = ctk.CTkButton(ctrl_box, text="🌙", width=38, height=38, corner_radius=10,
                                        fg_color=Style.BUTTON_NEUTRAL, text_color=Style.TEXT_MAIN,
                                        font=(Style.FONT_FAMILY, 14, "bold"), command=self._toggle_theme)
        self.btn_theme.pack(side="right", padx=(0, 10))

        self.btn_reset = ctk.CTkButton(ctrl_box, text="↺", width=38, height=38, corner_radius=10,
                                        fg_color=Style.BUTTON_NEUTRAL, text_color=Style.TEXT_MAIN,
                                        font=(Style.FONT_FAMILY, 16, "bold"), command=self._reset_stats)
        self.btn_reset.pack(side="right", padx=(0, 10))

        # Chỉ số cô đọng nằm bên phải, ngay trước cụm điều khiển.
        self._build_metrics_grid(self.header, compact=True)

        # ── CONTENT SCROLL ──
        # Everything else goes inside a scrollable main area if needed, or just a frame
        self.content_area = ctk.CTkFrame(self.workspace, fg_color="transparent")
        self.content_area.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        # 1. Main Work Split (Vision/Settings on LEFT, Table on RIGHT)
        self.work_split = ctk.CTkFrame(self.content_area, fg_color="transparent")
        self.work_split.pack(fill="both", expand=True, pady=(10, 0)) # Reduced top pady
        self.work_split.grid_columnconfigure(0, weight=55, minsize=420) # Vision SDH
        self.work_split.grid_columnconfigure(1, weight=45) # Realtime event log
        self.work_split.grid_rowconfigure(0, weight=1)

        # Left pane is dedicated to ROI/image monitoring. Settings live in a popup.
        self.sidebar_pane = ctk.CTkFrame(self.work_split, fg_color="transparent", corner_radius=0)
        self.sidebar_pane.grid(row=0, column=0, sticky="nsew", padx=(0, 20))
        
        # 1. Vision Monitor (Top section)
        self.vision_container = ctk.CTkFrame(self.sidebar_pane, fg_color="transparent")
        self.vision_container.pack(fill="both", expand=True)
        self._build_right_pane(self.vision_container)

        # Right Side (Event Log Table)
        self.table_pane = ctk.CTkFrame(self.work_split, fg_color="transparent")
        self.table_pane.grid(row=0, column=1, sticky="nsew")
        
        self._build_event_tab(self.table_pane)
        # Hidden by default

        # Dải sự cố hiện đúng trạng thái rỗng ngay từ đầu (không trống trơn).
        self._refresh_pinned_view()

        # Start background loop components last so all sub-widgets exist
        self._start_ui_refresh()

    def _build_menu_bar(self, parent):
        """Windows-app style menu bar for quick access to setting groups."""
        bar = ctk.CTkFrame(parent, fg_color=Style.SURFACE_CONTAINER_LOW, height=34, corner_radius=0)
        self.menu_bar = bar
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)

        menu_items = [
            ("SolarWinds", "solarwinds"),
            ("Âm thanh", "audio"),
            ("Vision", "vision"),
            ("Bộ lọc", "filter"),
            ("Kiểm tra", "test"),
        ]
        self._menu_buttons = {}
        for text, target in menu_items:
            btn = ctk.CTkButton(
                bar, text=text, height=30, width=86,
                fg_color="transparent", hover_color=Style.SURFACE_CONTAINER_HIGH,
                text_color=Style.TEXT_MAIN, font=Style.FONT_MAIN_11,
                corner_radius=0, command=lambda t=target: self._handle_menu_click(t)
            )
            btn.pack(side="left", padx=(2, 0), pady=2)
            self._menu_buttons[target] = btn

    def _build_settings_drawer(self, parent):
        """Floating settings dropdown that does not push the main ROI/log layout."""
        # Lớp nền tối riêng + viền accent giúp panel nổi bật hẳn khỏi dashboard.
        self.settings_drawer = ctk.CTkFrame(
            parent, fg_color=("#e2e8f0", "#0b0e14"), corner_radius=16,
            border_color=("#60a5fa", "#2563eb"), border_width=1, height=560,
        )
        self._build_settings_tab(self.settings_drawer)

    def _handle_menu_click(self, target: str):
        if target == "monitor":
            self._hide_settings_ui()
            return
        if target == "logs":
            self._open_log_folder()
            return
        self._open_settings_drawer(target)

    def _open_settings_drawer(self, tab_key: str):
        # Chiều cao khung lấy theo tab: tab ngắn không chiếm hết màn hình,
        # tab dài (Vision/Bộ lọc) được nới rộng để đỡ phải cuộn.
        drawer_geometry = {
            "relx": 0.02,
            "y": 34,
            "relwidth": 0.50,
            "relheight": _SETTINGS_DRAWER_HEIGHT.get(tab_key, 0.88),
        }
        if not self.settings_drawer.winfo_ismapped():
            self.settings_drawer.place(**drawer_geometry)
        else:
            self.settings_drawer.place_configure(**drawer_geometry)
        self.settings_drawer.lift()
        self._select_settings_tab(tab_key)
        self._set_active_settings_menu(tab_key)

    def _hide_settings_ui(self):
        if hasattr(self, "settings_drawer") and self.settings_drawer.winfo_ismapped():
            self.settings_drawer.place_forget()
        self._set_active_settings_menu(None)

    def _set_active_settings_menu(self, active_key: str | None):
        """Hiển thị rõ nút menu đang mở drawer cài đặt tương ứng."""
        for key, button in getattr(self, "_menu_buttons", {}).items():
            is_active = key == active_key
            button.configure(
                fg_color=Style.SURFACE_CONTAINER_HIGH if is_active else "transparent",
                border_color=Style.COLOR_PRIMARY if is_active else Style.SURFACE_CONTAINER_LOW,
                border_width=1 if is_active else 0,
            )

    def _bind_settings_outside_click(self):
        """Close the floating settings drawer when the user clicks outside it."""
        try:
            root = self.winfo_toplevel()
            root.bind("<Button-1>", self._on_global_click, add="+")
        except Exception:
            pass

    def _on_global_click(self, event):
        if not hasattr(self, "settings_drawer") or not self.settings_drawer.winfo_ismapped():
            return

        widget = event.widget
        while widget is not None:
            if widget is self.settings_drawer or widget is self.menu_bar:
                return
            widget = getattr(widget, "master", None)

        self._hide_settings_ui()

    def _select_settings_tab(self, tab_key: str):
        """Hiện đúng trang cài đặt được chọn và ghi rõ tên tab lên thanh tiêu đề."""
        pages = getattr(self, "_settings_pages", {})
        for key, page in pages.items():
            if key != tab_key:
                page.pack_forget()
        page = pages.get(tab_key)
        if page is not None:
            page.pack(fill="both", expand=True)
        title = _SETTINGS_TAB_TITLES.get(tab_key)
        if title and hasattr(self, "lbl_settings_title"):
            self.lbl_settings_title.configure(text=f"⚙  CÀI ĐẶT · {title}")

    def _toggle_theme(self):
        """Chuyển đổi theme sáng/tối. CTkinter tự xử lý nhờ tuple colors."""
        if self._current_appearance == "Dark":
            ctk.set_appearance_mode("Light")
            self._current_appearance = "Light"
            self.btn_theme.configure(text="☀️")
        else:
            ctk.set_appearance_mode("Dark")
            self._current_appearance = "Dark"
            self.btn_theme.configure(text="🌙")

    # ──────────────────────────── METRICS GRID ──────────────────────
    def _build_metrics_grid(self, parent, compact: bool = False):
        grid = ctk.CTkFrame(parent, fg_color="transparent")
        if compact:
            grid.pack(side="right", padx=(0, 12), pady=4)
        else:
            grid.pack(fill="x", pady=(0, 6))
        
        # 4 cards
        self.lbl_total = self._make_stat_card(grid, "TỔNG" if compact else "TỔNG HÔM NAY", "0", Style.COLOR_PRIMARY, compact=compact)
        self.lbl_node  = self._make_stat_card(grid, "NODE", "0", Style.COLOR_DANGER, compact=compact)
        self.lbl_iface = self._make_stat_card(grid, "INTERFACE", "0", Style.COLOR_WARNING, compact=compact)
        self.lbl_unack = self._make_stat_card(grid, "CHƯA ACK", "0", Style.COLOR_INFO, is_pulse=True, compact=compact)

    def _make_stat_card(self, parent, title, value, accent_color, is_pulse=False, compact: bool = False):
        card = ctk.CTkFrame(
            parent, fg_color=Style.BG_CARD, corner_radius=10 if compact else 12,
            height=34 if compact else 44, width=112 if compact else 0,
        )
        card.pack(
            side="left", fill=None if compact else "x", expand=not compact,
            padx=(0, 6) if compact else ((0, 12) if title != "CHƯA ACK" else 0),
        )
        card.pack_propagate(False)

        # Left accent bar (4px)
        accent_bar = ctk.CTkFrame(card, fg_color=accent_color, width=4, corner_radius=0)
        accent_bar.pack(side="left", fill="y")

        content = ctk.CTkFrame(card, fg_color="transparent")
        content.pack(side="left", fill="both", expand=True, padx=8 if compact else 16)

        # Title bên trái, số liệu neo sát bên phải khung
        lbl_val = ctk.CTkLabel(content, text=value, font=Style.FONT_BOLD_14 if compact else Style.FONT_TITLE_24, text_color=Style.TEXT_MAIN)
        lbl_val.pack(side="right")
        ctk.CTkLabel(content, text=title, font=Style.FONT_MAIN_11, text_color=Style.TEXT_SUB).pack(side="left")

        # Hover interactions
        def on_enter(e):
            card.configure(fg_color=Style.adjust_brightness(Style.BG_CARD, 0.03))
        def on_leave(e):
            card.configure(fg_color=Style.BG_CARD)
            
        card.bind("<Enter>", on_enter)
        card.bind("<Leave>", on_leave)
        
        return lbl_val

    # ──────────────────────── VISION PANEL (RIGHT CARD) ────────
    def _build_right_pane(self, parent):
        """Khung giám sát Vision SDH (cột 30%) - Phong cách thiết kế Stitch cực kỳ sắc nét."""
        # Primary Container Card
        main_card = ctk.CTkFrame(parent, fg_color=Style.BG_CARD, corner_radius=16)
        main_card.pack(fill="both", expand=True)
        # MỌI widget con trực tiếp của main_card dùng grid (không trộn pack):
        # hàng 0..3 là nội dung, hàng 4 là tiêu đề khung sự cố, hàng 5 là khung sự cố
        # giãn hết phần còn lại xuống tới đáy thẻ.
        main_card.grid_columnconfigure(0, weight=1)

        # ── Header ──
        header = ctk.CTkFrame(main_card, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=24, pady=(15, 10))
        ctk.CTkLabel(header, text="GIÁM SÁT SDH", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(side="left")
        
        # Indicator Dot
        self.lbl_v_live = ctk.CTkLabel(header, text="⚫ TRỰC TIẾP", font=Style.FONT_BOLD_11, text_color=Style.COLOR_SUCCESS)
        self.lbl_v_live.pack(side="right")

        # Ẩn bản đồ để nhường chỗ cho khung sự cố; Vision vẫn giám sát bình thường.
        self._map_hidden = False
        self._preview_aspect = None
        self._vision_card = main_card
        self.btn_map_toggle = ctk.CTkButton(
            header, text="ẨN BẢN ĐỒ", width=104, height=24, corner_radius=6,
            fg_color=Style.BUTTON_NEUTRAL, text_color=Style.TEXT_MAIN, font=Style.FONT_BOLD_11,
            hover_color=Style.adjust_brightness(Style.SURFACE_CONTAINER_HIGH, 0.1),
            command=self._toggle_map_preview,
        )
        self.btn_map_toggle.pack(side="right", padx=(0, 12))

        # Live Preview Viewport
        self.preview_container = ctk.CTkFrame(main_card, fg_color=Style.BG_MAIN, corner_radius=12, height=_PREVIEW_H_COLLAPSED)
        self.preview_container.grid(row=1, column=0, sticky="ew", padx=20, pady=5)
        self.preview_container.pack_propagate(False)
        
        self.lbl_thumbnail = ctk.CTkLabel(self.preview_container, text="📷 CHƯA CÓ TÍN HIỆU", font=Style.FONT_BOLD_13, text_color=Style.THUMBNAIL_TEXT)
        self.lbl_thumbnail.pack(expand=True, fill="both")

        # Control Instrument Panel
        ctrl_shell = ctk.CTkFrame(main_card, fg_color="transparent")
        ctrl_shell.grid(row=2, column=0, sticky="ew", padx=20, pady=(8, 10))

        controls_row = ctk.CTkFrame(ctrl_shell, fg_color="transparent")
        controls_row.pack(fill="x")

        controls_head = ctk.CTkButton(
            controls_row,
            text="▶ CÀI ĐẶT",
            width=110,
            height=34,
            corner_radius=10,
            fg_color=Style.SURFACE_CONTAINER_HIGH,
            font=Style.FONT_BOLD_11,
            hover_color=Style.adjust_brightness(Style.SURFACE_CONTAINER_HIGH, 0.1),
            command=self._toggle_vision_controls,
        )
        controls_head.pack(side="left", padx=(0, 8))
        self.btn_vision_controls = controls_head

        self.btn_vision_stop = ctk.CTkButton(
            controls_row, text="⏹ DỪNG GIÁM SÁT", height=34, corner_radius=10,
            fg_color=Style.BUTTON_NEUTRAL, font=Style.FONT_BOLD_11,
            hover_color=Style.COLOR_DANGER,
            command=self._stop_vision,
        )
        self.btn_vision_stop.pack(side="left", fill="x", expand=True)

        self.vision_controls_body = ctk.CTkFrame(ctrl_shell, fg_color="transparent")
        self.vision_controls_body.pack(fill="x", pady=(10, 0))

        self.btn_roi = ctk.CTkButton(self.vision_controls_body, text="📍 Định vị vùng SDH", height=42, corner_radius=10,
                                    fg_color=Style.COLOR_PRIMARY, font=Style.FONT_BOLD_12,
                                    hover_color=Style.adjust_brightness(Style.COLOR_PRIMARY, 0.1),
                                    command=self._start_vision_overlay)
        self.btn_roi.pack(fill="x", pady=(0, 10))

        self._window_title_var = ctk.StringVar(value="Chọn cửa sổ đang chạy...")
        self.cmb_window_titles = ctk.CTkComboBox(
            self.vision_controls_body,
            values=["Chọn cửa sổ đang chạy..."],
            variable=self._window_title_var,
            height=32,
            fg_color=Style.SURFACE_CONTAINER,
            border_color=Style.GLASS_BORDER,
            button_color=Style.SURFACE_CONTAINER_HIGH,
            text_color=Style.TEXT_MAIN,
            font=Style.FONT_BOLD_11,
            dropdown_font=Style.FONT_MAIN_11,
            command=self._on_window_select
        )
        self.cmb_window_titles.pack(fill="x", pady=(0, 8))

        self.btn_refresh_windows = ctk.CTkButton(
            self.vision_controls_body, text="LÀM MỚI DANH SÁCH CỬA SỔ", height=34, corner_radius=10,
            fg_color=Style.SURFACE_CONTAINER_HIGH, font=Style.FONT_BOLD_11,
            hover_color=Style.adjust_brightness(Style.SURFACE_CONTAINER_HIGH, 0.1),
            command=self._refresh_window_titles
        )
        self.btn_refresh_windows.pack(fill="x", pady=(0, 10))
        self.after(400, self._refresh_window_titles)

        self.btn_bind_window = ctk.CTkButton(
            self.vision_controls_body, text="TỰ ĐỘNG NHẬN DIỆN CỬA SỔ", height=38, corner_radius=10,
            fg_color=Style.SURFACE_CONTAINER_HIGH, font=Style.FONT_BOLD_11,
            hover_color=Style.adjust_brightness(Style.SURFACE_CONTAINER_HIGH, 0.1),
            command=self._bind_window_roi
        )
        self.btn_bind_window.pack(fill="x", pady=(0, 10))

        self.btn_bind_window_manual = ctk.CTkButton(
            self.vision_controls_body, text="NHẬN DIỆN CỬA SỔ ĐANG CHỌN", height=38, corner_radius=10,
            fg_color=Style.SURFACE_CONTAINER, font=Style.FONT_BOLD_11,
            hover_color=Style.adjust_brightness(Style.SURFACE_CONTAINER, 0.08),
            command=lambda: self._bind_window_roi(prefer_manual=True)
        )
        self.btn_bind_window_manual.pack(fill="x", pady=(0, 10))

        # Sensitivity Instrument
        head_min = ctk.CTkFrame(self.vision_controls_body, fg_color="transparent")
        head_min.pack(fill="x", padx=5)
        ctk.CTkLabel(head_min, text="ĐỘ NHẠY PHÁT HIỆN", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(side="left")
        self.lbl_min_line = ctk.CTkLabel(head_min, text=f"{_DEFAULT_MIN_LINE} px", font=Style.FONT_BOLD_11, text_color=Style.COLOR_PRIMARY)
        self.lbl_min_line.pack(side="right")

        self.slider_min_line = ctk.CTkSlider(self.vision_controls_body, from_=10, to=200, number_of_steps=19,
                                             height=16, progress_color=Style.COLOR_PRIMARY,
                                             command=self._on_min_line_change)
        self.slider_min_line.set(_DEFAULT_MIN_LINE)
        self.slider_min_line.pack(fill="x", pady=(8, 20))

        self._set_vision_controls_collapsed(True)

        # Status Footer
        self.lbl_vision_status = ctk.CTkLabel(main_card, text="Trạng thái: Đang chờ...", font=Style.FONT_MAIN_11, text_color=Style.TEXT_SUB)
        self.lbl_vision_status.grid(row=3, column=0, pady=(0, 10))

        # ── KHUNG SỰ CỐ ĐANG DIỄN RA (nằm trong thẻ trái, dưới nhãn trạng thái) ──
        # Hàng 4 là tiêu đề, hàng 5 là khung danh sách giãn xuống tới đáy thẻ.
        pinned_head = ctk.CTkFrame(main_card, fg_color="transparent")
        pinned_head.grid(row=4, column=0, sticky="ew", padx=20, pady=(0, 6))
        ctk.CTkLabel(pinned_head, text="SỰ CỐ ĐANG DIỄN RA", font=Style.FONT_BOLD_11,
                     text_color=Style.TEXT_SUB).pack(side="left")
        self.btn_pinned_clear = ctk.CTkButton(
            pinned_head, text="🗑 XÓA HẾT", width=84, height=24, corner_radius=6,
            fg_color=Style.BUTTON_NEUTRAL, hover_color=Style.COLOR_DANGER,
            text_color=Style.TEXT_MAIN, font=Style.FONT_BOLD_11,
            command=self._clear_pinned_events,
        )
        self.btn_pinned_clear.pack(side="right", padx=(8, 0))
        self.lbl_pinned_hint = ctk.CTkLabel(pinned_head, text="", font=Style.FONT_BOLD_11,
                                            text_color=Style.COLOR_SUCCESS)
        self.lbl_pinned_hint.pack(side="right")

        self.pinned_panel = ctk.CTkFrame(main_card, fg_color=Style.SURFACE_CONTAINER_LOW, corner_radius=12)
        self.pinned_panel.grid(row=5, column=0, sticky="nsew", padx=20, pady=(0, 15))
        # Khung chiếm toàn bộ phần còn lại của thẻ -> danh sách kéo dài xuống đáy.
        main_card.grid_rowconfigure(5, weight=1, minsize=130)

        # Con của pinned_panel dùng pack (không trộn grid trong cùng widget cha).
        self._pinned_empty = ctk.CTkLabel(self.pinned_panel, text="Chưa có sự kiện pin",
                                          font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB)
        self._pinned_empty.pack(fill="x", padx=14, pady=12)

        self._pinned_items_frame = ctk.CTkScrollableFrame(
            self.pinned_panel,
            fg_color="transparent",
            scrollbar_button_color=Style.SURFACE_CONTAINER_HIGH,
            scrollbar_button_hover_color=Style.COLOR_PRIMARY,
        )
        # Thanh cuộn mặc định cao tối thiểu ~200px và sẽ ép cả khung cao theo; hạ về 0.
        try:
            self._pinned_items_frame._scrollbar.configure(height=0)
        except Exception:
            pass
        # Ban đầu không hiển thị; _refresh_pinned_view quyết định pack hay không.
        self._pinned_items_frame.pack_forget()

        # Khung đổi bề rộng đáng kể -> vẽ lại để chữ ngắn/dài hợp lý.
        self.pinned_panel.bind("<Configure>", self._on_pinned_panel_configure)

    def _show_pinned_items_frame(self):
        """Pack khung cuộn sự cố - dùng CHUNG tham số ở mọi chỗ để không lệch bố cục."""
        self._pinned_items_frame.pack(fill="both", expand=True, padx=8, pady=8)

    def _on_pinned_panel_configure(self, event=None):
        """Khung sự cố đổi bề rộng nhiều -> vẽ lại để chọn chữ đầy đủ hay dạng ngắn."""
        if not hasattr(self, "_pinned_items_frame"):
            return
        if not self._pinned_incidents:
            return
        if event is None or not hasattr(event, "width"):
            return
        if abs(event.width - 30 - getattr(self, "_pinned_render_w", 0)) > 40:
            self._refresh_pinned_view()

    def _toggle_vision_controls(self):
        self._set_vision_controls_collapsed(not self._vision_controls_collapsed)

    def _set_vision_controls_collapsed(self, collapsed: bool):
        self._vision_controls_collapsed = collapsed
        if hasattr(self, "vision_controls_body"):
            if collapsed:
                self.vision_controls_body.pack_forget()
                if hasattr(self, "btn_vision_controls"):
                    self.btn_vision_controls.configure(text="▶ CÀI ĐẶT")
            else:
                self.vision_controls_body.pack(fill="x", pady=(10, 0))
                if hasattr(self, "btn_vision_controls"):
                    self.btn_vision_controls.configure(text="▼ CÀI ĐẶT")
        # Khung xem trước nhường chỗ cho cụm CÀI ĐẶT khi mở rộng.
        if hasattr(self, "preview_container"):
            self._fit_preview_height()

    def _fit_preview_height(self):
        """Cho khung bản đồ cao vừa đủ để ảnh giãn hết bề rộng, có chặn trên."""
        height = _PREVIEW_H_COLLAPSED
        if not self._vision_controls_collapsed:
            height = _PREVIEW_H_EXPANDED
        elif self._preview_aspect:
            # winfo_* trả pixel thật, còn kích thước widget/ảnh của CTk tính theo đơn vị
            # chưa nhân tỉ lệ màn hình -> phải chia cho tỉ lệ.
            scale = self._get_widget_scaling()
            wanted = int((self.preview_container.winfo_width() / scale - 8) / self._preview_aspect) + 8
            limit = int(self._vision_card.winfo_height() / scale * _PREVIEW_MAX_CARD_SHARE)
            height = max(_PREVIEW_H_COLLAPSED, min(wanted, limit))
        if height != getattr(self, "_preview_height", None):
            self._preview_height = height
            self.preview_container.configure(height=height)

    def _toggle_map_preview(self):
        self._map_hidden = not self._map_hidden
        if self._map_hidden:
            self.preview_container.grid_remove()
            self.btn_map_toggle.configure(text="HIỆN BẢN ĐỒ", fg_color=Style.COLOR_PRIMARY)
        else:
            self.preview_container.grid()
            self.btn_map_toggle.configure(text="ẨN BẢN ĐỒ", fg_color=Style.BUTTON_NEUTRAL)

    def _build_settings_tab(self, parent):
        """Khung cài đặt hệ thống: thanh tiêu đề + 5 trang tự quản (không dùng Tabview)."""
        card = ctk.CTkFrame(parent, fg_color=Style.SURFACE_CONTAINER, corner_radius=14)
        card.pack(fill="both", expand=True, padx=4, pady=4)

        # Thanh tiêu đề: tên tab đang mở bên trái, nút đóng bên phải.
        header = ctk.CTkFrame(card, fg_color="transparent")
        header.pack(fill="x", padx=14, pady=(10, 6))
        self.lbl_settings_title = ctk.CTkLabel(
            header, text="⚙  CÀI ĐẶT", font=Style.FONT_BOLD_13, text_color=Style.TEXT_MAIN
        )
        self.lbl_settings_title.pack(side="left")
        ctk.CTkButton(
            header, text="✕ ĐÓNG", width=84, height=28, corner_radius=8,
            font=Style.FONT_BOLD_11, fg_color=Style.BUTTON_NEUTRAL,
            hover_color=Style.COLOR_DANGER, text_color=Style.TEXT_MAIN,
            command=self._hide_settings_ui,
        ).pack(side="right")

        self._settings_body = ctk.CTkFrame(card, fg_color="transparent")
        self._settings_body.pack(fill="both", expand=True, padx=6, pady=(0, 8))

        builders = {
            "filter":     self._build_filter_settings,
            "solarwinds": self._build_solarwinds_settings,
            "audio":      self._build_audio_settings,
            "vision":     self._build_vision_algo_settings,
            "test":       self._build_test_settings,
        }
        self._settings_pages = {}
        for key in ("filter", "solarwinds", "audio", "vision", "test"):
            page = ctk.CTkScrollableFrame(
                self._settings_body, fg_color="transparent", corner_radius=0
            )
            self._settings_pages[key] = page
            builders[key](page)

    # ── Hai hàm dựng dùng chung cho mọi tab cài đặt ──
    def _setting_group(self, parent, title: str, hint: str = ""):
        """Nhóm cài đặt có viền nền nhẹ; con của nhóm dùng pack."""
        group = ctk.CTkFrame(parent, fg_color=Style.SURFACE_CONTAINER_LOW, corner_radius=10)
        group.pack(fill="x", padx=10, pady=(0, 10))
        ctk.CTkLabel(
            group, text=title, font=Style.FONT_BOLD_12, text_color=Style.TEXT_MAIN
        ).pack(anchor="w", padx=14, pady=(10, 4))
        if hint:
            ctk.CTkLabel(
                group, text=hint, font=(Style.FONT_FAMILY, 10), text_color=Style.TEXT_SUB,
                wraplength=560, justify="left",
            ).pack(anchor="w", padx=14, pady=(0, 6))
        return group

    def _setting_slider(self, parent, title: str, from_, to, steps, value, text: str, command):
        """Một hàng thanh trượt: tên mục + giá trị ở trên, rãnh trượt rõ màu ở dưới."""
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(4, 10))

        head = ctk.CTkFrame(row, fg_color="transparent")
        head.pack(fill="x")
        ctk.CTkLabel(head, text=title, font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(side="left")
        value_label = ctk.CTkLabel(head, text=text, font=Style.FONT_BOLD_12, text_color=Style.COLOR_PRIMARY)
        value_label.pack(side="right")

        slider = ctk.CTkSlider(
            row, from_=from_, to=to, number_of_steps=steps, height=16,
            fg_color=Style.PROGRESS_TRACK, progress_color=Style.COLOR_PRIMARY,
            button_color=Style.COLOR_PRIMARY, command=command,
        )
        slider.set(value)
        slider.pack(fill="x", pady=(6, 0))
        return slider, value_label



    # ──────────────────────── EVENT TAB ───────────────────────
    def _build_event_tab(self, parent):
        # Container for the table block
        table_container = ctk.CTkFrame(parent, fg_color=Style.BG_MAIN, corner_radius=16)
        table_container.pack(fill="both", expand=True)

        # ---- Toolbar (Header of Table) ----
        toolbar = ctk.CTkFrame(table_container, fg_color="transparent")
        toolbar.pack(fill="x", padx=20, pady=(15, 10))

        ctk.CTkLabel(toolbar, text="NHẬT KÝ SỰ KIỆN THỜI GIAN THỰC", font=Style.FONT_BOLD_14, text_color=Style.TEXT_SECONDARY).pack(side="left")

        self.sw_pin_active = ctk.CTkSwitch(
            toolbar, text="PIN SỰ CỐ", variable=self._pin_active_var,
            progress_color=Style.COLOR_PRIMARY, fg_color=Style.SURFACE_CONTAINER,
            font=Style.FONT_BOLD_11, command=self._on_pin_toggle,
        )
        self.sw_pin_active.pack(side="left", padx=(16, 0))

        # ---- Functional Buttons (Moved Up to same row as Title) ----
        # Right Filters (Modern segmented control style)
        filter_f = ctk.CTkFrame(toolbar, fg_color=Style.BG_CARD, corner_radius=10)
        filter_f.pack(side="right", padx=(10, 0))
        
        self.btn_flt_all = ctk.CTkButton(filter_f, text="TẤT CẢ", width=70, height=32,
                                         fg_color=Style.COLOR_PRIMARY, font=Style.FONT_BOLD_11, corner_radius=8,
                                         command=lambda: self._set_filter(_FILTER_ALL))
        self.btn_flt_all.pack(side="left", padx=2, pady=2)

        self.btn_flt_down = ctk.CTkButton(filter_f, text="MẤT KẾT NỐI", width=100, height=32,
                                          fg_color="transparent", text_color=Style.TEXT_SUB,
                                          hover_color=Style.BG_MAIN, font=Style.FONT_BOLD_11, corner_radius=8,
                                          command=lambda: self._set_filter(_FILTER_DOWN))
        self.btn_flt_down.pack(side="left", padx=2, pady=2)

        self.btn_flt_up = ctk.CTkButton(filter_f, text="ĐÃ PHỤC HỒI", width=100, height=32,
                                        fg_color="transparent", text_color=Style.TEXT_SUB,
                                        hover_color=Style.BG_MAIN, font=Style.FONT_BOLD_11, corner_radius=8,
                                        command=lambda: self._set_filter(_FILTER_UP))
        self.btn_flt_up.pack(side="left", padx=2, pady=2)

        # Action Buttons (Beside Filters)
        self.btn_ack_all = ctk.CTkButton(toolbar, text="☑ XÁC NHẬN TẤT CẢ", width=100, height=36,
                                         fg_color=Style.COLOR_PRIMARY, hover_color=Style.adjust_brightness(Style.COLOR_PRIMARY, 0.1), 
                                         font=Style.FONT_BOLD_11, corner_radius=10, command=self._ack_all)
        self.btn_ack_all.pack(side="right", padx=10)

        self.btn_clear = ctk.CTkButton(toolbar, text="🗑 XÓA HIỂN THỊ", width=100, height=36,
                                       fg_color=Style.BUTTON_NEUTRAL, hover_color=Style.COLOR_DANGER, font=Style.FONT_BOLD_11,
                                       corner_radius=10, command=self._clear_display)
        self.btn_clear.pack(side="right", padx=0)


        # ---- Header cột ----
        col_header = ctk.CTkFrame(table_container, fg_color=Style.SURFACE_CONTAINER_LOW, corner_radius=0)
        col_header.pack(fill="x")
        
        # Bottom border for header
        border_btm = ctk.CTkFrame(col_header, fg_color=Style.GLASS_BORDER, height=1)
        border_btm.place(relx=0, rely=1.0, anchor="sw", relwidth=1.0)

        col_defs = [
            ("THỜI GIAN",  130, "w"),
            ("TRẠM / NODE",  250, "w"),
            ("LOẠI",       120, "w"),
            ("NỘI DUNG SỰ KIỆN",     0, "ew"),
            ("",   220, "e"),
        ]
        for i, (h, w, sticky) in enumerate(col_defs):
            kw = {"width": w} if w else {}
            ctk.CTkLabel(col_header, text=h, font=Style.FONT_BOLD_12,
                          text_color=Style.TEXT_SUB, **kw
                          ).grid(row=0, column=i, padx=(20, 10), pady=10, sticky=sticky)
        col_header.columnconfigure(3, weight=1)

        # ---- Scrollable event list ----
        self.event_scroll = ctk.CTkScrollableFrame(table_container, fg_color="transparent", corner_radius=0)
        self.event_scroll.pack(fill="both", expand=True)
        self.event_scroll.columnconfigure(3, weight=1)

        # ---- Footer (Pagination) ----
        footer = ctk.CTkFrame(table_container, fg_color=Style.SURFACE_CONTAINER_LOW, height=44, corner_radius=0)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)
        
        self.lbl_event_footer = ctk.CTkLabel(footer, text="Chưa có sự kiện", font=Style.FONT_BOLD_12, text_color=Style.TEXT_SUB)
        self.lbl_event_footer.pack(side="left", padx=16)
        
        page_f = ctk.CTkFrame(footer, fg_color="transparent")
        page_f.pack(side="right", padx=16)
        ctk.CTkButton(page_f, text="<", width=30, height=26, fg_color=Style.SURFACE_CONTAINER, corner_radius=4).pack(side="left", padx=2)
        ctk.CTkButton(page_f, text=">", width=30, height=26, fg_color=Style.SURFACE_CONTAINER, corner_radius=4).pack(side="left", padx=2)

    # ──────────────────────── SETTINGS TABS ──────────────────

    def _build_solarwinds_settings(self, parent):
        """Cấu hình kết nối SolarWinds."""
        conn = self._setting_group(parent, "Kết nối")

        ctk.CTkLabel(
            conn, text="ĐỊA CHỈ SOLARWINDS", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB
        ).pack(anchor="w", padx=14, pady=(0, 4))
        self.ent_url_link = ctk.CTkEntry(
            conn, font=Style.FONT_BOLD_11, fg_color=Style.SURFACE_CONTAINER,
            border_color=Style.GLASS_BORDER, text_color=Style.COLOR_PRIMARY, height=34,
            placeholder_text="https://địa-chỉ-solarwinds",
        )
        self.ent_url_link.pack(fill="x", padx=14, pady=(0, 10))
        # Chỉ điền địa chỉ thật đang cấu hình; không dùng địa chỉ mẫu.
        current_url = str(self._scraper.config.get("url", "") or "").strip()
        if current_url:
            self.ent_url_link.insert(0, current_url)

        try:
            poll_value = int(self._scraper.config.get("poll_interval", _DEFAULT_SW_POLL))
        except (TypeError, ValueError):
            poll_value = _DEFAULT_SW_POLL
        # Chu kỳ tải lại trang SolarWinds: 10–60 giây, bước 5 giây.
        poll_value = min(60, max(10, poll_value))
        self.slider_poll, self.lbl_poll_val = self._setting_slider(
            conn, "CHU KỲ QUÉT", 10, 60, 10, poll_value,
            f"{poll_value} giây", self._on_poll_change,
        )

        # Trạng thái thật của phiên giám sát (được _set_status cập nhật).
        self.lbl_sw_state = ctk.CTkLabel(
            conn, text="Chưa giám sát", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB
        )
        self.lbl_sw_state.pack(anchor="w", padx=14, pady=(0, 8))

        ctk.CTkButton(
            conn, text="ÁP DỤNG", height=36, corner_radius=10, font=Style.FONT_BOLD_12,
            fg_color=Style.COLOR_PRIMARY, text_color="#ffffff",
            hover_color=Style.adjust_brightness(Style.COLOR_PRIMARY, 0.1),
            command=self._save_settings,
        ).pack(fill="x", padx=14, pady=(0, 6))
        ctk.CTkLabel(
            conn,
            text="Địa chỉ và chu kỳ quét áp dụng cho phiên đang chạy; chưa được lưu lại sau khi tắt ứng dụng.",
            font=(Style.FONT_FAMILY, 10), text_color=Style.TEXT_SUB,
            wraplength=560, justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 10))

        sec = self._setting_group(parent, "Bảo mật")
        ctk.CTkButton(
            sec, text="ĐỔI MẬT KHẨU CHỦ", height=34, corner_radius=10, font=Style.FONT_BOLD_11,
            fg_color=Style.BUTTON_NEUTRAL, hover_color=Style.COLOR_DANGER, text_color=Style.TEXT_MAIN,
            command=self._on_change_master_pass,
        ).pack(fill="x", padx=14, pady=(0, 10))

    def _build_audio_settings(self, parent):
        """Cấu hình âm lượng, mute và TTS."""
        vol_group = self._setting_group(parent, "Âm lượng chung")
        self.slider_vol, self.lbl_vol_pct = self._setting_slider(
            vol_group, "ÂM LƯỢNG TỔNG", 0, 1, 20, 1.0, "100%", self._on_volume_change
        )

        alert_group = self._setting_group(
            parent, "Theo loại cảnh báo",
            "Kéo để chỉnh âm lượng riêng, ▶ để nghe thử, gạt Tắt tiếng để im loại đó.",
        )
        grid = ctk.CTkFrame(alert_group, fg_color="transparent")
        grid.pack(fill="x", padx=14, pady=(0, 10))
        grid.grid_columnconfigure(0, minsize=200)
        grid.grid_columnconfigure(1, weight=1)

        self._alert_volume_labels = {}
        self._alert_mute_vars = {}
        for row, (event_type, label) in enumerate(_ALERT_AUDIO_TYPES):
            self._make_alert_audio_row(grid, row, label, event_type)

        voice_group = self._setting_group(
            parent, "Giọng đọc",
            "Âm lượng giọng đọc chỉnh riêng, không đụng tới âm lượng còi / tiếng cảnh báo.",
        )
        # Thanh trượt âm lượng GIỌNG ĐỌC: cùng kiểu và cùng cách nạp như thanh "ÂM
        # LƯỢNG TỔNG" ở trên. Giá trị đang dùng của bộ phát âm thanh (đã lưu trong
        # phiên) được ưu tiên hơn mặc định `_DEFAULT_VOICE_VOLUME`.
        voice_getter = getattr(self._audio, "get_voice_volume", None)
        voice_vol = float(voice_getter()) if callable(voice_getter) else _DEFAULT_VOICE_VOLUME
        self.slider_voice_vol, self.lbl_voice_vol_pct = self._setting_slider(
            voice_group, "ÂM LƯỢNG GIỌNG ĐỌC", 0, 1, 20,
            voice_vol, f"{int(voice_vol * 100)}%", self._on_voice_volume_change,
        )
        tts_f = ctk.CTkFrame(voice_group, fg_color="transparent")
        tts_f.pack(fill="x", padx=14, pady=(0, 10))

        self.sw_voice = ctk.CTkSwitch(
            tts_f, text="ĐỌC GIỌNG NÓI", progress_color=Style.COLOR_PRIMARY,
            fg_color=Style.SURFACE_CONTAINER, font=Style.FONT_BOLD_11,
            variable=self._voice_var, command=self._on_voice_toggle,
        )
        self.sw_voice.pack(side="left")

        self._voice_rate_var = ctk.StringVar(value="Bình thường (1.0x)")
        self.cmb_rate = ctk.CTkComboBox(
            tts_f, values=["Bình thường (1.0x)", "Nhanh (1.5x)", "Chậm (0.7x)"],
            variable=self._voice_rate_var, width=220, height=32,
            fg_color=Style.SURFACE_CONTAINER, border_color=Style.GLASS_BORDER,
            button_color=Style.SURFACE_CONTAINER_HIGH, text_color=Style.TEXT_MAIN,
            font=Style.FONT_BOLD_11, dropdown_font=Style.FONT_MAIN_11,
            command=self._on_rate_change,
        )
        self.cmb_rate.pack(side="right")

    def _build_test_settings(self, parent):
        """Các nút kiểm tra nhanh âm thanh/cảnh báo."""
        sound_group = self._setting_group(parent, "Thử âm thanh")
        test_grid = ctk.CTkFrame(sound_group, fg_color="transparent")
        test_grid.pack(fill="x", padx=14, pady=(0, 10))

        btns = [
            ("🎤 THỬ GIỌNG",  self._test_voice_sound),
            ("🚨 THỬ CÒI",    self._test_siren_sound),
            ("🔔 THỬ BEEP",   self._test_beep_sound),
            ("✅ THỬ PHỤC HỒI",    self._test_up_sound)
        ]
        for i, (txt, cmd) in enumerate(btns):
            b = ctk.CTkButton(test_grid, text=txt, font=Style.FONT_BOLD_11, height=32,
                              fg_color="transparent", border_color=Style.SURFACE_CONTAINER_HIGH, border_width=1,
                              hover_color=Style.SURFACE_CONTAINER, command=cmd)
            b.grid(row=i//2, column=i%2, padx=4, pady=4, sticky="ew")
        test_grid.columnconfigure((0, 1), weight=1)

        # ── Giả lập từng loại sự cố để kiểm tra hiển thị + âm thanh ──
        scen_group = self._setting_group(
            parent, "Giả lập sự cố",
            "Sự kiện giả lập đi qua luồng xử lý thật: có hiện lên bảng, có âm thanh và có ghi vào file log.",
        )
        scen_grid = ctk.CTkFrame(scen_group, fg_color="transparent")
        scen_grid.pack(fill="x", padx=14, pady=(0, 4))

        scenarios = [
            ("📡 MẤT KẾT NỐI TRẠM", "node_down",      Style.COLOR_DANGER),
            ("✅ TRẠM PHỤC HỒI",     "node_up",        "#27ae60"),
            ("🔌 INTERFACE DOWN",    "interface_down", "#FF8C00"),
            ("🔗 INTERFACE UP",      "interface_up",   "#27ae60"),
            ("👥 NEIGHBOR DOWN",     "neighbor",       "#FF8C00"),
            ("🛰️ SDH ĐỨT TUYẾN",     "sdh_down",       "#9b59b6"),
            ("🧊 SDH TREO ROI",      "sdh_stuck",      "#9b59b6"),
        ]
        for i, (txt, scen, color) in enumerate(scenarios):
            b = ctk.CTkButton(scen_grid, text=txt, font=Style.FONT_BOLD_11, height=34,
                              fg_color="transparent", border_color=color, border_width=1,
                              text_color=color, hover_color=Style.SURFACE_CONTAINER,
                              command=lambda s=scen: self._trigger_test_scenario(s))
            b.grid(row=i//2, column=i%2, padx=4, pady=4, sticky="ew")
        scen_grid.columnconfigure((0, 1), weight=1)

        ctk.CTkButton(scen_group, text="🐞 GIẢ LẬP SỰ CỐ NGẪU NHIÊN (DOWN/UP)", font=Style.FONT_BOLD_11, height=40,
                      fg_color=Style.EMERGENCY_BG, border_color=Style.EMERGENCY_BORDER, border_width=1,
                      text_color=Style.COLOR_DANGER, hover_color=Style.EMERGENCY_HOVER,
                      command=self._trigger_test_incident).pack(fill="x", padx=14, pady=(6, 10))

    def _make_alert_audio_row(self, grid, row: int, label: str, event_type: str):
        """Một hàng cho mỗi loại cảnh báo: tên | thanh trượt | % | nghe thử | tắt tiếng."""
        ctk.CTkLabel(
            grid, text=label, font=Style.FONT_BOLD_11, text_color=Style.TEXT_MAIN,
            anchor="w", justify="left",
        ).grid(row=row, column=0, sticky="w", pady=4)

        slider = ctk.CTkSlider(
            grid, from_=0, to=1, height=16,
            fg_color=Style.PROGRESS_TRACK, progress_color=Style.COLOR_PRIMARY,
            button_color=Style.COLOR_PRIMARY,
            command=lambda v, et=event_type: self._on_alert_volume_change(et, v),
        )
        slider.set(1.0)
        slider.grid(row=row, column=1, sticky="ew", padx=(10, 10), pady=4)

        pct = ctk.CTkLabel(grid, text="100%", font=Style.FONT_BOLD_11,
                           text_color=Style.COLOR_PRIMARY, width=44)
        pct.grid(row=row, column=2, pady=4)
        self._alert_volume_labels[event_type] = pct

        ctk.CTkButton(
            grid, text="▶", width=30, height=26, corner_radius=6, font=Style.FONT_BOLD_11,
            fg_color=Style.SURFACE_CONTAINER_HIGH, hover_color=Style.COLOR_PRIMARY,
            text_color=Style.TEXT_MAIN,
            command=lambda et=event_type: self._test_alert_sound(et),
        ).grid(row=row, column=3, padx=(8, 8), pady=4)

        mute_var = ctk.BooleanVar(value=False)
        self._alert_mute_vars[event_type] = mute_var
        ctk.CTkSwitch(
            grid, text="Tắt tiếng", variable=mute_var,
            progress_color=Style.COLOR_DANGER, fg_color=Style.SURFACE_CONTAINER,
            font=Style.FONT_BOLD_11,
            command=lambda et=event_type: self._on_alert_mute_toggle(et),
        ).grid(row=row, column=4, pady=4)

    def _build_vision_algo_settings(self, parent):
        """Cấu hình chi tiết thuật toán Vision (Lấy mẫu, Mode, Ngưỡng)."""
        scan_group = self._setting_group(parent, "Quét")
        self.slider_vision_poll, self.lbl_vision_poll = self._setting_slider(
            scan_group, "TẦN SUẤT QUÉT", 1, 30, 29, 5, "5s", self._on_vision_poll_change
        )

        ctk.CTkLabel(
            scan_group, text="CHẾ ĐỘ XỬ LÝ ẢNH", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB
        ).pack(anchor="w", padx=14, pady=(0, 4))
        self._detection_mode_var = ctk.StringVar(value="OpenCV (Edge)")
        self.cmb_vmode = ctk.CTkComboBox(
            scan_group, values=["OpenCV (Edge)", "Simple (Fast)"],
            variable=self._detection_mode_var, height=32,
            fg_color=Style.SURFACE_CONTAINER, border_color=Style.GLASS_BORDER,
            button_color=Style.SURFACE_CONTAINER_HIGH, text_color=Style.TEXT_MAIN,
            font=Style.FONT_BOLD_11, dropdown_font=Style.FONT_MAIN_11,
            command=self._on_vision_mode_change,
        )
        self.cmb_vmode.pack(fill="x", padx=14, pady=(0, 10))

        thr_group = self._setting_group(
            parent, "Ngưỡng phát hiện", "Chỉ ngưỡng của chế độ đang chọn mới có tác dụng."
        )
        self.slider_min_line_settings, self.lbl_min_line_settings = self._setting_slider(
            thr_group, "ĐỘ DÀI TUYẾN TỐI THIỂU (chế độ OpenCV)", 10, 200, 19, _DEFAULT_MIN_LINE,
            f"{_DEFAULT_MIN_LINE} px", self._on_min_line_change,
        )
        self.slider_red, self.lbl_red = self._setting_slider(
            thr_group, "NGƯỠNG MÀU ĐỎ (chế độ Simple)", 50, 255, 20, 140,
            "140", self._on_red_threshold_change,
        )

        # Không còn báo lại theo thời gian: mỗi tuyến đứt báo một lần rồi bị cô lập.
        self._setting_group(
            parent, "Cách báo động tuyến đứt",
            "Mỗi tuyến đứt chỉ báo MỘT lần (sau khi thấy 2 lượt quét liên tiếp) rồi bị cô lập: "
            "không báo lại trong suốt thời gian tuyến đó còn đứt. Chỉ báo tiếp khi tuyến đã phục hồi "
            "(hết đỏ 3 lượt quét liên tiếp) rồi đứt lại, hoặc khi một tuyến khác đứt.",
        )

        freeze_group = self._setting_group(parent, "Phát hiện màn hình SDH đứng hình")
        self._freeze_detection_var = ctk.BooleanVar(value=True)
        self.sw_freeze_detection = ctk.CTkSwitch(
            freeze_group,
            text="BẬT CẢNH BÁO ĐỨNG HÌNH ROI",
            variable=self._freeze_detection_var,
            progress_color=Style.COLOR_PRIMARY,
            fg_color=Style.SURFACE_CONTAINER,
            button_color=Style.COLOR_PRIMARY,
            font=Style.FONT_BOLD_11,
            command=self._on_freeze_detection_toggle,
        )
        self.sw_freeze_detection.pack(anchor="w", padx=14, pady=(0, 6))

        self.slider_freeze_scans, self.lbl_freeze_scans = self._setting_slider(
            freeze_group, "SỐ LƯỢT QUÉT KHÔNG ĐỔI", 2, 100, 98, _DEFAULT_FREEZE_SCANS,
            self._freeze_scans_text(_DEFAULT_FREEZE_SCANS), self._on_freeze_scan_change,
        )

        # Tô mờ thanh trượt của chế độ không dùng tới.
        self._update_vision_threshold_state()

    def _freeze_scans_text(self, scans: int) -> str:
        """Nhãn số lượt quét đứng hình kèm thời gian thực tế theo chu kỳ quét Vision."""
        try:
            poll = max(1, int(self._vision.poll_interval))
        except (TypeError, ValueError):
            poll = 5
        return f"{scans} lượt (≈ {scans * poll} giây)"

    def _update_vision_threshold_state(self):
        """Chỉ ngưỡng của chế độ đang chọn được chỉnh; ngưỡng còn lại bị làm mờ."""
        try:
            mode = str(self._detection_mode_var.get())
        except Exception:
            mode = ""
        simple = "simple" in mode.lower()
        for attr, enabled in (("slider_min_line_settings", not simple), ("slider_red", simple)):
            slider = getattr(self, attr, None)
            if slider is None:
                continue
            try:
                slider.configure(state="normal" if enabled else "disabled")
            except Exception:
                pass

    def _build_filter_settings(self, panel):
        """Inline whitelist / blacklist / keyword filter management."""
        self.lbl_filter_state = ctk.CTkLabel(
            panel, text="", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB,
            wraplength=600, justify="left",
        )
        self.lbl_filter_state.pack(anchor="w", padx=16, pady=(4, 10))

        filter_grid = ctk.CTkFrame(panel, fg_color="transparent")
        filter_grid.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        filter_grid.grid_columnconfigure((0, 1, 2), weight=1, uniform="filter_columns")
        filter_grid.grid_rowconfigure(0, weight=1)

        self._make_filter_editor_column(
            filter_grid, 0, "CHỈ GIÁM SÁT CÁC TRẠM NÀY", "Tên trạm",
            "ent_whitelist", "whitelist_scroll", self._add_to_whitelist
        )
        self._make_filter_editor_column(
            filter_grid, 1, "BỎ QUA CÁC TRẠM NÀY", "Tên trạm",
            "ent_blacklist", "blacklist_scroll", self._add_to_blacklist
        )
        self._make_filter_editor_column(
            filter_grid, 2, "BỎ QUA SỰ KIỆN CHỨA TỪ KHÓA", "Từ khóa",
            "ent_keyword", "keyword_scroll", self._add_to_keyword_blacklist
        )
        self._refresh_filters_ui()

    def _make_filter_editor_column(self, parent, column, title, hint, entry_attr, scroll_attr, add_command):
        col = ctk.CTkFrame(parent, fg_color="transparent")
        col.grid(row=0, column=column, padx=(0, 12) if column < 2 else 0, sticky="nsew")
        col.grid_columnconfigure(0, weight=1)
        col.grid_rowconfigure(2, weight=1)

        ctk.CTkLabel(col, text=title, font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).grid(row=0, column=0, sticky="w", pady=(0, 8))

        row = ctk.CTkFrame(col, fg_color="transparent")
        row.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        row.grid_columnconfigure(0, weight=1)

        entry = ctk.CTkEntry(
            row, height=34, placeholder_text=hint,
            fg_color=Style.SURFACE_CONTAINER, border_color=Style.GLASS_BORDER,
            text_color=Style.TEXT_MAIN, font=Style.FONT_MAIN_11,
        )
        entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        entry.bind("<Return>", lambda _event: add_command())
        setattr(self, entry_attr, entry)

        ctk.CTkButton(
            row, text="THÊM", width=64, height=34,
            font=Style.FONT_BOLD_11, fg_color=Style.SURFACE_CONTAINER_HIGH,
            hover_color=Style.SURFACE_CONTAINER_HIGHEST, command=add_command,
        ).grid(row=0, column=1, sticky="e")

        scroll = ctk.CTkScrollableFrame(
            col, height=300, fg_color=Style.SURFACE_CONTAINER_LOW, corner_radius=10
        )
        scroll.grid(row=2, column=0, sticky="nsew")
        scroll.grid_columnconfigure(0, weight=1)
        setattr(self, scroll_attr, scroll)

    # ──────────────────────── THUMBNAIL LOOP ──────────────────
    def _refresh_thumbnail_loop(self):
        """Cập nhật Live Thumbnail từ Vision thread mỗi giây."""
        try:
            if self._vision.is_running() and _PIL_AVAILABLE:
                pil_img = self._vision.get_latest_thumbnail()
                if pil_img is not None:
                    # Convert PIL Image sang CTkImage, khớp kích thước khung xem trước
                    self._preview_aspect = pil_img.width / max(1, pil_img.height)
                    self._fit_preview_height()
                    thumb_w, thumb_h = pinned_layout.thumbnail_size(
                        self.preview_container.winfo_width() / self._get_widget_scaling(),
                        self._preview_height,
                        aspect=self._preview_aspect,
                    )
                    ctk_img = ctk.CTkImage(
                        light_image=pil_img, dark_image=pil_img,
                        size=(thumb_w, thumb_h)
                    )
                    # Use try-except specifically for image configuration to catch "pyimage doesn't exist"
                    try:
                        self.lbl_thumbnail.configure(image=ctk_img, text="")
                        self.lbl_thumbnail._image_ref = ctk_img  # Keep ref
                    except (tk.TclError, Exception) as e:
                        # If image doesn't exist, we likely lost the master context or changed windows
                        # Clean up and log
                        print(f"[UI] Tcl/Image error during refresh: {e}")
                        self.lbl_thumbnail._image_ref = None
                        # Bỏ frame lỗi nhưng vẫn để vòng refresh chạy ở nhịp kế tiếp.
                    
                    # Cập nhật vision status
                    is_down = getattr(self._vision, '_is_currently_down', False)
                    is_stuck = getattr(self._vision, '_is_stuck', False)
                    count   = getattr(self._vision, '_incident_count', 0)
                    if is_stuck:
                        self.lbl_vision_status.configure(
                            text="ROI đứng hình - nghi phần mềm SDH bị treo",
                            text_color=Style.COLOR_WARNING
                        )
                    elif is_down:
                        self.lbl_vision_status.configure(
                            text=f"🔴 PHÁT HIỆN {count} TUYẾN ĐỨT!",
                            text_color=_COLOR_NODE_DOWN
                        )
                    else:
                        if getattr(self._vision, "window_offscreen", False):
                            self.lbl_vision_status.configure(
                                text="🟠 Cửa sổ SDH lấn ra ngoài màn hình — phần ngoài có thể không chụp được",
                                text_color=Style.COLOR_WARNING
                            )
                        elif getattr(self._vision, "window_covered", False):
                            self.lbl_vision_status.configure(
                                text="🟢 Đang giám sát — cửa sổ SDH đang bị che, chụp ngầm",
                                text_color=_COLOR_CONNECTED
                            )
                        else:
                            self.lbl_vision_status.configure(
                                text="🟢 Đang giám sát — Bình thường",
                                text_color=_COLOR_CONNECTED
                            )
                else:
                    err = self._vision.get_last_error() if hasattr(self._vision, "get_last_error") else ""
                    age = self._vision.get_last_frame_age() if hasattr(self._vision, "get_last_frame_age") else None
                    if err:
                        self.lbl_vision_status.configure(
                            text=f"Lỗi lấy ảnh ROI: {err[:80]}",
                            text_color=Style.COLOR_DANGER
                        )
                    elif age is None:
                        self.lbl_vision_status.configure(
                            text="Đang chờ frame ROI đầu tiên...",
                            text_color=Style.COLOR_WARNING
                        )
            elif not self._vision.is_running():
                # Reset thumbnail khi vision dừng
                try:
                    err = self._vision.get_last_error() if hasattr(self._vision, "get_last_error") else ""
                    text = f"⚫ Vision chưa kích hoạt ({err})" if err else "⚫ Vision chưa kích hoạt"
                    self.lbl_vision_status.configure(
                        text=text,
                        text_color=_COLOR_DISCONNECTED
                    )
                except:
                    pass
        except Exception as e:
            print(f"[UI] Lỗi refresh thumbnail: {e}")

        # Lặp lại mỗi 1 giây
        self.after(1000, self._refresh_thumbnail_loop)

    # ──────────────────────── VISION CONTROLS ─────────────────
    def _stop_vision(self):
        """Dừng Vision Monitor."""
        self._vision.stop()
        self.btn_vision_stop.configure(state="disabled", fg_color=Style.SURFACE_CONTAINER_HIGH)
        self.btn_roi.configure(state="normal")
        self.lbl_vision_status.configure(
            text="⚫ Vision đã dừng",
            text_color=_COLOR_DISCONNECTED
        )
        self.lbl_thumbnail.configure(
            image=None,
            text="📷\nVision đã dừng\nNhấn [Định vị vùng SDH] để tiếp tục"
        )

    def _bind_window_roi(self, prefer_manual=False):
        """Bind Vision ROI to a desktop window by title keyword."""
        keyword = ""
        if not keyword and hasattr(self, "cmb_window_titles"):
            selected = self.cmb_window_titles.get().strip()
            if selected and selected != "Chọn cửa sổ đang chạy...":
                keyword = selected
        if not keyword:
            messagebox.showwarning("Cửa sổ", "Hãy chọn cửa sổ trong danh sách trước.")
            return

        ok, detail = self._vision.bind_to_window(keyword)
        if not ok:
            messagebox.showwarning("Cửa sổ", f"Không tìm thấy cửa sổ phù hợp: {detail}")
            return

        self.btn_vision_stop.configure(state="normal", fg_color=("#dc2626", "#c0392b"))
        self.btn_roi.configure(state="normal")
        self.lbl_vision_status.configure(
            text=f"Đã liên kết với cửa sổ: {detail}",
            text_color=_COLOR_CONNECTED
        )

        if not self._vision.is_running():
            self._vision.start()

        self.lbl_thumbnail.configure(
            image=None,
            text="Đang theo dõi ROI của cửa sổ...\nVui lòng chờ"
        )
        # Sau vài lượt quét, ghi tình trạng chụp ra file để tiện chẩn đoán khi hình không đúng.
        self.after(8000, self._write_capture_report)

    def _write_capture_report(self):
        try:
            log_dir = os.path.join(_get_runtime_base_dir(), "logs")
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "vision_cua_so.txt"), "w", encoding="utf-8") as f:
                f.write(self._vision.capture_report())
        except Exception as e:
            print(f"[UI] Không ghi được báo cáo chụp cửa sổ: {e}")

    def _refresh_window_titles(self):
        """Refresh the dropdown list of visible desktop windows."""
        titles = self._vision.list_visible_windows()
        values = titles if titles else ["Không tìm thấy cửa sổ"]
        self.cmb_window_titles.configure(values=values)
        self.cmb_window_titles.set(values[0])

    def _on_window_select(self, value):
        """Keep the selected desktop window in the dropdown only."""
        return

    def _on_vision_poll_change(self, val):
        secs = int(float(val))
        # Sync all labels
        for attr in ['lbl_vision_poll', 'lbl_vpoll_val', 'lbl_vision_poll_settings']:
            if hasattr(self, attr): getattr(self, attr).configure(text=f"{secs}s")
        # Sync all sliders
        for attr in ['slider_vision_poll', 'slider_vision_poll_dashboard']:
            if hasattr(self, attr):
                s = getattr(self, attr)
                if int(s.get()) != secs: s.set(secs)
        self._vision.set_poll_interval(secs)
        # Chu kỳ đổi -> nhãn số lượt quét đứng hình (quy ra giây) phải tính lại.
        if hasattr(self, 'lbl_freeze_scans') and hasattr(self, 'slider_freeze_scans'):
            try:
                self.lbl_freeze_scans.configure(
                    text=self._freeze_scans_text(int(self.slider_freeze_scans.get()))
                )
            except Exception:
                pass
        print(f"[UI] Đã cập nhật Tần suất quét Vision: {secs} giây.")

    def _on_vision_mode_change(self, val):
        mode = "simple" if "Simple" in str(val) else "opencv"
        self._vision.set_detection_mode(mode)
        self._update_vision_threshold_state()
        print(f"[UI] Đã chuyển đổi Chế độ Vision: {mode.upper()}")

    def _on_red_threshold_change(self, val):
        v = int(float(val))
        if hasattr(self, 'lbl_red'): self.lbl_red.configure(text=str(v))
        self._vision.set_red_threshold(v)
        print(f"[UI] Đã cập nhật Ngưỡng đỏ: {v}")

    def _on_min_line_change(self, val):
        v = int(float(val))
        for attr in ['lbl_min_line', 'lbl_min_line_settings']:
            if hasattr(self, attr): getattr(self, attr).configure(text=f"{v} px")
        for attr in ['slider_min_line', 'slider_min_line_settings']:
            if hasattr(self, attr):
                s = getattr(self, attr)
                if int(s.get()) != v: s.set(v)
        self._vision.set_min_line_length(v)
        print(f"[UI] Độ nhạy OpenCV: {v} px")

    def _on_freeze_scan_change(self, val):
        scans = int(float(val))
        if hasattr(self, 'lbl_freeze_scans'):
            self.lbl_freeze_scans.configure(text=self._freeze_scans_text(scans))
        self._vision.set_freeze_scan_threshold(scans)
        print(f"[UI] Cảnh báo treo ROI sau {scans} lượt quét không đổi.")

    def _on_freeze_detection_toggle(self):
        enabled = bool(self._freeze_detection_var.get()) if hasattr(self, '_freeze_detection_var') else True
        self._vision.set_freeze_detection_enabled(enabled)
        # Tắt cảnh báo đứng hình thì khoá luôn thanh trượt số lượt quét.
        if hasattr(self, 'slider_freeze_scans'):
            try:
                self.slider_freeze_scans.configure(state="normal" if enabled else "disabled")
            except Exception:
                pass
        state_text = "BẬT" if enabled else "TẮT"
        print(f"[UI] Phát hiện ROI đứng hình: {state_text}")

    def _on_poll_change(self, val):
        secs = int(float(val))
        for attr in ['lbl_poll_val', 'lbl_poll_val_settings']:
            if hasattr(self, attr): getattr(self, attr).configure(text=f"{secs} giây")
        self._scraper.update_poll_interval(secs)
        print(f"[UI] Chu kỳ quét SolarWinds: {secs}s")

    def _on_volume_change(self, val):
        vol = float(val)
        self._audio.set_volume(vol)
        if hasattr(self, 'lbl_vol_pct'):
            self.lbl_vol_pct.configure(text=f"{int(vol*100)}%")
        print(f"[UI] Âm lượng: {int(vol*100)}%")

    def _on_alert_volume_change(self, event_type: str, val):
        vol = float(val)
        self._audio.set_event_volume(event_type, vol)
        label = getattr(self, "_alert_volume_labels", {}).get(event_type)
        if label:
            label.configure(text=f"{int(vol*100)}%")
        print(f"[UI] Âm lượng {event_type}: {int(vol*100)}%")

    def _on_alert_mute_toggle(self, event_type: str):
        muted = bool(getattr(self, "_alert_mute_vars", {}).get(event_type).get())
        self._audio.set_event_muted(event_type, muted)
        print(f"[UI] {'MUTE' if muted else 'BẬT ÂM'} {event_type}")

    def _on_voice_volume_change(self, val):
        """Âm lượng giọng đọc (riêng, không nhân vào âm lượng tiếng cảnh báo)."""
        vol = float(val)
        self._audio.set_voice_volume(vol)
        label = getattr(self, "lbl_voice_vol_pct", None)
        if label is not None:
            label.configure(text=f"{int(vol*100)}%")
        print(f"[UI] Âm lượng giọng đọc: {int(vol*100)}%")

    def _on_voice_toggle(self):
        enabled = self._voice_var.get()
        self._audio.set_voice_enabled(enabled)
        print(f"[UI] Giọng nói TTS: {'BẬT' if enabled else 'TẮT'}")

    def _on_rate_change(self, val):
        # Extract numeric rate if string or use float directly
        if isinstance(val, str):
            rate_map = {"Bình thường (1.0x)": 200, "Nhanh (1.5x)": 300, "Chậm (0.7x)": 150}
            rate = rate_map.get(val, 200)
        else:
            rate = int(float(val))
        self._audio.set_voice_rate(rate)
        print(f"[UI] Tốc độ đọc: {rate} từ/phút")

    # ──────────────────────── MONITOR CONTROL ─────────────────
    def _toggle_monitor(self):
        if self._scraper.is_running():
            self._scraper.stop()
            self._vision.stop()
            # Người trực bấm DỪNG: kết thúc cảnh báo mất giám sát đang mở, KHÔNG
            # phát tiếng phục hồi (không còn giám sát gì để mà "đã trở lại").
            self._monitor_bad_since = None
            self._end_monitor_lost_round()
            self.btn_toggle.configure(text="▶  Bắt đầu Giám sát", fg_color=Style.COLOR_SUCCESS)
            self._set_status("⚫ Đã dừng", _COLOR_DISCONNECTED)
        else:
            # Chưa có địa chỉ SolarWinds thì mở thẳng tab cài đặt thay vì chạy rồi báo lỗi kết nối.
            url_entry = getattr(self, 'ent_url_link', None)
            if url_entry is not None and not url_entry.get().strip():
                messagebox.showwarning(
                    "Thiếu địa chỉ SolarWinds",
                    "Chưa có địa chỉ SolarWinds. Hãy nhập địa chỉ trong tab SolarWinds rồi bấm Bắt đầu lại.",
                )
                self._open_settings_drawer("solarwinds")
                return

            # YÊU CẦU: Nhập Master Password trước khi bắt đầu (ATTT)
            dialog = MasterPasswordDialog(self, title="Xác thực ATTT")
            password = dialog.get_input()
            if not password:
                return # Người dùng hủy
            
            if not crypto.verify_password(password):
                messagebox.showerror("Lỗi bảo mật", "Sai Mật khẩu chủ! Không thể giải mã credentials.")
                return

            try:
                # Giải mã credentials vào RAM
                secure_creds = crypto.decrypt_credentials(password)
                
                # Cập nhật cấu hình
                url_entry = getattr(self, 'ent_url_link', None)
                poll_slider = getattr(self, 'slider_poll', None)
                new_cfg = {
                    "url":           url_entry.get().strip() if url_entry else self._scraper.config.get("url", ""),
                    "user":          secure_creds.get("SOLARWINDS_USER", ""),
                    "password":      secure_creds.get("SOLARWINDS_PASS", ""),
                    "poll_interval": int(poll_slider.get()) if poll_slider else self._scraper.config.get("poll_interval", _DEFAULT_SW_POLL),
                    "login_mode":    self.login_mode_var.get(),
                }
                self._scraper.set_config(new_cfg)
                if hasattr(self, 'slider_freeze_scans'):
                    self._vision.set_freeze_scan_threshold(int(self.slider_freeze_scans.get()))
                if hasattr(self, '_freeze_detection_var'):
                    self._vision.set_freeze_detection_enabled(bool(self._freeze_detection_var.get()))
                
                if not self._scraper.start():
                    messagebox.showwarning(
                        "Đang dừng phiên cũ",
                        "Phiên SolarWinds trước chưa dừng hẳn. Vui lòng chờ vài giây rồi bật lại.",
                    )
                    return
                self._vision.start()
                self.btn_toggle.configure(text="⏹  Dừng Giám sát", fg_color=Style.COLOR_DANGER)
                self._set_status("🔄 Đang kết nối...", "#f39c12")
                print("[UI] Đã bắt đầu giám sát.")
            except Exception as e:
                messagebox.showerror("Lỗi", f"Không thể giải mã hoặc khởi động: {e}")

    def _open_browser(self):
        import webbrowser
        webbrowser.open(self.ent_url_link.get().strip())

    def _apply_settings(self):
        # Cập nhật các config không nhạy cảm
        url_entry = getattr(self, 'ent_url_link', None)
        poll_slider = getattr(self, 'slider_poll', None)
        self._scraper.config.update({
            "url":           url_entry.get().strip() if url_entry else self._scraper.config.get("url", ""),
            "poll_interval": int(poll_slider.get()) if poll_slider else self._scraper.config.get("poll_interval", _DEFAULT_SW_POLL),
            "login_mode":    self.login_mode_var.get(),
        })

    def _save_settings(self):
        self._apply_settings()
        self._save_filters()
        messagebox.showinfo("Cài đặt", "Đã lưu cài đặt và cấu hình bộ lọc.")

    # ──────────────────────── EVENT PROCESSING ────────────────
    def _on_new_events(self, raw):
        """Callback thread-safe từ scraper/Vision; không gọi Tkinter ngoài UI thread."""
        self._event_queue.put(list(raw or []))

    def _drain_external_callbacks(self):
        """Nhận callback nền và xử lý tập trung trên Tkinter main thread."""
        # Luôn hẹn lại nhịp kế tiếp: một lỗi khi xử lý/vẽ event không được phép
        # làm vòng nhận sự kiện dừng hẳn (khi đó mọi cảnh báo sau sẽ im lặng).
        try:
            combined_events = []
            try:
                while True:
                    combined_events.extend(self._event_queue.get_nowait())
            except queue.Empty:
                pass

            if combined_events:
                filtered = self._filter_incoming_events(combined_events)
                if filtered:
                    self._process_events(filtered)

            latest_status = None
            try:
                while True:
                    latest_status = self._status_queue.get_nowait()
            except queue.Empty:
                pass
            if latest_status is not None:
                color = _COLOR_CONNECTED if "🟢" in latest_status else _COLOR_DISCONNECTED
                self._set_status(latest_status, color)
        except Exception as e:
            print(f"[UI] Lỗi xử lý sự kiện nền: {e}")
            self._set_status(f"🔴 Lỗi xử lý sự kiện: {str(e)[:60]}", Style.COLOR_DANGER)
        finally:
            self.after(100, self._drain_external_callbacks)

    def _filter_incoming_events(self, raw_events):
        """Lọc cả lượt event; MỘT event hỏng không được làm mất cả lượt.

        `EventFilter.filter_events` nhận cả list nên một phần tử không phải dict
        (dữ liệu scraper méo) làm cả lời gọi ném lỗi và mọi event còn lại — kể cả
        sự cố thật — bị bỏ. Khi đó lọc lại TỪNG event một, bỏ riêng event hỏng.
        """
        try:
            return EventFilter.filter_events(raw_events)
        except Exception as e:
            print(f"[UI] Lỗi lọc cả lượt event ({e}); lọc lại từng event.")

        filtered = []
        for ev in raw_events:
            try:
                filtered.extend(EventFilter.filter_events([ev]))
            except Exception as e:
                print(f"[UI] Bỏ event lỗi khi lọc: {e}")
        return filtered

    def _alarm_key(self, event_type: str, node: str) -> tuple[str, str]:
        normalized_node = EventFilter.normalize_node_key(node or "")
        return event_type, normalized_node

    def _resolve_alarm_node(self, node: str):
        """Đóng các cảnh báo nghiêm trọng thuộc đúng node vừa phục hồi."""
        normalized_node = EventFilter.normalize_node_key(node or "")
        self._active_critical_alerts = {
            key for key in self._active_critical_alerts if key[1] != normalized_node
        }

    # ──────────────────────── PINNED INCIDENTS (VISION PANE) ───
    def _pin_node_key(self, node: str) -> str:
        return EventFilter.normalize_node_key(node or "")

    def _pin_event_key(self, event_meta: dict) -> str:
        """Tạo khóa pin riêng cho từng interface trên cùng một node.

        Dùng CHUNG `EventFilter.target_key` với bộ đếm sự cố lặp và bộ phát âm
        thanh: khoá trạm, cộng `|interface|<cổng>` cho sự cố cổng.
        """
        return EventFilter.target_key(event_meta)

    def _upsert_pinned_event(self, ev):
        """Thêm/cập nhật một sự cố còn tồn tại vào khung pin."""
        if not self._pin_active_var.get():
            return
        event_meta = EventFilter.describe_target(ev)
        if event_meta["is_neighbor"] or ev.get("is_neighbor_group"):
            return
        node = event_meta["node"] or ev.get("node", "")
        etype = ev.get("event_type", "")
        key = self._pin_event_key(event_meta)

        job = self._pinned_remove_jobs.pop(key, None)
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass

        entry = self._pinned_incidents.get(key)
        if entry is None:
            entry = {
                "node": node,
                "types": set(),
                "time": "",
                "message": "",
                "status": "down",
                "pin_key": key,
                "display_target": event_meta["display_target"],
                "target_type": event_meta["target_type"],
            }
            self._pinned_incidents[key] = entry

        entry["node"] = node or entry["node"]
        entry["display_target"] = event_meta["display_target"] or entry.get("display_target", entry["node"])
        entry["target_type"] = event_meta["target_type"] or entry.get("target_type", "node")
        entry["types"].add(etype)
        entry["time"] = ev.get("time", "") or entry["time"]
        entry["message"] = ev.get("message") or ev.get("msg", "") or entry["message"]
        entry["status"] = "down"
        self._refresh_pinned_view()

    def _mark_pinned_recovered(self, event):
        """Đánh dấu sự cố đã phục hồi, tích xanh 15s rồi tự xóa khỏi khung pin."""
        recovered_target = ""
        if isinstance(event, dict):
            meta = EventFilter.describe_target(event)
            key = self._pin_event_key(meta)
            recovered_target = meta.get("display_target") or ""
        else:
            key = self._pin_node_key(event)
        entry = self._pinned_incidents.get(key)
        if entry is None:
            return
        entry["status"] = "recovered"
        # Dòng hiển thị của mục ghim đi theo chính event PHỤC HỒI (điểm đầu → điểm
        # cuối của câu Up), không giữ lại chữ của câu Down cũ.
        if recovered_target:
            entry["display_target"] = recovered_target
        self._refresh_pinned_view()

        old_job = self._pinned_remove_jobs.pop(key, None)
        if old_job is not None:
            try:
                self.after_cancel(old_job)
            except Exception:
                pass
        self._pinned_remove_jobs[key] = self.after(15000, lambda k=key: self._purge_pinned_event(k))

    def _purge_pinned_event(self, key: str):
        self._pinned_remove_jobs.pop(key, None)
        self._pinned_incidents.pop(key, None)
        self._refresh_pinned_view()

    def _delete_pinned_event(self, key: str):
        """Bỏ một dòng khỏi khung pin mà không xóa lịch sử sự kiện gốc."""
        job = self._pinned_remove_jobs.pop(key, None)
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        self._pinned_incidents.pop(key, None)
        self._refresh_pinned_view()

    def _clear_pinned_events(self):
        """Bỏ toàn bộ dòng khỏi khung sự cố còn tồn (không xoá lịch sử sự kiện)."""
        if not self._pinned_incidents:
            return
        if not messagebox.askyesno(
            "Xóa sự cố còn tồn",
            f"Bỏ cả {len(self._pinned_incidents)} dòng khỏi khung sự cố đang diễn ra?\n"
            "Nhật ký sự kiện và file log không bị xóa.",
        ):
            return
        for job in self._pinned_remove_jobs.values():
            try:
                self.after_cancel(job)
            except Exception:
                pass
        self._pinned_remove_jobs.clear()
        self._pinned_incidents.clear()
        self._refresh_pinned_view()

    def _on_pin_toggle(self):
        if not self._pin_active_var.get():
            for job in self._pinned_remove_jobs.values():
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
            self._pinned_remove_jobs.clear()
            self._pinned_incidents.clear()
        else:
            self._seed_pinned_from_active()
        self._refresh_pinned_view()

    def _seed_pinned_from_active(self):
        """Nạp lại khung pin dựa trên các cảnh báo nghiêm trọng đang tồn tại."""
        for etype, normalized_node in self._active_critical_alerts:
            match = next(
                (
                    ev for ev in self._incidents
                    if ev.get("event_type") == etype
                    and self._pin_node_key(ev.get("node", "")) == normalized_node
                ),
                None,
            )
            if match is not None:
                self._upsert_pinned_event(match)

    def _refresh_pinned_view(self):
        # Đang gom một lượt event: chưa vẽ, để cuối lượt vẽ đúng một lần.
        if getattr(self, "_pinned_refresh_suspended", False):
            return
        if not hasattr(self, "_pinned_items_frame"):
            return
        for widget in self._pinned_items_frame.winfo_children():
            widget.destroy()

        if not self._pin_active_var.get() or not self._pinned_incidents:
            self._pinned_items_frame.pack_forget()
            pin_off = not self._pin_active_var.get()
            self._pinned_empty.configure(
                text="Đã tắt khung pin" if pin_off else "Chưa có sự kiện pin",
                text_color=Style.TEXT_SUB,
            )
            self._pinned_empty.pack(fill="x", padx=14, pady=12)
            self.lbl_pinned_hint.configure(text="")
            return

        self._pinned_empty.pack_forget()
        self._show_pinned_items_frame()

        entries = pinned_layout.sort_entries(list(self._pinned_incidents.values()))

        # Bề rộng thật của khung; lần vẽ đầu tiên widget chưa được ánh xạ (1 px).
        w = self._pinned_items_frame.winfo_width()
        if w <= 1:
            w = self.pinned_panel.winfo_width() - 30
        if w <= 1:
            w = 360
        self._pinned_render_w = w

        # Một cột: mỗi sự cố một dòng ngang đầy bề rộng, cuộn dọc khi quá dài.
        for entry in entries:
            row = self._render_pinned_item(entry, w)
            row.pack(fill="x", pady=3)

        down_count = sum(1 for entry in entries if entry.get("status") == "down")
        if down_count:
            self.lbl_pinned_hint.configure(
                text=f"{down_count} ĐANG TỒN TẠI",
                text_color=Style.COLOR_DANGER,
            )
        else:
            self.lbl_pinned_hint.configure(text="ĐÃ PHỤC HỒI", text_color=Style.COLOR_SUCCESS)

    def _render_pinned_item(self, entry, panel_w: int = 360):
        """Tạo widget DÒNG cho một sự cố và TRẢ VỀ nó (không tự đặt vị trí)."""
        is_down = entry["status"] == "down"
        icon, incident_label, incident_color = _pinned_incident_style(entry)
        color = incident_color if is_down else Style.COLOR_SUCCESS

        row = ctk.CTkFrame(self._pinned_items_frame, fg_color=Style.BG_CARD,
                           corner_radius=8, border_color=color, border_width=1)

        right_text = _pinned_status_text(entry, panel_w)
        if panel_w >= 520:
            max_px = max(90, panel_w - (230 if is_down else 320))
        else:
            max_px = max(90, panel_w - 165)
        # Nút xoá riêng dòng này khỏi khung (không xoá lịch sử sự kiện).
        ctk.CTkButton(
            row, text="✕", width=24, height=22, corner_radius=6,
            fg_color="transparent", hover_color=Style.COLOR_DANGER,
            text_color=Style.TEXT_SUB, font=Style.FONT_BOLD_11,
            command=lambda k=entry["pin_key"]: self._delete_pinned_event(k),
        ).pack(side="right", padx=(0, 6))
        ctk.CTkLabel(
            row, text=right_text, font=Style.FONT_BOLD_11, text_color=color
        ).pack(side="right", padx=(10, 4))

        state_icon = "✓" if not is_down else icon
        target_text = f"{state_icon} {entry.get('display_target') or entry.get('node', '')}"
        ctk.CTkLabel(
            row,
            text=self._truncate_to_width(target_text, Style.FONT_BOLD_11, max_px),
            font=Style.FONT_BOLD_11, text_color=color, anchor="w",
        ).pack(side="left", padx=10, pady=6)

        title = entry.get("display_target") or entry.get("node", "")
        self._bind_pinned_context_menu(row, entry["pin_key"], title=title)
        return row

    @staticmethod
    def _pinned_incident_style(entry):
        """Trả về biểu tượng, nhãn và màu nhận diện của sự cố đang pin."""
        return _pinned_incident_style(entry)

    def _bind_pinned_context_menu(self, row, key: str, title: str = ""):
        """Gắn menu chuột phải xóa riêng dòng đang được pin."""
        menu = tk.Menu(row, tearoff=0)
        if title:
            # Dòng đầu chỉ để ĐỌC tên đầy đủ khi ô bị cắt chữ.
            menu.add_command(label=title, state="disabled")
            menu.add_separator()
        menu.add_command(label="🗑 Xóa sự kiện pin", command=lambda: self._delete_pinned_event(key))

        def show_menu(event):
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()

        def bind_recursive(widget):
            widget.bind("<Button-3>", show_menu, add="+")
            widget.bind("<Button-2>", show_menu, add="+")
            for child in widget.winfo_children():
                bind_recursive(child)

        bind_recursive(row)

    @staticmethod
    def _incident_from_log_row(row) -> dict:
        """Một dòng CSV → event nội bộ của nhật ký.

        Dòng CSV CŨ ghi phục hồi SDH là NODE_UP (kèm tên trạm SDH): phân loại lại
        ngay khi nạp để nhật ký, khung ghim và thao tác sau đó đều coi đó là SDH UP
        (tuyến) / SDH SCREEN UP (màn hình ROI). Sự cố nạp lại không còn câu thông
        báo nên chỉ có tên trạm để phân biệt.
        """
        event = {
            "time": row.get("timestamp", ""),
            "node": row.get("node", ""),
            "event_type": row.get("event_type", ""),
            "message": "",
            "is_ack": row.get("acknowledged") == "Yes",
        }
        if event["event_type"] == TYPE_UP:
            kind = EventFilter.recovery_kind(event)
            if kind in (TYPE_SDH_UP, TYPE_SDH_SCREEN_UP):
                event["event_type"] = kind
        return event

    def _load_recent_incidents(self):
        """Khôi phục tối đa 100 event gần nhất để có thể ACK sau khi mở lại app."""
        rows = self._logger.read_incidents(limit=_MAX_DISPLAY_ROWS)
        events = [self._incident_from_log_row(row) for row in rows]

        self._incidents = list(reversed(events))
        # Cả lượt khôi phục chỉ vẽ lại khung sự cố MỘT lần ở cuối.
        self._pinned_refresh_suspended = True
        try:
            for event in events:
                # Đợt MẤT GIÁM SÁT cũ KHÔNG được nạp lại thành sự cố đang mở: phiên
                # giám sát của nó đã kết thúc nên cảnh báo cũ không còn ý nghĩa. Dòng
                # vẫn nằm trong nhật ký (lịch sử) và vẫn ACK/xóa được như cũ.
                if event["event_type"] == TYPE_MONITOR_LOST:
                    continue
                if not event["is_ack"] and event["event_type"] in _PINNED_EVENT_TYPES:
                    if event["event_type"] in _CRITICAL_EVENT_TYPES:
                        self._active_critical_alerts.add(
                            self._alarm_key(event["event_type"], event["node"])
                        )
                    self._upsert_pinned_event(event)
                elif EventFilter.is_recovery_type(event["event_type"]):
                    self._resolve_alarm_node(event["node"])
                    self._mark_pinned_recovered(event)
            self._seed_pinned_from_active()
        finally:
            self._pinned_refresh_suspended = False
        # Sự cố cũ vừa nạp từ file log: đưa vào bộ phát âm thanh ở trạng thái tắt
        # tiếng để không hú còi ngay khi mở ứng dụng.
        adopt_silenced = getattr(self._audio, "adopt_silenced", None)
        if callable(adopt_silenced):
            try:
                adopt_silenced(set(self._active_critical_alerts))
            except Exception as e:
                print(f"[UI] Lỗi nạp sự cố cũ vào bộ phát âm thanh: {e}")
        self._refresh_pinned_view()
        self._rebuild_filtered_view()
        self._refresh_stats()

    def _has_open_node_down_incident(self, node: str) -> bool:
        """Trạm này có sự cố NODE_DOWN đang mở không (cảnh báo đang kêu HOẶC mục ghim loại node)."""
        station_key = EventFilter.normalize_node_key(node or "")
        if not station_key:
            return False
        if (TYPE_NODE, station_key) in self._active_critical_alerts:
            return True
        entry = self._pinned_incidents.get(station_key)
        return bool(
            entry
            and entry.get("status") == "down"
            and (entry.get("target_type") or "node") != "interface"
        )

    def _has_open_port_down_incident(self, event) -> bool:
        """ĐÚNG CỔNG của event này có mục ghim đang ở trạng thái "down" không."""
        key = EventFilter.target_key(event) if isinstance(event, dict) else ""
        if not key:
            return False
        entry = self._pinned_incidents.get(key)
        return bool(entry and entry.get("status") == "down")

    def _filtered_out_closes_open_incident(self, event) -> bool:
        """Event PHỤC HỒI bị bộ lọc của người vận hành loại: có sự cố ĐANG MỞ của
        cùng mục tiêu để đóng không?

        Chỉ những event như vậy mới được xử lý tiếp; còn lại bỏ hẳn — bộ lọc không
        được nuốt câu phục hồi (sự cố treo mãi), nhưng cũng không được làm sống lại
        một dòng phục hồi mà người trực đã chủ động chặn.
        """
        if not isinstance(event, dict):
            return False
        if not EventFilter.is_recovery_type(event.get("event_type", "")):
            return False
        meta = EventFilter.describe_target(event)
        if meta["target_type"] == "interface":
            return self._has_open_port_down_incident(event)
        return self._has_open_node_down_incident(meta["node"] or event.get("node", ""))

    def _opens_a_new_incident(self, event, event_type: str) -> bool:
        """Event này có ĐANG MỞ một sự cố mà sổ cảnh báo chưa có không?

        Dùng để bảo đảm "cứ thấy Down là báo": sự cố CHƯA có trong sổ (khoá cảnh
        báo nghiêm trọng / mục ghim của cổng) thì là sự cố MỚI, kể cả khi bộ đếm
        dòng lặp tưởng đây là dòng lặp (câu Up của lần trước bị mất ở tầng dưới nên
        bộ đếm vẫn nhớ trạng thái "down").

        - Loại NGHIÊM TRỌNG (NODE_DOWN / SDH_DOWN / SDH_STUCK): sổ là
          `_active_critical_alerts` (đúng khoá `_alarm_key`).
        - INTERFACE_DOWN: sổ là mục ghim CỦA ĐÚNG CỔNG đó chưa phục hồi; khung ghim
          đang tắt thì không kết luận được ⇒ trả False (giữ nguyên quyết định của bộ
          đếm dòng lặp).
        """
        if event_type in _CRITICAL_EVENT_TYPES:
            key = self._alarm_key(event_type, (event or {}).get("node", ""))
            return key not in self._active_critical_alerts
        if event_type == TYPE_INTERFACE:
            pin_var = getattr(self, "_pin_active_var", None)
            if pin_var is None or not pin_var.get():
                return False
            return not self._has_open_port_down_incident(event)
        return False

    def _process_events(self, events):
        grouped_events = self._group_neighbor_events(events)
        fresh_events = []
        report_events = []          # event MỚI và KHÔNG lặp → mới báo âm thanh
        filtered_out_skips = 0
        burst_folds = 0             # số lượt dòng láng giềng gộp vào loạt đang mở
        needs_full_rebuild = False
        # 1. Ghi log + cập nhật state + đưa vào danh sách nội bộ (chưa vẽ UI, chưa phát âm)
        # Cả lượt event chỉ vẽ lại khung sự cố MỘT lần ở cuối vòng lặp.
        # MỘT event lỗi KHÔNG được làm rơi cả lượt: lỗi ở event nào thì báo rồi đi
        # tiếp event kế (xem khối try/except trong vòng lặp).
        self._pinned_refresh_suspended = True
        try:
            for ev in grouped_events:
                queued_for_audio = False
                try:
                    # Event PHỤC HỒI mà bộ lọc của người vận hành đã loại (scraper gắn cờ
                    # `filtered_out`): có sự cố đang mở của đúng mục tiêu thì xử lý như một
                    # phục hồi BÌNH THƯỜNG (đóng cảnh báo, mục ghim phục hồi, log, nhật ký,
                    # tiếng phục hồi); không có gì để đóng thì bỏ hẳn — không log, không
                    # nhật ký, không âm thanh.
                    if ev.get("filtered_out") and not self._filtered_out_closes_open_incident(ev):
                        filtered_out_skips += 1
                        continue
                    # LOẠT dòng láng giềng: một loạt (từ _NEIGHBOR_BURST_COUNT dòng trong
                    # cửa sổ) là dấu hiệu NODE rớt ⇒ MỘT cảnh báo NODE_DOWN cho cả loạt.
                    # Dòng đến thêm khi loạt còn mở chỉ cập nhật số đếm / danh sách trạm,
                    # KHÔNG hú còi lại (bấm tắt còi một lần là im cho cả loạt).
                    if ev.get("is_neighbor_group"):
                        ev, folded = self._advance_neighbor_burst(ev)
                        if folded:
                            burst_folds += 1
                            needs_full_rebuild = True
                            continue
                    # Dòng "Node <tên> is Up." của trạm LUÔN là một PHỤC HỒI (ghi log, lên
                    # nhật ký, gửi âm thanh NODE_UP) — có hay không có sự cố NODE_DOWN
                    # đang mở. Dòng LẶP của cùng phục hồi vẫn bị bộ đếm chặn âm thanh bên
                    # dưới, nên "… is responding again …" rồi "Node … is Up." trong cửa sổ
                    # lặp chỉ kêu MỘT lần.
                    # Bộ đếm sự cố lặp phải thấy MỌI event theo đúng thứ tự xử lý, kể cả
                    # event không lên nhật ký: dòng lặp vẫn ghi log/giữ cảnh báo nhưng
                    # KHÔNG được hú còi lại cho cùng một sự cố. Riêng event ĐẠI DIỆN cho
                    # loạt láng giềng đã được giới hạn tần suất bằng cửa sổ 120 giây của
                    # chính loạt, nên luôn được báo.
                    #
                    # THỨ TỰ BẮT BUỘC: quyết định âm thanh + trạng thái cảnh báo đứng
                    # TRƯỚC và KHÔNG phụ thuộc vào ghi log / vẽ dòng. Thiếu tiếng cảnh báo
                    # là bỏ sót sự cố, còn lỗi ở khâu phụ (log, nhật ký, khung ghim) chỉ
                    # là khâu phụ — event đó vẫn phải được gửi cho âm thanh.
                    is_new_incident = (
                        True if ev.get("is_neighbor_burst")
                        else self._incident_tracker.observe(ev)
                    )
                    etype = ev.get("event_type", "")
                    node  = ev.get("node", "")
                    # DOWN LUÔN ĐƯỢC BÁO: event ĐANG MỞ một sự cố mà sổ cảnh báo /
                    # mục ghim chưa có (xem `_opens_a_new_incident`) là sự cố MỚI, bất
                    # kể bộ đếm dòng lặp nói gì. Bộ đếm chỉ nhận ra dòng lặp khi MỌI
                    # câu Up tới được giao diện; câu Up bị mất ở tầng dưới ⇒ cảnh báo
                    # vẫn mở mà bộ đếm vẫn nhớ "down" ⇒ lần rớt LẠI thật bị coi là dòng
                    # lặp và MẤT TIẾNG. Thà kêu thừa còn hơn bỏ sót sự cố.
                    if not is_new_incident and self._opens_a_new_incident(ev, etype):
                        is_new_incident = True
                    if etype in _CRITICAL_EVENT_TYPES:
                        self._active_critical_alerts.add(self._alarm_key(etype, node))
                        self._upsert_pinned_event(ev)
                    elif etype == TYPE_INTERFACE:
                        self._upsert_pinned_event(ev)
                    elif etype == TYPE_MONITOR_LOST:
                        # Mất giám sát: vào khung SỰ CỐ ĐANG DIỄN RA như một sự cố
                        # đang mở, nhưng KHÔNG thuộc _CRITICAL_EVENT_TYPES (không
                        # hú còi lặp; tiếng cảnh báo do bộ canh gửi).
                        self._upsert_pinned_event(ev)
                    elif EventFilter.is_recovery_type(etype):
                        # Up của MỘT CỔNG chỉ gỡ mục ghim của cổng đó; cảnh báo Node Down
                        # (và còi) của trạm chỉ đóng khi chính node/SDH báo Up.
                        if EventFilter.describe_target(ev)["target_type"] != "interface":
                            self._resolve_alarm_node(node)
                        self._mark_pinned_recovered(ev)
                    self._logger.log_incident(ev)
                    is_fresh, truncated = self._add_row(ev, rebuild=False)
                    if is_fresh:
                        fresh_events.append(ev)
                        if is_new_incident:
                            report_events.append(ev)
                            queued_for_audio = True
                        else:
                            # Dòng LẶP của cùng sự cố (cửa sổ 20 s): không hú còi
                            # lại. Ghi log chẩn đoán để phân biệt "im vì lặp" với
                            # "im vì lỗi" khi người trực báo mất âm báo.
                            self._log_audio_skip(
                                ev, "is_new_incident=False (dòng lặp trong cửa sổ 20 s)"
                            )
                    else:
                        # Event bị gộp vào dòng neighbor đã render sẵn -> badge/message
                        # của dòng đó đã đổi, phải rebuild toàn bộ mới cập nhật đúng.
                        needs_full_rebuild = True
                        self._log_audio_skip(
                            ev, "is_fresh=False (gộp vào dòng láng giềng đã có)"
                        )
                    needs_full_rebuild = needs_full_rebuild or truncated
                except Exception as e:
                    print(f"[UI] Lỗi xử lý event: {e}")
                    # Khâu phụ lỗi ⇒ coi như event MỚI và vẫn gửi cho âm thanh: im
                    # lặng vì một dòng log/nhật ký hỏng là mất sự cố thật.
                    if not queued_for_audio and isinstance(ev, dict):
                        report_events.append(ev)
                        queued_for_audio = True
        finally:
            self._pinned_refresh_suspended = False

        # 2. Vẽ event mới lên nhật ký TRƯỚC khi phát âm thanh. Khi có event bị
        # gộp vào dòng cũ hoặc danh sách vừa bị cắt bớt, phải rebuild toàn bộ
        # để khớp lại đúng nội dung; ngược lại chỉ cần chèn thêm các dòng mới
        # lên đầu, tránh huỷ/vẽ lại toàn bộ danh sách mỗi lần có event tới.
        # Lỗi ở khâu VẼ (khung ghim / nhật ký / thống kê) không được nuốt tiếng
        # cảnh báo ⇒ âm thanh nằm trong finally.
        try:
            self._refresh_pinned_view()
            if needs_full_rebuild:
                self._rebuild_filtered_view()
            else:
                for ev in fresh_events:
                    if self._row_visible(ev):
                        self._render_row(ev, insert_top=True)
                self._update_event_footer()
            self._refresh_stats()
        finally:
            # 3. Phát âm thanh sau khi event đã hiển thị, để không bị chen trước UI.
            # Các event neighbor bị gộp vào dòng đã tồn tại (is_fresh=False) không
            # phát lại âm thanh vì cảnh báo đó vẫn đang kêu liên tục; dòng LẶP của cùng
            # một sự cố cũng vậy (đã báo ở lần đầu, xem IncidentTracker).
            # MỘT lời gọi cho cả lượt: bộ phát âm thanh tự gộp beep/giọng nói và tự
            # quyết định còi theo đúng danh sách sự cố nghiêm trọng còn tồn tại.
            if report_events:
                self._notify_audio([
                    (ev.get("event_type", ""), ev.get("node", ""), EventFilter.voice_kind(ev))
                    for ev in report_events
                ])

        if burst_folds:
            print(f"[UI] Gộp {burst_folds} lượt dòng láng giềng vào loạt NODE DOWN đang mở.")
        if filtered_out_skips:
            print(f"[UI] Bỏ qua {filtered_out_skips} dòng phục hồi bị bộ lọc loại (không có sự cố đang mở).")
        print(f"[UI] Đã cập nhật {len(fresh_events)}/{len(grouped_events)} sự cố mới lên bảng.")

    def _log_audio_skip(self, event, reason: str):
        """Ghi MỘT dòng chẩn đoán khi một event bị loại khỏi âm thanh.

        Chỉ ghi log (qua `AudioAlert._log` → `logs/audio_diagnostic.log`), KHÔNG
        đổi hành vi phát âm thanh. Mọi lỗi ở khâu ghi log đều bị nuốt: log không
        bao giờ được làm rơi lượt event.
        """
        try:
            log = getattr(self._audio, "_log", None)
            if not callable(log):
                return
            event = event if isinstance(event, dict) else {}
            log(f"UI bỏ âm thanh: {event.get('event_type', '')}:"
                f"{str(event.get('node', ''))[:40]} — {reason}")
        except Exception:
            pass

    def _notify_audio(self, events):
        """Gửi MỘT lượt event cho bộ phát âm thanh kèm danh sách sự cố còn tồn tại.

        `events`: list (event_type, node) của đúng lượt này. Bộ phát âm thanh tự
        bật/tắt còi, phát một tiếng cảnh báo / một tiếng phục hồi và đọc một câu
        tóm tắt cho cả lượt; giao diện KHÔNG tạo luồng cho âm thanh nữa.
        """
        try:
            self._audio.notify(list(events), set(self._active_critical_alerts))
        except Exception as e:
            print(f"[UI] Lỗi gửi tín hiệu âm thanh: {e}")
            # Thà có ba tiếng cảnh báo còn hơn im: gửi thẳng tiếng báo động thô,
            # trong try/except RIÊNG để lỗi ở đây cũng không làm rơi lượt event.
            try:
                self._audio.beep_warning()
            except Exception as beep_error:
                print(f"[UI] Lỗi phát tiếng báo động: {beep_error}")
        self._sync_siren_ui()

    def _sync_siren_ui(self):
        """Đồng bộ chỉ báo còi trên giao diện theo trạng thái thật của bộ phát âm thanh."""
        siren_on = bool(getattr(self._audio, "siren_active", False))
        if siren_on and not self._siren_active:
            self._activate_siren_ui()
        elif not siren_on and self._siren_active:
            self._clear_siren_ui()

    def _play_sound_windows(self, event_type: str, node: str = ""):
        """Giữ tên cũ cho tương thích; chuyển thẳng một event cho bộ phát âm thanh."""
        self._notify_audio([(event_type, node)])

    def _activate_siren_ui(self):
        """Cập nhật UI khi siren đang kích hoạt."""
        self._siren_active = True
        self._show_siren_indicator(True)
        self._start_blink()

    def _clear_siren_ui(self):
        """Reset siren indicator after a recovery event."""
        self._siren_active = False
        self._stop_blink()
        self._show_siren_indicator(False)

    def _on_status_change(self, status):
        self._status_queue.put(status)

    # ──────────────────────── MẤT GIÁM SÁT ────────────────────
    # Xem _MONITOR_* ở đầu file: khi phiên SolarWinds hết hạn / mất mạng / cửa sổ
    # trình duyệt bị đóng, app không còn theo dõi được gì nữa ⇒ phải có MỘT event
    # trên nhật ký và TIẾNG CẢNH BÁO, thay vì im lặng.
    def _monitor_now(self) -> float:
        """Thời điểm hiện tại của bộ canh (đồng hồ tiêm được khi test)."""
        clock = self._monitor_clock
        return float(clock()) if callable(clock) else time.time()

    def _monitor_poll_interval(self) -> float:
        """Chu kỳ quét đang cấu hình, dùng cho ngưỡng `last_ok` quá cũ."""
        try:
            return float(self._scraper.config.get("poll_interval", _DEFAULT_SW_POLL))
        except Exception:
            return float(_DEFAULT_SW_POLL)

    def _monitor_watch_loop(self):
        """Nhịp `self.after` (5 giây): đọc health rồi cập nhật cảnh báo mất giám sát.

        Lỗi ở bộ canh KHÔNG được làm dừng vòng: nhịp kế tiếp luôn được hẹn lại.
        """
        try:
            self._check_monitor_health()
        except Exception as e:
            print(f"[UI] Lỗi bộ canh mất giám sát: {e}")
        finally:
            self.after(_MONITOR_WATCH_INTERVAL_MS, self._monitor_watch_loop)

    def _check_monitor_health(self, now=None):
        """Một lần canh: chỉ chạy khi người trực ĐANG bật giám sát."""
        now = self._monitor_now() if now is None else float(now)

        scraper = getattr(self, "_scraper", None)
        try:
            running = bool(scraper is not None and scraper.is_running())
        except Exception as e:
            print(f"[UI] Không đọc được trạng thái chạy của scraper: {e}")
            running = False

        if not running:
            # Người trực bấm DỪNG: kết thúc mọi cảnh báo mất giám sát đang mở mà
            # KHÔNG phát tiếng phục hồi (không còn gì để giám sát nữa).
            self._monitor_bad_since = None
            self._end_monitor_lost_round()
            return

        try:
            health = scraper.get_health()
        except Exception as e:
            print(f"[UI] Không đọc được tình trạng scraper: {e}")
            return

        decision = evaluate_monitor_health(
            health, now,
            bad_since=self._monitor_bad_since,
            poll_interval=self._monitor_poll_interval(),
        )
        if not decision["known"]:
            # Scraper bản cũ / đối tượng giả: KHÔNG biết ⇒ không báo, cũng không
            # đóng đợt mất đang mở (không được bịa ra một phục hồi).
            return

        self._monitor_bad_since = decision["bad_since"]
        if decision["lost"]:
            self._raise_monitor_lost(decision, now)
        else:
            self._clear_monitor_lost(decision, now)

    def _raise_monitor_lost(self, decision, now):
        """Mở đợt mất giám sát MỚI, hoặc nhắc lại tiếng mỗi 2 phút cho đợt đang mở."""
        open_round = self._monitor_lost_open
        if open_round is None:
            event = {
                "time": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                "node": _MONITOR_NODE_NAME,
                "event_type": TYPE_MONITOR_LOST,
                "message": f"Mất giám sát SolarWinds: {decision['reason']}",
            }
            self._monitor_lost_open = {
                "since": float(decision.get("since") or now),
                "event": event,
                "last_audio": float(now),
                "silenced": False,
            }
            # Đi CÙNG đường với event thường: log CSV, một dòng nhật ký, khung ghim
            # (sự cố đang mở) và tiếng cảnh báo MONITOR_LOST.
            self._process_events([event])
            return

        if open_round.get("silenced"):
            # Người trực đã bấm tắt còi (kill switch) hoặc ACK dòng đó: im cho hết
            # ĐỢT mất này. Đợt mất sau lại kêu.
            return
        if (float(now) - float(open_round.get("last_audio", now))) >= _MONITOR_LOST_REPEAT_SECONDS:
            open_round["last_audio"] = float(now)
            # Nhắc lại CHỈ tiếng: không thêm dòng nhật ký, không ghi log mới.
            self._notify_audio([(TYPE_MONITOR_LOST, _MONITOR_NODE_NAME, TYPE_MONITOR_LOST)])

    def _clear_monitor_lost(self, decision, now):
        """Kết nối đã trở lại: một event phục hồi MONITOR_UP (log, nhật ký, tiếng)."""
        open_round = self._monitor_lost_open
        if open_round is None:
            return
        self._monitor_lost_open = None
        minutes = max(1, int(round((float(now) - float(open_round.get("since", now))) / 60.0)))
        event = {
            "time": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
            "node": _MONITOR_NODE_NAME,
            "event_type": TYPE_MONITOR_UP,
            "message": f"Giám sát SolarWinds đã trở lại sau {minutes} phút",
        }
        open_round["event"] = event
        self._process_events([event])

    def _end_monitor_lost_round(self):
        """Kết thúc ĐỢT mất giám sát đang mở mà KHÔNG phát tiếng phục hồi.

        Dùng khi người trực bấm dừng giám sát: cảnh báo mất giám sát (và việc nhắc
        lại tiếng) phải kết thúc ngay, nhưng không được báo "đã trở lại" — app đâu
        còn theo dõi SolarWinds.
        """
        open_round = self._monitor_lost_open
        if open_round is None:
            return
        self._monitor_lost_open = None
        try:
            self._mark_pinned_recovered(open_round.get("event") or {})
        except Exception as e:
            print(f"[UI] Lỗi đóng mục ghim mất giám sát: {e}")

    def _silence_monitor_lost(self, event=None):
        """Ngừng NHẮC LẠI tiếng cho đợt mất giám sát đang mở (kill switch / ACK).

        `event` là dòng nhật ký vừa được ACK: chỉ tắt tiếng khi nó ĐÚNG là dòng của
        đợt đang mở (dòng của đợt cũ không được tắt tiếng đợt mới).
        """
        open_round = self._monitor_lost_open
        if open_round is None:
            return
        if event is not None:
            current = open_round.get("event") or {}
            same = current is event or (
                current.get("time") and current.get("time") == event.get("time")
            )
            if not same:
                return
        open_round["silenced"] = True

    # ──────────────────────── ROW RENDERING ───────────────────
    def _group_neighbor_events(self, events):
        grouped = []
        bucket = []
        for ev in events:
            msg = ev.get("message") or ev.get("msg") or ""
            if EventFilter.is_neighbor_event(msg):
                bucket.append(ev)
                continue
            if bucket:
                grouped.append(self._merge_neighbor_bucket(bucket))
                bucket = []
            grouped.append(ev)
        if bucket:
            grouped.append(self._merge_neighbor_bucket(bucket))
        return grouped

    def _merge_neighbor_bucket(self, bucket):
        first = dict(bucket[0])
        first["base_message"] = first.get("message") or first.get("msg") or ""
        first["neighbor_count"] = len(bucket)
        first["is_neighbor_group"] = True
        first["event_type"] = first.get("event_type") or TYPE_INTERFACE
        first["neighbor_nodes"] = self._neighbor_bucket_nodes(bucket)
        first["message"] = self._format_neighbor_message(first)
        return first

    @staticmethod
    def _neighbor_bucket_nodes(bucket) -> list:
        """Tên các TRẠM báo trong một lượt dòng láng giềng (bỏ trùng, giữ thứ tự)."""
        names = []
        for ev in bucket:
            name = EventFilter.describe_target(ev)["node"] or ev.get("node", "")
            if name and name not in names:
                names.append(name)
        return names

    # ──────────────────────── LOẠT DÒNG LÁNG GIỀNG ────────────
    # Xem _NEIGHBOR_BURST_COUNT / _NEIGHBOR_BURST_WINDOW_SECONDS ở đầu file: một LOẠT
    # dòng "The neighbor … on Node <trạm> went down." là dấu hiệu node rớt (mạng
    # chuyển kênh tín hiệu) nên phải hú còi NODE_DOWN, nhưng chỉ MỘT lần cho cả loạt.

    def _neighbor_now(self) -> float:
        """Thời điểm hiện tại của LOẠT láng giềng (đồng hồ tiêm được khi test)."""
        clock = self._neighbor_clock
        return clock() if callable(clock) else time.monotonic()

    def _neighbor_burst_size(self) -> int:
        return int(self._neighbor_burst_count)

    def _neighbor_burst_seconds(self) -> float:
        return float(self._neighbor_burst_window_seconds)

    def _neighbor_burst_message(self, burst) -> str:
        """Nội dung nhật ký của LOẠT: 'NEIGHBOR x3: BCC01…, BCC02…, TC2…'."""
        label = f"NEIGHBOR x{burst.get('count', 1)}"
        names = list(burst.get("nodes") or [])
        return f"{label}: {', '.join(names)}" if names else label

    def _neighbor_burst_event(self, event, burst) -> dict:
        """Event NODE_DOWN ĐẠI DIỆN cho cả loạt láng giềng (MỘT dòng nhật ký).

        `node` là TRẠM ĐẦU TIÊN của loạt: nhờ vậy khoá cảnh báo trong
        `_active_critical_alerts` là `(TYPE_NODE, normalize_node_key(<trạm đầu>))`,
        đúng khoá mà thao tác XÁC NHẬN / XOÁ của người trực dùng để đóng dòng
        NODE_DOWN này (`_ack_event` / `_delete_event`). Không có câu phục hồi tự động
        nào cho loạt: dòng "… came up." của láng giềng vẫn bị bỏ qua như trước.
        """
        return {
            "time": event.get("time", ""),
            "node": burst.get("node") or event.get("node", ""),
            "message": self._neighbor_burst_message(burst),
            "event_type": TYPE_NODE,
            "is_neighbor_burst": True,
            "neighbor_count": burst.get("count", 1),
            "neighbor_nodes": list(burst.get("nodes") or []),
            "display_target": f"NEIGHBOR x{burst.get('count', 1)}",
            "target_type": "node",
        }

    def _advance_neighbor_burst(self, event):
        """Cập nhật LOẠT láng giềng cho MỘT lượt dòng neighbor. Trả về (event, folded).

          * loạt chưa đủ ngưỡng ⇒ trả NGUYÊN event (vẫn là sự cố mức cổng như trước);
          * loạt VỪA đủ ngưỡng ⇒ trả event NODE_DOWN đại diện cho cả loạt (báo một lần);
          * loạt ĐANG MỞ (trong cửa sổ) ⇒ `folded=True`: chỉ cập nhật số đếm / danh
            sách trạm của dòng nhật ký, KHÔNG báo âm thanh lần nữa.

        Hết `_NEIGHBOR_BURST_WINDOW_SECONDS` giây không có dòng láng giềng nào thì
        loạt kết thúc; loạt sau là một cảnh báo MỚI.
        """
        now = self._neighbor_now()
        arrived = int(event.get("neighbor_count") or 1)
        burst = self._neighbor_burst
        if burst is not None and (now - burst["last_time"]) > self._neighbor_burst_seconds():
            burst = None                       # hết cửa sổ: loạt cũ đã kết thúc
        if burst is None:
            burst = {
                "count": 0, "nodes": [], "last_time": now,
                "promoted": False, "row": None, "node": "",
            }
        burst["count"] += arrived
        burst["last_time"] = now
        for name in (event.get("neighbor_nodes") or []):
            if name and name not in burst["nodes"]:
                burst["nodes"].append(name)
        self._neighbor_burst = burst

        if burst["count"] < self._neighbor_burst_size():
            return event, False

        if not burst["node"]:
            burst["node"] = (burst["nodes"] or [event.get("node", "")])[0]

        if burst["promoted"]:
            row = burst.get("row")
            if row is not None:
                row["message"] = self._neighbor_burst_message(burst)
                row["display_target"] = f"NEIGHBOR x{burst['count']}"
                row["neighbor_count"] = burst["count"]
                row["neighbor_nodes"] = list(burst["nodes"])
                row["time"] = event.get("time") or row.get("time", "")
            return None, True

        burst["promoted"] = True
        promoted = self._neighbor_burst_event(event, burst)
        burst["row"] = promoted
        return promoted, False

    def _format_neighbor_message(self, entry) -> str:
        base = entry.get("base_message") or entry.get("message") or ""
        count = entry.get("neighbor_count", 1)
        return f"{base} (gộp {count} sự kiện)" if count > 1 else base

    def _parse_event_time(self, ev):
        try:
            return datetime.strptime(ev.get("time", ""), "%d/%m/%Y %H:%M:%S")
        except (ValueError, TypeError):
            return None

    def _merge_with_recent_neighbor(self, event) -> bool:
        """Gộp một neighbor-event mới vào dòng neighbor gần nhất nếu cùng
        node/loại và nằm trong cửa sổ _neighbor_group_window_seconds, để
        tránh tạo hàng loạt dòng riêng lẻ khi neighbor rung lắc liên tục."""
        if not self._incidents:
            return False
        recent = self._incidents[0]
        if not recent.get("is_neighbor_group"):
            return False
        if self._pin_node_key(recent.get("node", "")) != self._pin_node_key(event.get("node", "")):
            return False
        if recent.get("event_type") != event.get("event_type"):
            return False

        recent_time = self._parse_event_time(recent)
        new_time = self._parse_event_time(event)
        if recent_time is None or new_time is None:
            return False
        if abs((new_time - recent_time).total_seconds()) > self._neighbor_group_window_seconds:
            return False

        recent["neighbor_count"] = recent.get("neighbor_count", 1) + event.get("neighbor_count", 1)
        recent["time"] = event.get("time") or recent.get("time")
        recent["message"] = self._format_neighbor_message(recent)
        return True

    def _add_row(self, event, rebuild=True):
        """Chèn event vào danh sách incident. Trả về (is_fresh, truncated):
        is_fresh=False nghĩa là event đã được gộp vào một dòng neighbor có
        sẵn (không cần vẽ dòng mới); truncated=True nghĩa là danh sách vừa
        bị cắt bớt nên view cần rebuild toàn bộ."""
        if event.get("is_neighbor_group") and self._merge_with_recent_neighbor(event):
            if rebuild:
                self._rebuild_filtered_view()
            return False, False

        self._incidents.insert(0, event)

        truncated = len(self._incidents) > _MAX_DISPLAY_ROWS
        if truncated:
            self._incidents = self._incidents[:_MAX_DISPLAY_ROWS]

        if rebuild:
            self._rebuild_filtered_view()
        return True, truncated

    def _truncate_to_width(self, text: str, font_spec, max_px: int) -> str:
        """Cắt chuỗi cho vừa max_px theo bề rộng pixel THỰC của font (không cắt
        theo số ký tự cố định), thêm dấu … khi bị cắt. Nhờ vậy tên node/interface
        dài không tràn sang cột kế bên và làm lệch cột LOẠI."""
        text = text or ""
        try:
            import tkinter.font as tkfont
            if not hasattr(self, "_measure_font_cache"):
                self._measure_font_cache = {}
            key = tuple(font_spec)
            f = self._measure_font_cache.get(key)
            if f is None:
                family = font_spec[0]
                size = font_spec[1] if len(font_spec) > 1 else 12
                weight = font_spec[2] if len(font_spec) > 2 else "normal"
                f = tkfont.Font(family=family, size=-abs(int(size)), weight=weight)
                self._measure_font_cache[key] = f
            if f.measure(text) <= max_px:
                return text
            ellipsis = "…"
            while text and f.measure(text + ellipsis) > max_px:
                text = text[:-1]
            return (text + ellipsis) if text else ellipsis
        except Exception:
            # Fallback thô nếu không đo được font.
            return text if len(text) <= 24 else text[:23] + "…"

    def _render_row(self, event, insert_top=False):
        etype = event.get("event_type", "")
        display_target = event.get("display_target") or event.get("node", "")
        target_type = event.get("target_type", "node")
        row = ctk.CTkFrame(self.event_scroll, fg_color=Style.BG_CARD, corner_radius=12)
        if insert_top:
            # Chỉ lấy các dòng ĐÃ được pack và loại chính row vừa tạo ra.
            # Không dùng winfo_children()[0]: ngay sau khi tạo, row đã là con
            # của event_scroll nên winfo_children() có chứa chính nó -> khi danh
            # sách trống sẽ thành pack(before=row) và Tkinter báo lỗi "isn't
            # packed", làm event thời gian thực không hiển thị. pack_slaves()
            # trả về đúng thứ tự hiển thị nên dòng mới luôn nằm trên cùng.
            packed_rows = [w for w in self.event_scroll.pack_slaves() if w is not row]
            if packed_rows:
                row.pack(fill="x", pady=6, padx=10, before=packed_rows[0])
            else:
                row.pack(fill="x", pady=6, padx=10)
        else:
            row.pack(fill="x", pady=6, padx=10)

        # High-Density Warn: Determine base color
        is_down = etype in (TYPE_NODE, TYPE_SDH_DOWN, TYPE_SDH_STUCK)
        is_ack  = event.get("is_ack", False)
        is_neighbor = event.get("is_neighbor_group", False)
        
        if is_ack:
            row.default_bg = _COLOR_ROW_ACK
            row.hover_bg   = Style.adjust_brightness(_COLOR_ROW_ACK, 0.04)
        elif is_neighbor:
            row.default_bg = Style.BG_CARD
            row.hover_bg   = Style.adjust_brightness(Style.BG_CARD, 0.04)
        else:
            row.default_bg = Style.SURFACE_DANGER if is_down else Style.BG_CARD
            row.hover_bg   = Style.SURFACE_DANGER_HOVER if is_down else Style.adjust_brightness(Style.BG_CARD, 0.04)
        
        row.configure(fg_color=row.default_bg)

        # Hover Effect: Subtle brightness shift (Aware of Ack state)
        row.is_ack = is_ack
        def on_enter(e): 
            if not getattr(row, 'is_ack', False):
                row.configure(fg_color=row.hover_bg)
        def on_leave(e): 
            if not getattr(row, 'is_ack', False):
                row.configure(fg_color=row.default_bg)
        row.bind("<Enter>", on_enter)
        row.bind("<Leave>", on_leave)

        self._display_rows.append(row)
        row.columnconfigure(0, minsize=130)
        row.columnconfigure(1, minsize=250)
        row.columnconfigure(2, minsize=120)
        row.columnconfigure(3, weight=1)
        row.columnconfigure(4, minsize=90)

        msg = event.get("message") or event.get("msg", "")
        node = event.get("node", "")
        event_meta = EventFilter.describe_target(event)
        display_target = event.get("display_target") or event_meta["display_target"]
        target_type = event.get("target_type") or event_meta["target_type"]
        event["display_target"] = display_target
        event["target_type"] = target_type
        event["interface"] = event.get("interface") or event_meta["interface"]
        time_str = event.get("time", "")[:16]

        # Badge colors for Stitch (tuple tự đổi theo theme)
        badge_cfg = {
            TYPE_NODE:      (("#991b1b", "#ffffff"), Style.BADGE_NODE_BG),
            TYPE_INTERFACE: (("#92400e", "#ffffff"), Style.BADGE_IF_BG),
            TYPE_UP:        (("#065f46", "#ffffff"), Style.BADGE_UP_BG),
            TYPE_SDH_DOWN:  (("#1e40af", "#ffffff"), Style.BADGE_SDH_BG),
            TYPE_SDH_STUCK: (("#7c2d12", "#ffffff"), ("#fed7aa", "#4a2412")),
            TYPE_SDH_UP:        (("#4a148c", "#ffffff"), Style.BADGE_SDH_BG),
            TYPE_SDH_SCREEN_UP: (("#4a148c", "#ffffff"), Style.BADGE_SDH_BG),
            TYPE_MONITOR_LOST:  (("#7c2d12", "#ffffff"), ("#fed7aa", "#4a2412")),
        }
        fg, bg = badge_cfg.get(etype, (Style.TEXT_MAIN, Style.BG_CARD))
        
        badge_text = _log_type_label(event, target_type)

        # Content Rendering
        # cho phép hiển thị dài hơn một chút trước khi cắt để giảm dấu … quá sớm
        ctk.CTkLabel(row, text=time_str, font=Style.FONT_MAIN_12, text_color=Style.TEXT_SUB, width=130, anchor="w"
                     ).grid(row=0, column=0, padx=(20, 10), pady=10, sticky="w")

        node_color = Style.COLOR_DANGER if "DOWN" in badge_text else Style.TEXT_MAIN
        # Bọc tên trong khung cố định 250px + tắt tự co giãn: text dài sẽ bị cắt
        # ở mép khung (không có "…") và grid không bị nới rộng nên cột LOẠI luôn
        # thẳng hàng, không bị đẩy sang phải ở các dòng tên dài.
        name_holder = ctk.CTkFrame(row, fg_color="transparent", width=250, height=28)
        name_holder.grid(row=0, column=1, padx=(20, 10), sticky="w")
        name_holder.grid_propagate(False)
        name_holder.pack_propagate(False)
        ctk.CTkLabel(name_holder, text=display_target, font=Style.FONT_BOLD_14,
                     anchor="w", text_color=node_color).pack(side="left", fill="both", expand=True)

        badge = ctk.CTkLabel(row, text=badge_text, font=Style.FONT_BOLD_12,
                             fg_color=bg, text_color=fg, width=100, height=26, corner_radius=6)
        badge.grid(row=0, column=2, padx=(20, 10), sticky="w")

        ctk.CTkLabel(row, text=msg[:100], font=Style.FONT_MAIN_13, text_color=Style.TEXT_MAIN, anchor="w"
                      ).grid(row=0, column=3, padx=(20, 20), sticky="ew")

        # Menu chuột phải: Copy + Xóa (thay cho các nút trên mỗi dòng cho gọn).
        self._bind_row_context_menu(row, event)

    def _set_filter(self, mode):
        self._display_filter = mode
        self._update_filter_buttons()
        self._rebuild_filtered_view()

    def _update_filter_buttons(self):
        btn_map = {
            _FILTER_ALL:  (self.btn_flt_all,  Style.COLOR_PRIMARY),
            _FILTER_DOWN: (self.btn_flt_down, Style.COLOR_PRIMARY),
            _FILTER_UP:   (self.btn_flt_up,   Style.COLOR_PRIMARY),
        }
        inactive_color = Style.SURFACE_CONTAINER_HIGH
        for mode, (btn, active_color) in btn_map.items():
            btn.configure(fg_color=active_color if mode == self._display_filter else inactive_color)

    def _rebuild_filtered_view(self):
        for widget in self.event_scroll.winfo_children():
            widget.destroy()
        self._display_rows = []
        for ev in self._incidents:
            if self._row_visible(ev):
                self._render_row(ev)
        self._update_event_footer()

    def _update_event_footer(self):
        if not hasattr(self, "lbl_event_footer"):
            return
        shown = len([ev for ev in self._incidents if self._row_visible(ev)])
        total = len(self._incidents)
        self.lbl_event_footer.configure(text=f"HIỂN THỊ {shown} / {total} SỰ KIỆN")

    def _row_visible(self, event) -> bool:
        etype = event.get("event_type", "")
        if self._display_filter == _FILTER_ALL:
            return True
        if self._display_filter == _FILTER_DOWN:
            return etype in (TYPE_NODE, TYPE_INTERFACE, TYPE_SDH_DOWN, TYPE_SDH_STUCK,
                             TYPE_MONITOR_LOST)
        if self._display_filter == _FILTER_UP:
            return EventFilter.is_recovery_type(etype)
        return True

    # ──────────────────────── ACTIONS ─────────────────────────
    def _copy_event_text(self, ev):
        parts = [
            ev.get("time", ""),
            ev.get("node", ""),
            ev.get("event_type", ""),
            ev.get("message") or ev.get("msg", ""),
        ]
        text = " | ".join(part for part in parts if part)
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.update_idletasks()
            print(f"[UI] Đã copy nội dung sự kiện: {text}")
        except Exception as e:
            messagebox.showerror("Lỗi copy", f"Không thể copy nội dung sự kiện: {e}")

    def _bind_row_context_menu(self, row, event):
        """Gắn menu chuột phải (ACK + Copy + Xóa) cho một dòng sự kiện và widget con."""
        menu = tk.Menu(row, tearoff=0)
        # ACK chỉ có ý nghĩa với sự cố (DOWN), không áp dụng cho sự kiện phục hồi
        # (kể cả phục hồi SDH ghi riêng là SDH_UP / SDH_SCREEN_UP).
        if not EventFilter.is_recovery_type(event.get("event_type", "")) and not event.get("is_ack"):
            menu.add_command(label="✅ Xác nhận (ACK)",
                             command=lambda r=row, e=event: self._ack_event(r, e))
            menu.add_separator()
        menu.add_command(label="📋 Copy nội dung", command=lambda e=event: self._copy_event_text(e))
        menu.add_separator()
        menu.add_command(label="🗑 Xóa sự kiện", command=lambda e=event: self._delete_event(e))

        def show_menu(ev):
            try:
                menu.tk_popup(ev.x_root, ev.y_root)
            finally:
                menu.grab_release()

        # Bind cho cả dòng và mọi widget con để chuột phải ở đâu cũng ra menu.
        def bind_recursive(widget):
            # Nút phải: Windows/Linux dùng <Button-3>, macOS dùng <Button-2>.
            widget.bind("<Button-3>", show_menu, add="+")
            widget.bind("<Button-2>", show_menu, add="+")
            for child in widget.winfo_children():
                bind_recursive(child)

        bind_recursive(row)

    def _ack_event(self, row, ev):
        """Xác nhận một sự cố: cập nhật màu tại chỗ, tắt còi nếu hết cảnh báo."""
        ev["is_ack"] = True  # Persist state in data
        if ev.get("event_type") in (TYPE_NODE, TYPE_SDH_DOWN, TYPE_SDH_STUCK):
            self._active_critical_alerts.discard(
                self._alarm_key(ev.get("event_type", ""), ev.get("node", ""))
            )
            self._audio.sync_active(set(self._active_critical_alerts))
            self._sync_siren_ui()
        if ev.get("event_type") == TYPE_MONITOR_LOST:
            # ACK dòng MẤT GIÁM SÁT: ngừng NHẮC LẠI tiếng cho đợt mất này.
            self._silence_monitor_lost(ev)
        if ev.get("event_type") in (TYPE_SDH_DOWN, TYPE_SDH_STUCK):
            self._vision.ack_all_active()
        # Tô lại màu ACK tại chỗ thay vì rebuild toàn bộ danh sách.
        try:
            row.is_ack = True
            row.default_bg = _COLOR_ROW_ACK
            row.hover_bg = Style.adjust_brightness(_COLOR_ROW_ACK, 0.04)
            row.configure(fg_color=_COLOR_ROW_ACK)
        except Exception:
            pass
        self._refresh_stats()
        # Ghi CSV ở luồng nền để không chặn UI.
        threading.Thread(
            target=self._logger.acknowledge_incident,
            args=(ev.get("time"), ev.get("node")),
            daemon=True,
        ).start()

    def _delete_event(self, ev):
        confirm = messagebox.askyesno("Xóa sự kiện", "Bạn có chắc muốn xóa sự kiện này không?")
        if not confirm:
            return

        deleted = self._logger.delete_incident(
            ev.get("time", ""),
            ev.get("node", ""),
            ev.get("event_type", ""),
        )
        if ev.get("event_type") in _CRITICAL_EVENT_TYPES and not ev.get("is_ack"):
            # Sự cố nghiêm trọng chưa xác nhận bị xoá → còi phải theo danh sách mới.
            self._active_critical_alerts.discard(
                self._alarm_key(ev.get("event_type", ""), ev.get("node", ""))
            )
            self._audio.sync_active(set(self._active_critical_alerts))
            self._sync_siren_ui()
        try:
            self._incidents.remove(ev)
        except ValueError:
            pass
        self._rebuild_filtered_view()
        self._refresh_stats()
        if not deleted:
            print("[UI] Không tìm thấy bản ghi CSV tương ứng để xóa.")

    def _ack_all(self):
        # ACK không làm đổi điều kiện hiển thị của dòng nào (event_type giữ nguyên),
        # nên chỉ cần tô lại màu tại chỗ thay vì hủy + dựng lại toàn bộ danh sách
        # (thao tác cực nặng, chính là nguyên nhân gây đơ trước đây).
        ack_hover = Style.adjust_brightness(_COLOR_ROW_ACK, 0.04)
        for row_widget in self._display_rows:
            try:
                row_widget.is_ack = True
                row_widget.default_bg = _COLOR_ROW_ACK
                row_widget.hover_bg = ack_hover
                row_widget.configure(fg_color=_COLOR_ROW_ACK)
            except Exception:
                pass
        for ev in self._incidents:
            ev["is_ack"] = True  # Persist state in data
        self._active_critical_alerts.clear()
        self._vision.ack_all_active()
        self._silence_monitor_lost()
        self._kill_all_alerts()
        self._audio.sync_active(set())
        self._sync_siren_ui()
        self._refresh_stats()
        # Ghi CSV ở luồng nền để không chặn UI khi file log lớn.
        threading.Thread(
            target=self._logger.acknowledge_all_incidents, daemon=True
        ).start()

    def _reset_stats(self):
        """Reset bộ đếm và xóa log ngày hôm nay."""
        if messagebox.askyesno("Xác nhận", "Bạn có chắc muốn Reset bộ đếm và xóa log ngày hôm nay?"):
            self._logger.reset_today_stats()
            self._refresh_stats()
            self._clear_display()
            messagebox.showinfo("Thành công", "Đã reset bộ đếm dữ liệu.")

    def _kill_all_alerts(self):
        """
        KILL SWITCH — Dừng ngay lập tức:
        - winsound siren (SND_PURGE)
        - TTS queue (clear + restart worker)
        Các sự cố đang tồn tại được ghi nhớ là đã tắt tiếng.
        """
        self._audio.kill_switch()
        # Kill switch cũng là "tôi đã biết": ngừng nhắc lại tiếng MẤT GIÁM SÁT cho
        # đợt đang mở (đợt mất sau lại kêu).
        self._silence_monitor_lost()
        self._sync_siren_ui()
        if self._siren_active:
            # Đối tượng âm thanh không có `siren_active` → vẫn phải tắt chỉ báo còi.
            self._clear_siren_ui()
        print("[UI] Kill switch: Đã dừng tất cả âm thanh và giọng nói.")

    # Alias để tương thích với scada_local_monitor.py
    def _stop_siren_only(self):
        self._kill_all_alerts()

    def _clear_display(self):
        for w in self._display_rows:
            try:
                w.destroy()
            except Exception:
                pass
        self._display_rows = []
        self._incidents.clear()
        self._update_event_footer()

    def _reset_count(self):
        confirm = messagebox.askyesno("↺ Reset bộ đếm",
                                       "Bạn có chắc muốn reset bộ đếm thống kê hôm nay không?\n"
                                       "Dữ liệu log CSV sẽ không bị xóa.")
        if confirm:
            try:
                self._logger.reset_today_stats()
            except AttributeError:
                pass
            for lbl in (self.lbl_total, self.lbl_node, self.lbl_iface, self.lbl_unack):
                lbl.configure(text="0")

    # ──────────────────────── FILTER CRUD ─────────────────────
    def _load_filters(self):
        import json
        old_path    = os.path.join(os.path.dirname(self._filters_path), "blacklist.json")
        path_to_use = self._filters_path
        if os.path.exists(old_path) and not os.path.exists(self._filters_path):
            path_to_use = old_path
        if os.path.exists(path_to_use):
            try:
                with open(path_to_use, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    EventFilter.node_blacklist    = set(data.get("blacklist", []))
                    EventFilter.node_whitelist    = set(data.get("whitelist", []))
                    EventFilter.keyword_blacklist = set(data.get("keywords",  []))
            except Exception:
                EventFilter.node_blacklist    = set()
                EventFilter.node_whitelist    = set()
                EventFilter.keyword_blacklist = set()

    def _save_filters(self):
        import json
        try:
            os.makedirs(os.path.dirname(self._filters_path), exist_ok=True)
            data = {
                "blacklist": list(EventFilter.node_blacklist),
                "whitelist": list(EventFilter.node_whitelist),
                "keywords":  list(EventFilter.keyword_blacklist),
            }
            with open(self._filters_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=4)
        except Exception as e:
            print(f"Error saving filters: {e}")

    def _add_to_blacklist(self):
        if not hasattr(self, 'ent_blacklist'):
            return
        node = self.ent_blacklist.get().strip()
        if node:
            EventFilter.node_blacklist.add(node)
            self.ent_blacklist.delete(0, "end")
            self._refresh_filters_ui(); self._save_filters()

    def _remove_from_blacklist(self, node):
        EventFilter.node_blacklist.discard(node)
        self._refresh_filters_ui(); self._save_filters()

    def _add_to_whitelist(self):
        if not hasattr(self, 'ent_whitelist'):
            return
        node = self.ent_whitelist.get().strip()
        if node:
            EventFilter.node_whitelist.add(node)
            self.ent_whitelist.delete(0, "end")
            self._refresh_filters_ui(); self._save_filters()

    def _remove_from_whitelist(self, node):
        EventFilter.node_whitelist.discard(node)
        self._refresh_filters_ui(); self._save_filters()

    def _add_to_keyword_blacklist(self):
        if not hasattr(self, 'ent_keyword'):
            return
        kw = self.ent_keyword.get().strip()
        if kw:
            EventFilter.keyword_blacklist.add(kw)
            self.ent_keyword.delete(0, "end")
            self._refresh_filters_ui(); self._save_filters()

    def _remove_from_keyword_blacklist(self, kw):
        EventFilter.keyword_blacklist.discard(kw)
        self._refresh_filters_ui(); self._save_filters()

    def _refresh_filters_ui(self):
        if not all(hasattr(self, attr) for attr in ('whitelist_scroll', 'blacklist_scroll', 'keyword_scroll')):
            return
        # Whitelist
        for w in self.whitelist_scroll.winfo_children(): w.destroy()
        for i, node in enumerate(sorted(EventFilter.node_whitelist)):
            self._make_filter_tag(self.whitelist_scroll, node, self._remove_from_whitelist, i)
        # Blacklist
        for w in self.blacklist_scroll.winfo_children(): w.destroy()
        for i, node in enumerate(sorted(EventFilter.node_blacklist)):
            self._make_filter_tag(self.blacklist_scroll, node, self._remove_from_blacklist, i)
        # Keywords
        for w in self.keyword_scroll.winfo_children(): w.destroy()
        for i, kw in enumerate(sorted(EventFilter.keyword_blacklist)):
            self._make_filter_tag(self.keyword_scroll, kw, self._remove_from_keyword_blacklist, i)
        # Dòng trạng thái: whitelist khác rỗng nghĩa là CHỈ giám sát các trạm trong đó.
        if hasattr(self, 'lbl_filter_state'):
            whitelist_count = len(EventFilter.node_whitelist)
            if whitelist_count:
                self.lbl_filter_state.configure(
                    text=f"⚠ Đang CHỈ giám sát {whitelist_count} trạm trong danh sách đầu; mọi trạm khác bị bỏ qua.",
                    text_color=Style.COLOR_WARNING,
                )
            else:
                self.lbl_filter_state.configure(
                    text=(f"Đang giám sát tất cả các trạm, trừ {len(EventFilter.node_blacklist)} trạm bỏ qua "
                          f"và {len(EventFilter.keyword_blacklist)} từ khóa."),
                    text_color=Style.TEXT_SUB,
                )

    def _make_filter_tag(self, parent, text, remove_callback, row):
        tag = ctk.CTkFrame(parent, fg_color=("gray85", "#2d3436"), corner_radius=8)
        tag.grid(row=row, column=0, padx=4, pady=4, sticky="ew")
        tag.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            tag, text=text, font=Style.FONT_MAIN_11, anchor="w",
            justify="left", wraplength=520
        ).grid(row=0, column=0, padx=(10, 8), pady=8, sticky="ew")
        ctk.CTkButton(
            tag, text="XÓA", width=56, height=26, fg_color=Style.SURFACE_CONTAINER_HIGH,
            hover_color=Style.COLOR_DANGER, font=Style.FONT_BOLD_11,
            command=lambda t=text: remove_callback(t)
        ).grid(row=0, column=1, padx=(0, 8), pady=8, sticky="e")

    # ──────────────────────── SOUND TESTS ─────────────────────
    def _test_siren_sound(self):
        # KHÔNG dùng `stop_siren` trần: nó là `stop_all_sounds()` và đặt
        # `_siren_type = None` ⇒ còi của sự cố THẬT đang mở bị tắt mà không ai dựng
        # lại. `_end_sound_test` tắt còi thử RỒI `sync_active(...)` để còi thật hú lại.
        self._audio.start_siren(TYPE_NODE)
        self.after(3000, self._end_sound_test)

    def _test_beep_sound(self):
        self._audio.beep_warning(TYPE_INTERFACE)

    def _test_up_sound(self):
        self._audio.play_success_chime(TYPE_UP)

    def _test_voice_sound(self):
        if not self._audio.voice_available:
            messagebox.showwarning("🗣️ Voice TTS",
                "Giọng nói chưa sẵn sàng.\nKiểm tra lại Windows Speech hoặc bật lại công tắc Giọng nói.")
            return
        # Gọi trigger cảnh báo Node Down giả lập
        self._audio.trigger(TYPE_NODE, node="SW-TEST-TRAM-ABC")
        # Như `_test_siren_sound`: hết lượt thử phải TRẢ còi lại cho sự cố thật.
        self.after(3000, self._end_sound_test)

    def _test_alert_sound(self, event_type: str):
        """Nghe thử đúng âm thanh của một loại cảnh báo trong danh sách."""
        try:
            if event_type in _CRITICAL_EVENT_TYPES:
                self._audio.start_siren(event_type)
                self.after(3000, self._end_sound_test)
            elif event_type == TYPE_INTERFACE:
                self._audio.beep_warning(event_type)
            elif event_type == TYPE_MONITOR_LOST:
                # Nghe thử tiếng cảnh báo mất giám sát (còi riêng do bộ phát âm
                # thanh quyết định theo loại này).
                self._audio.beep_warning(event_type)
            elif event_type == TYPE_UP:
                self._audio.play_success_chime(event_type)
        except Exception as e:
            print(f"[UI] Lỗi thử âm thanh {event_type}: {e}")

    def _end_sound_test(self):
        """Hết lượt nghe thử: tắt còi thử rồi trả còi lại cho sự cố thật đang tồn tại."""
        try:
            self._audio.stop_siren()
            self._audio.sync_active(set(self._active_critical_alerts))
        except Exception as e:
            print(f"[UI] Lỗi kết thúc thử âm thanh: {e}")

    # Consolidated handlers moved to top group (~line 740)

    def _trigger_test_incident(self):
        import random
        is_up_test = random.choice([True, False])
        test_event = {
            "time":       datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
            "node":       "TRAM-GIA-LAP-TEST",
            "message":    "[TEST] Node is Up - Hoạt động bình thường" if is_up_test
                          else "[TEST] Node is Down - CẢNH BÁO KIỂM TRA",
            "event_type": TYPE_UP if is_up_test else TYPE_NODE,
        }
        self.after(0, lambda: self._process_events([test_event]))
        msg = "Đã gửi tín hiệu PHỤC HỒI (UP)." if is_up_test else "Đã gửi tín hiệu MẤT KẾT NỐI TRẠM (DOWN)."
        messagebox.showinfo("Chế độ kiểm tra", f"{msg}\nKiểm tra còi hú, màu sắc và giọng nói thông báo.")

    def _trigger_test_scenario(self, scenario: str):
        """Bắn một sự kiện giả lập theo đúng kịch bản đã chọn vào luồng xử lý thật."""
        test_event = EventFilter.build_test_event(scenario)
        test_event["time"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        self.after(0, lambda: self._process_events([test_event]))
        print(f"[TEST] Đã bắn kịch bản '{scenario}': {test_event.get('message', '')}")

    # ──────────────────────── SIREN / BLINK ───────────────────
    def _show_siren_indicator(self, on):
        self.lbl_siren.configure(text="🚨 ĐANG HÚ!" if on else "")
        self.btn_stop_siren.configure(
            state="normal" if on else "disabled",
            fg_color=Style.COLOR_DANGER if on else Style.SURFACE_CONTAINER
        )

    def _start_blink(self):
        self._stop_blink()
        self._blink_state = False
        self._blink_loop()

    def _blink_loop(self):
        if not self._siren_active:
            return
        self._blink_state = not self._blink_state
        # Alternating between red and a darker shade
        self.btn_stop_siren.configure(fg_color=Style.COLOR_DANGER if self._blink_state else ("#b91c1c", "#690005"))
        self._blink_job = self.after(500, self._blink_loop)

    def _stop_blink(self):
        if self._blink_job:
            self.after_cancel(self._blink_job)
            self._blink_job = None

    def _bind_escape_key(self):
        try:
            self.winfo_toplevel().bind("<Escape>", lambda e: self._kill_all_alerts())
        except Exception:
            pass

    # ──────────────────────── STATS & UI REFRESH ──────────────
    def _refresh_stats(self):
        s = self._logger.get_stats_today()
        self.lbl_total.configure(text=str(s.get("total",     0)))
        self.lbl_node.configure( text=str(s.get("node_down", 0)))
        self.lbl_iface.configure(text=str(s.get("if_down",   0)))
        self.lbl_unack.configure(text=str(s.get("unacked",   0)))

    def _set_status(self, text, color=_COLOR_DISCONNECTED):
        try:
            self.lbl_status.configure(text=text, text_color=color)
        except Exception:
            pass
        # Trạng thái thật của phiên giám sát, hiện ngay trong tab SolarWinds.
        try:
            if hasattr(self, 'lbl_sw_state'):
                self.lbl_sw_state.configure(text=text, text_color=color)
        except Exception:
            pass

    def _start_ui_refresh(self):
        self._refresh_stats()
        self.after(60000, self._start_ui_refresh)

    # Consolidated handlers moved to top group (~line 740)

    # ──────────────────────── LOG ────────────────────
    def _open_log_folder(self):
        exe_dir = _get_runtime_base_dir()
        path = os.path.join(exe_dir, "logs")
        os.makedirs(path, exist_ok=True)
        os.startfile(path)

    def _check_mute_status(self):
        is_muted = self._audio.check_system_mute()
        if is_muted:
            self.btn_check_mute.configure(text="🔇 Đang MUTE!", fg_color="#e74c3c")
            messagebox.showwarning("⚠️ Cảnh báo âm thanh", "Hệ thống đang bị TẮT TIẾNG (Mute). Cảnh báo có thể không phát ra loa!")
        else:
            self.btn_check_mute.configure(text="🔊 Volume OK", fg_color="#27ae60")
            messagebox.showinfo("✅ Âm thanh", "Hệ thống không bị Mute. Sẵn sàng báo động.")

    # ──────────────────────── VISION OVERLAY ──────────────────
    def _start_vision_overlay(self):
        """
        Khởi tạo ROI selector trên tất cả màn hình được phát hiện.
        """
        print("[Overlay] _start_vision_overlay called (Multi-Monitor Mode)")
        root = self.winfo_toplevel()
        
        # Đóng các cửa sổ cũ nếu còn
        self._cancel_overlay()
        self.overlays = []

        try:
            import mss
            with mss.mss() as sct:
                # Loop through physical monitors (skip monitors[0] which is the virtual screen)
                for i, m in enumerate(sct.monitors[1:]):
                    print(f"[Overlay] Monitor {i+1}: {m['width']}x{m['height']} @ ({m['left']},{m['top']})")
                    ov = self._show_overlay_window(root, m)
                    self.overlays.append(ov)
            
            # Chỉ grab global một lần sau khi đã tạo xong tất cả các cửa sổ
            if self.overlays:
                def _do_grab():
                    try:
                        self.overlays[0].grab_set_global()
                        print("[Overlay] grab_set_global kích hoạt thành công.")
                    except:
                        try: self.overlays[0].grab_set()
                        except: pass
                self.overlays[0].after(500, _do_grab)
        except Exception as e:
            print(f"[Overlay] Lỗi nhận diện monitor: {e}")
            # Fallback về màn hình chính
            m = {"width": root.winfo_screenwidth(), "height": root.winfo_screenheight(), "left": 0, "top": 0}
            ov = self._show_overlay_window(root, m)
            self.overlays.append(ov)

    def _show_overlay_window(self, root, monitor_info):
        """Tạo overlay cho một màn hình cụ thể."""
        sw = monitor_info["width"]
        sh = monitor_info["height"]
        ox = monitor_info["left"]
        oy = monitor_info["top"]

        overlay = tk.Toplevel(root)
        overlay.attributes("-topmost", True)
        overlay.attributes("-alpha",   0.35)
        overlay.configure(bg="#000814")
        overlay.geometry(f"{sw}x{sh}+{ox}+{oy}")
        overlay.resizable(False, False)
        overlay.overrideredirect(True)
        
        # Lưu thông số màn hình vào object overlay
        overlay.monitor_left = ox
        overlay.monitor_top  = oy
        overlay.start_x = None
        overlay.start_y = None
        overlay.rect    = None

        # Fix cho Windows activation
        overlay.withdraw()
        overlay.update_idletasks()
        overlay.deiconify()

        canvas = tk.Canvas(overlay, bg="#000814", highlightthickness=0, cursor="crosshair")
        canvas.pack(fill="both", expand=True)
        overlay.canvas = canvas

        # Banner hướng dẫn
        canvas.create_rectangle(0, 0, sw, 60, fill="#001d3d", outline="")
        canvas.create_text(
            sw // 2, 30,
            text=f"ĐỊNH VỊ VÙNG SDH  —  Kéo chuột để khoanh  |  ESC để hủy",
            fill="#00b4d8", font=(Style.FONT_FAMILY, 13, "bold"),
        )
        canvas.create_line(0, sh//2, sw, sh//2, fill="#334466", width=1, dash=(6,6))
        canvas.create_line(sw//2, 0, sw//2, sh, fill="#334466", width=1, dash=(6,6))

        # Bind events
        for widget in (canvas, overlay):
            widget.bind("<ButtonPress-1>",   lambda e, ov=overlay: self._on_overlay_press(e, ov))
            widget.bind("<B1-Motion>",       lambda e, ov=overlay: self._on_overlay_drag(e, ov))
            widget.bind("<ButtonRelease-1>", lambda e, ov=overlay: self._on_overlay_release(e, ov))
        
        overlay.bind("<Escape>", self._cancel_overlay)
        overlay.lift()
        
        return overlay

    def _on_overlay_press(self, event, overlay):
        print(f"[Overlay] Press at ({event.x}, {event.y}) on monitor ({overlay.monitor_left}, {overlay.monitor_top})")
        abs_x = overlay.monitor_left + event.x
        abs_y = overlay.monitor_top + event.y

        # Đồng bộ điểm bắt đầu theo tọa độ tuyệt đối cho tất cả các cửa sổ.
        for ov in self.overlays:
            ov.start_abs_x = abs_x
            ov.start_abs_y = abs_y
            if ov.rect:
                ov.canvas.delete(ov.rect)
            start_x = abs_x - ov.monitor_left
            start_y = abs_y - ov.monitor_top
            ov.rect = ov.canvas.create_rectangle(
                start_x, start_y, start_x + 1, start_y + 1,
                outline="#ff4444", width=3, dash=()
            )

    def _on_overlay_drag(self, event, overlay):
        if not hasattr(overlay, "start_abs_x") or overlay.start_abs_x is None:
            return

        current_abs_x = overlay.monitor_left + event.x
        current_abs_y = overlay.monitor_top + event.y

        for ov in self.overlays:
            if not ov.rect:
                continue
            start_x = overlay.start_abs_x - ov.monitor_left
            start_y = overlay.start_abs_y - ov.monitor_top
            current_x = current_abs_x - ov.monitor_left
            current_y = current_abs_y - ov.monitor_top
            ov.canvas.coords(ov.rect, start_x, start_y, current_x, current_y)
            ov.canvas.delete("size_hint")

        w = abs(current_abs_x - overlay.start_abs_x)
        h = abs(current_abs_y - overlay.start_abs_y)
        overlay.canvas.create_text(
            event.x + 10, event.y + 10,
            text=f"{w}×{h}", fill="#ffcc00",
            font=(Style.FONT_FAMILY, 11, "bold"), anchor="nw", tags="size_hint"
        )

    def _cancel_overlay(self, event=None):
        """Hủy chọn ROI trên tất cả màn hình."""
        if hasattr(self, 'overlays') and self.overlays:
            for ov in self.overlays:
                try: ov.destroy()
                except: pass
            self.overlays = []
        # Support legacy if needed
        if hasattr(self, 'overlay') and self.overlay:
            try: self.overlay.destroy(); self.overlay = None
            except: pass

    def _on_overlay_release(self, event, overlay):
        print(f"[Overlay] Release at ({event.x}, {event.y}) on monitor ({overlay.monitor_left}, {overlay.monitor_top})")
        if not hasattr(overlay, "start_abs_x") or overlay.start_abs_x is None:
            self._cancel_overlay()
            return

        end_abs_x = overlay.monitor_left + event.x
        end_abs_y = overlay.monitor_top + event.y

        # Lưu lại thông tin ROI TRƯỚC khi đóng cửa sổ
        x1, x2 = min(overlay.start_abs_x, end_abs_x), max(overlay.start_abs_x, end_abs_x)
        y1, y2 = min(overlay.start_abs_y, end_abs_y), max(overlay.start_abs_y, end_abs_y)
        w_tk, h_tk = x2 - x1, y2 - y1

        # Đóng tất cả overlay quan trọng!
        self._cancel_overlay()

        # Tọa độ đã là tuyệt đối trên desktop ảo.
        real_x = x1
        real_y = y1
        real_w, real_h = w_tk, h_tk
        print(f"[Vision] Mapped ROI tuyệt đối: ({real_x},{real_y} {real_w}x{real_h})")


        if real_w > 10 and real_h > 10:
            # Đọc cài đặt Vision - dùng getattr để không lỗi nếu tab Settings chưa mở
            poll_slider = getattr(self, 'slider_vision_poll', None)
            mode_box    = getattr(self, 'cmb_vmode', None)
            line_slider = getattr(self, 'slider_min_line', None)

            current_poll    = int(poll_slider.get())    if poll_slider    else 5
            current_mode    = ("simple" if "Simple" in mode_box.get() else "opencv") if mode_box else "opencv"
            current_min_len = int(line_slider.get())    if line_slider    else _DEFAULT_MIN_LINE
            freeze_slider    = getattr(self, 'slider_freeze_scans', None)
            current_freeze_scans = int(freeze_slider.get()) if freeze_slider else _DEFAULT_FREEZE_SCANS
            freeze_enabled_var = getattr(self, '_freeze_detection_var', None)
            current_freeze_enabled = bool(freeze_enabled_var.get()) if freeze_enabled_var else True

            # Ap dung cho Backend truoc khi khoi dong
            self._vision.set_poll_interval(current_poll)
            self._vision.set_detection_mode(current_mode)
            self._vision.set_min_line_length(current_min_len)
            self._vision.set_freeze_scan_threshold(current_freeze_scans)
            self._vision.set_freeze_detection_enabled(current_freeze_enabled)

            if self._vision.is_running():
                self._vision.stop()
            self._vision.set_region(real_y, real_x, real_w, real_h)
            self._vision.start()
            
            # Xóa text cũ ngay lập tức để tránh UI bị đơ hiển thị "Vision đã dừng"
            self.lbl_thumbnail.configure(image=None, text="📷\nĐang tải ảnh trực tiếp...\n(Vui lòng đợi)")
            self.lbl_thumbnail.update()

            # Chụp ảnh debug ngay sau khi chọn vùng
            self.after(500, self._save_roi_debug_shot)

            self.btn_vision_stop.configure(state="normal", fg_color=("#dc2626", "#c0392b"))
            self.btn_roi.configure(state="disabled")
            self.lbl_vision_status.configure(
                text="🟢 Đang giám sát — Bình thường", text_color=_COLOR_CONNECTED
            )

        else:
            self.after(400, lambda rw=real_w, rh=real_h: messagebox.showwarning(
                "⚠️ Lỗi",
                f"Vùng khoanh quá nhỏ ({rw}×{rh}px dưới 50×50).\nVui lòng kẻ rộng hơn."
            ))

    def _save_roi_debug_shot(self):
        """Chụp ngay vùng ROI đang giám sát và lưu vào logs/ để kiểm tra."""
        try:
            import mss as _mss
            region = self._vision.monitor_region
            if not region:
                return
            with _mss.mss() as sct:
                shot = sct.grab(region)
            exe_dir = _get_runtime_base_dir()
            log_dir = os.path.join(exe_dir, "logs")
            os.makedirs(log_dir, exist_ok=True)
            path = os.path.join(log_dir, "roi_debug_shot.png")
            try:
                from PIL import Image as _PILImg
                img = _PILImg.frombytes("RGB", (shot.width, shot.height), shot.rgb)
                img.save(path)
                print(f"[Vision] Debug screenshot lưu tại: {path}")
            except ImportError:
                import mss.tools
                mss.tools.to_png(shot.rgb, shot.size, output=path)
                print(f"[Vision] Debug screenshot lưu tại: {path}")
        except Exception as e:
            print(f"[Vision] Không thể lưu debug shot: {e}")

    # Consolidated Vision Callbacks moved to line ~740
    def _on_change_master_pass(self):
        """Mở cửa sổ đổi mật khẩu chủ."""
        dialog = MasterPasswordDialog(self, title="Đổi Mật khẩu chủ", is_change=True)
        results = dialog.get_input()
        if not results: return
        
        old_p, new_p = results
        if crypto.change_master_password(old_p, new_p):
            messagebox.showinfo("Thành công", "Đã đổi Master Password thành công.")
        else:
            messagebox.showerror("Lỗi", "Không thể đổi mật khẩu. Vui lòng kiểm tra mật khẩu cũ.")

# ──────────────────────────────────────────────────────────────────────────────
#   MASTER PASSWORD DIALOG
# ──────────────────────────────────────────────────────────────────────────────

