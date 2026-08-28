"""
ui_dashboard.py
=============================
Dashboard SCADA Local Monitor — Hybrid v2.0.
Split-View: SolarWinds Event Log (trái) + Vision SDH Live Thumbnail (phải).
"""

import customtkinter as ctk
import os
import sys
import tkinter as tk
import queue
import threading
from tkinter import messagebox
from datetime import datetime, timedelta

# SCADA Dashboard

from ui_style import Style

# Imports local SCADA modules
from scraper.solarwinds_scraper import SolarWindsScraper
from filters.event_filter import EventFilter, TYPE_NODE, TYPE_INTERFACE, TYPE_UP
from alerts.audio_alert import AudioAlert
from storage.incident_logger import IncidentLogger
from scraper.vision_monitor import VisionMonitor
from ui_dialogs import MasterPasswordDialog
import security.config_crypto as crypto

# PIL cho Live Thumbnail
_PIL_AVAILABLE = False
try:
    from PIL import Image
    _PIL_AVAILABLE = True
except ImportError:
    pass

TYPE_SDH_DOWN = "SDH_DOWN"
TYPE_SDH_STUCK = "SDH_STUCK"

_ALERT_AUDIO_TYPES = (
    (TYPE_NODE, "MẤT KẾT NỐI TRẠM / NODE DOWN"),
    (TYPE_INTERFACE, "INTERFACE DOWN"),
    (TYPE_SDH_DOWN, "SDH ĐỨT TUYẾN"),
    (TYPE_SDH_STUCK, "SDH TREO ROI"),
    (TYPE_UP, "PHỤC HỒI / NODE UP"),
)

_SETTINGS_TAB_TITLES = {
    "filter": "Bộ lọc",
    "solarwinds": "SolarWinds",
    "audio": "Âm thanh",
    "vision": "Vision",
    "test": "Kiểm tra",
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

# Filter modes
_FILTER_ALL  = "all"
_FILTER_DOWN = "down"
_FILTER_UP   = "up"

# Right pane fixed width
_RIGHT_PANE_W = 400


def _get_runtime_base_dir() -> str:
    """Return the writable runtime directory beside the source or bundled EXE."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


class UIScadaMonitor(ctk.CTkFrame):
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
            "url":           os.environ.get("SOLARWINDS_URL", ""),
            "user":          os.environ.get("SOLARWINDS_USER", ""),
            "password":      os.environ.get("SOLARWINDS_PASS", ""),
            "poll_interval": int(os.environ.get("POLL_INTERVAL_SECONDS", "30")),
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
            recheck_interval_min=180,
        )

        self._siren_active   = False
        self._active_critical_alerts = set()
        self._incidents      = []         # tất cả incidents (không filter)
        self._display_rows   = []         # list widget tương ứng hiển thị
        self._pinned_incidents = {}
        self._pinned_remove_jobs = {}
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
        # Nhật ký chỉ chiếm khoảng 85% bề ngang cũ để Vision SDH có thêm không gian.
        self.work_split.grid_columnconfigure(0, weight=55) # Vision SDH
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
        # Giữ drawer cố định khi đổi tab: nội dung dài tự cuộn bên trong,
        # không làm khung nhảy chiều ngang hoặc chiều cao.
        drawer_geometry = {
            "relx": 0.02,
            "y": 34,
            "relwidth": 0.50,
            "relheight": 0.88,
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
        tab_name = _SETTINGS_TAB_TITLES.get(tab_key)
        if tab_name and hasattr(self, "settings_tabs"):
            try:
                self.settings_tabs.set(tab_name)
            except Exception:
                pass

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

        # ── Header ──
        header = ctk.CTkFrame(main_card, fg_color="transparent")
        header.pack(fill="x", padx=24, pady=(15, 10))
        ctk.CTkLabel(header, text="GIÁM SÁT SDH", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(side="left")
        
        # Indicator Dot
        self.lbl_v_live = ctk.CTkLabel(header, text="⚫ TRỰC TIẾP", font=Style.FONT_BOLD_11, text_color=Style.COLOR_SUCCESS)
        self.lbl_v_live.pack(side="right")

        # Live Preview Viewport
        self.preview_container = ctk.CTkFrame(main_card, fg_color=Style.BG_MAIN, corner_radius=12, height=320)
        self.preview_container.pack(fill="x", padx=20, pady=5)
        self.preview_container.pack_propagate(False)
        
        self.lbl_thumbnail = ctk.CTkLabel(self.preview_container, text="📷 CHƯA CÓ TÍN HIỆU", font=Style.FONT_BOLD_13, text_color=Style.THUMBNAIL_TEXT)
        self.lbl_thumbnail.pack(expand=True, fill="both")

        # Control Instrument Panel
        ctrl_shell = ctk.CTkFrame(main_card, fg_color="transparent")
        ctrl_shell.pack(fill="x", padx=20, pady=(8, 10))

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
        self.lbl_min_line = ctk.CTkLabel(head_min, text="70 px", font=Style.FONT_BOLD_11, text_color=Style.COLOR_PRIMARY)
        self.lbl_min_line.pack(side="right")

        self.slider_min_line = ctk.CTkSlider(self.vision_controls_body, from_=10, to=200, number_of_steps=19,
                                             height=16, progress_color=Style.COLOR_PRIMARY,
                                             command=self._on_min_line_change)
        self.slider_min_line.set(70)
        self.slider_min_line.pack(fill="x", pady=(8, 20))

        self._set_vision_controls_collapsed(True)

        # Status Footer
        self.lbl_vision_status = ctk.CTkLabel(main_card, text="Trạng thái: Đang chờ...", font=Style.FONT_MAIN_11, text_color=Style.TEXT_SUB)
        self.lbl_vision_status.pack(pady=(0, 10))

        # Khung pin sự kiện - đặt dưới cùng khung Vision
        pinned_head = ctk.CTkFrame(main_card, fg_color="transparent")
        pinned_head.pack(fill="x", padx=20, pady=(0, 6))
        ctk.CTkLabel(pinned_head, text="SỰ CỐ ĐANG DIỄN RA", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(side="left")
        self.lbl_pinned_hint = ctk.CTkLabel(pinned_head, text="", font=Style.FONT_MAIN_11, text_color=Style.COLOR_SUCCESS)
        self.lbl_pinned_hint.pack(side="right")

        self.pinned_panel = ctk.CTkFrame(main_card, fg_color=Style.SURFACE_CONTAINER_LOW, corner_radius=12)
        self.pinned_panel.pack(fill="x", padx=20, pady=(0, 15))
        self.pinned_panel.columnconfigure(0, weight=1)
        self._pinned_empty = ctk.CTkLabel(self.pinned_panel, text="Chưa có sự kiện pin", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB)
        self._pinned_empty.pack(fill="x", padx=14, pady=12)
        self._pinned_items_frame = ctk.CTkScrollableFrame(
            self.pinned_panel,
            fg_color="transparent",
            height=170,
            scrollbar_button_color=Style.SURFACE_CONTAINER_HIGH,
            scrollbar_button_hover_color=Style.COLOR_PRIMARY,
        )
        self._pinned_items_frame.pack(fill="x", padx=8, pady=8)
        self._pinned_items_frame.pack_forget()

    def _toggle_vision_controls(self):
        self._set_vision_controls_collapsed(not self._vision_controls_collapsed)

    def _set_vision_controls_collapsed(self, collapsed: bool):
        self._vision_controls_collapsed = collapsed
        if collapsed:
            self.vision_controls_body.pack_forget()
            self.btn_vision_controls.configure(text="▶ CÀI ĐẶT")
        else:
            self.vision_controls_body.pack(fill="x", pady=(10, 0))
            self.btn_vision_controls.configure(text="▼ CÀI ĐẶT")

    def _build_settings_tab(self, parent):
        """Khung cài đặt hệ thống (hoán đổi với Vision) - Giao diện tiếng Việt."""
        card = ctk.CTkFrame(parent, fg_color=Style.SURFACE_CONTAINER, corner_radius=14)
        card.pack(fill="both", expand=True, padx=4, pady=4)

        header = ctk.CTkFrame(card, fg_color=Style.SURFACE_CONTAINER, corner_radius=10, height=38)
        header.pack(fill="x", padx=14, pady=(14, 8))
        header.pack_propagate(False)
        ctk.CTkLabel(header, text="⚙  CẤU HÌNH THÔNG SỐ HỆ THỐNG", font=Style.FONT_BOLD_11,
                     text_color=Style.TEXT_MAIN).pack(side="left", padx=12, pady=8)

        self.settings_tabs = ctk.CTkTabview(
            card,
            fg_color="transparent",
            segmented_button_fg_color=Style.SURFACE_CONTAINER,
            segmented_button_selected_color=Style.COLOR_PRIMARY,
            segmented_button_selected_hover_color=Style.COLOR_PRIMARY,
            segmented_button_unselected_color=Style.SURFACE_CONTAINER_HIGH,
            segmented_button_unselected_hover_color=Style.SURFACE_CONTAINER_HIGHEST,
            text_color=Style.TEXT_MAIN,
        )
        self.settings_tabs.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        tab_filter = self._make_settings_scroll_tab(self.settings_tabs.add("Bộ lọc"))
        tab_sw     = self._make_settings_scroll_tab(self.settings_tabs.add("SolarWinds"))
        tab_audio  = self._make_settings_scroll_tab(self.settings_tabs.add("Âm thanh"))
        tab_vision = self._make_settings_scroll_tab(self.settings_tabs.add("Vision"))
        tab_test   = self._make_settings_scroll_tab(self.settings_tabs.add("Kiểm tra"))

        self._build_filter_settings(tab_filter)
        self._build_solarwinds_settings(tab_sw)
        self._build_audio_settings(tab_audio)
        self._build_vision_algo_settings(tab_vision)
        self._build_test_settings(tab_test)
        try:
            # Các tab được điều khiển bằng menu ngoài, ẩn cụm nút tab bên trong để tránh trùng lặp.
            self.settings_tabs._segmented_button.grid_forget()
        except Exception:
            pass

    def _make_settings_scroll_tab(self, tab):
        """Tạo vùng nội dung cuộn đồng nhất cho mọi tab cài đặt."""
        content = ctk.CTkScrollableFrame(tab, fg_color="transparent", corner_radius=0)
        content.pack(fill="both", expand=True)
        return content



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

    def _make_filter_btn(self, parent, text, mode, active_color):
        btn = ctk.CTkButton(parent, text=text, width=95, height=30,
                             font=Style.FONT_BOLD_12, corner_radius=8,
                             command=lambda m=mode: self._set_filter(m))
        btn.pack(side="left", padx=4, pady=4)
        return btn

    # ──────────────────────── SETTINGS PANEL ──────────────────

    def _build_settings_panel(self, parent):
        """Bảng điều khiển các thông số chi tiết."""
        self._build_filter_settings(parent)
        self._build_solarwinds_settings(parent)
        self._build_audio_settings(parent)
        self._build_test_settings(parent)

    def _build_solarwinds_settings(self, parent):
        """Cấu hình kết nối SolarWinds."""
        self._neon_section(parent, "KẾT NỐI SOLARWINDS", icon="📡")

        ctk.CTkLabel(parent, text="ĐỊA CHỈ API", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        self.ent_url_link = ctk.CTkEntry(parent, font=Style.FONT_BOLD_11, fg_color=Style.SURFACE_CONTAINER,
                                         border_color=Style.GLASS_BORDER, text_color=Style.COLOR_PRIMARY, height=34)
        self.ent_url_link.pack(fill="x", padx=16, pady=5)
        self.ent_url_link.insert(0, "https://sw-core.local/api/v3")

        # SolarWinds Poll Interval
        ctk.CTkLabel(parent, text="TẦN SUẤT QUÉT SOLARWINDS (GIÂY)", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        poll_sw_f = ctk.CTkFrame(parent, fg_color="transparent")
        poll_sw_f.pack(fill="x", padx=16, pady=5)
        self.slider_poll = ctk.CTkSlider(poll_sw_f, from_=10, to=300, number_of_steps=29,
                                         fg_color=Style.SURFACE_CONTAINER, progress_color=Style.COLOR_PRIMARY,
                                         button_color=Style.COLOR_PRIMARY,
                                         command=lambda v: self.lbl_poll_val.configure(text=f"{int(float(v))}s"))
        self.slider_poll.set(30)
        self.slider_poll.pack(side="left", fill="x", expand=True)
        self.lbl_poll_val = ctk.CTkLabel(poll_sw_f, text="30s", font=Style.FONT_BOLD_11, text_color=Style.COLOR_PRIMARY)
        self.lbl_poll_val.pack(side="left", padx=10)

        status_f = ctk.CTkFrame(parent, fg_color="transparent")
        status_f.pack(fill="x", padx=16, pady=(10, 5))
        ctk.CTkLabel(status_f, text="● ĐÃ KẾT NỐI", font=Style.FONT_BOLD_11, text_color=Style.COLOR_SUCCESS).pack(side="left")
        ctk.CTkButton(status_f, text="ĐỔI MẬT KHẨU CHỦ", font=Style.FONT_BOLD_11, fg_color="transparent",
                      text_color=Style.COLOR_PRIMARY, hover_color=Style.SURFACE_CONTAINER, width=120, height=20,
                      command=self._on_change_master_pass).pack(side="right")
        # Final Save Button
        ctk.CTkButton(parent, text="💾 LƯU & ĐỒNG BỘ HỆ THỐNG", font=Style.FONT_BOLD_12, height=44,
                      fg_color=Style.SURFACE_CONTAINER_HIGH, border_color=Style.COLOR_PRIMARY, border_width=1,
                      hover_color=Style.SURFACE_CONTAINER_HIGHEST, command=self._save_settings
                      ).pack(fill="x", padx=16, pady=(20, 20))

    def _build_audio_settings(self, parent):
        """Cấu hình âm lượng, mute và TTS."""
        self._neon_section(parent, "ÂM THANH CẢNH BÁO", icon="🔊")

        ctk.CTkLabel(parent, text="ÂM LƯỢNG TỔNG", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        vol_f = ctk.CTkFrame(parent, fg_color="transparent")
        vol_f.pack(fill="x", padx=16, pady=5)
        self.slider_vol = ctk.CTkSlider(vol_f, from_=0, to=1,
                                        fg_color=Style.SURFACE_CONTAINER, progress_color=Style.COLOR_PRIMARY,
                                        button_color=Style.COLOR_PRIMARY, command=self._on_volume_change)
        self.slider_vol.set(1.0)
        self.slider_vol.pack(side="left", fill="x", expand=True)
        self.lbl_vol_pct = ctk.CTkLabel(vol_f, text="100%", font=Style.FONT_BOLD_11, text_color=Style.COLOR_PRIMARY)
        self.lbl_vol_pct.pack(side="left", padx=10)

        ctk.CTkLabel(parent, text="ÂM LƯỢNG & MUTE THEO LOẠI CẢNH BÁO", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        self._alert_volume_labels = {}
        self._alert_mute_vars = {}
        for event_type, label in _ALERT_AUDIO_TYPES:
            self._make_alert_audio_row(parent, label, event_type)

        tts_f = ctk.CTkFrame(parent, fg_color="transparent")
        tts_f.pack(fill="x", padx=16, pady=5)
        ctk.CTkLabel(tts_f, text="ĐỌC GIỌNG NÓI (TTS)", font=Style.FONT_BOLD_11, text_color=Style.TEXT_MAIN).pack(side="left")
        self.sw_voice = ctk.CTkSwitch(tts_f, text="", progress_color=Style.COLOR_PRIMARY, fg_color=Style.SURFACE_CONTAINER,
                                       variable=self._voice_var, command=self._on_voice_toggle)
        self.sw_voice.pack(side="right")

        ctk.CTkLabel(parent, text="TỐC ĐỘ ĐỌC", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16)
        self._voice_rate_var = ctk.StringVar(value="Bình thường (1.0x)")
        self.cmb_rate = ctk.CTkComboBox(parent, values=["Bình thường (1.0x)", "Nhanh (1.5x)", "Chậm (0.7x)"],
                                             variable=self._voice_rate_var, height=32,
                                             fg_color=Style.SURFACE_CONTAINER, border_color=Style.GLASS_BORDER,
                                             button_color=Style.SURFACE_CONTAINER_HIGH, text_color=Style.TEXT_MAIN,
                                             font=Style.FONT_BOLD_11, dropdown_font=Style.FONT_MAIN_11,
                                             command=self._on_rate_change)
        self.cmb_rate.pack(fill="x", padx=16, pady=5)

    def _build_test_settings(self, parent):
        """Các nút kiểm tra nhanh âm thanh/cảnh báo."""
        self._neon_section(parent, "KIỂM TRA CHỨC NĂNG", icon="🛠️")
        test_grid = ctk.CTkFrame(parent, fg_color="transparent")
        test_grid.pack(fill="x", padx=16, pady=10)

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
        self._neon_section(parent, "GIẢ LẬP SỰ CỐ THEO TÌNH HUỐNG", icon="🧪")
        scen_grid = ctk.CTkFrame(parent, fg_color="transparent")
        scen_grid.pack(fill="x", padx=16, pady=10)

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

        ctk.CTkButton(parent, text="🐞 GIẢ LẬP SỰ CỐ NGẪU NHIÊN (DOWN/UP)", font=Style.FONT_BOLD_11, height=40,
                      fg_color=Style.EMERGENCY_BG, border_color=Style.EMERGENCY_BORDER, border_width=1,
                      text_color=Style.COLOR_DANGER, hover_color=Style.EMERGENCY_HOVER,
                      command=self._trigger_test_incident).pack(fill="x", padx=16, pady=(10, 20))

    def _neon_section(self, parent, title, icon=None):
        f = ctk.CTkFrame(parent, fg_color="transparent")
        f.pack(fill="x", padx=16, pady=(20, 10))
        
        # Bottom border for title section
        ctk.CTkFrame(f, fg_color=Style.GLASS_BORDER, height=1).place(relx=0, rely=1.0, relwidth=1.0)
        
        pref = f"{icon} " if icon else ""
        ctk.CTkLabel(f, text=pref + title, font=Style.FONT_BOLD_13, text_color=Style.TEXT_MAIN).pack(side="left", pady=(0, 6))

    def _make_alert_audio_row(self, parent, label: str, event_type: str):
        """Tạo một dòng chỉnh âm lượng/mute cho từng loại cảnh báo."""
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=5)

        head = ctk.CTkFrame(row, fg_color="transparent")
        head.pack(fill="x")
        ctk.CTkLabel(head, text=label, font=Style.FONT_BOLD_11, text_color=Style.TEXT_MAIN, anchor="w").pack(side="left")

        mute_var = ctk.BooleanVar(value=False)
        self._alert_mute_vars[event_type] = mute_var
        ctk.CTkSwitch(
            head, text="Mute", variable=mute_var,
            progress_color=Style.COLOR_DANGER, fg_color=Style.SURFACE_CONTAINER,
            font=Style.FONT_BOLD_11, width=70,
            command=lambda et=event_type: self._on_alert_mute_toggle(et)
        ).pack(side="right")

        body = ctk.CTkFrame(row, fg_color="transparent")
        body.pack(fill="x", pady=(3, 0))
        slider = ctk.CTkSlider(
            body, from_=0, to=1,
            fg_color=Style.SURFACE_CONTAINER, progress_color=Style.COLOR_PRIMARY,
            button_color=Style.COLOR_PRIMARY,
            command=lambda v, et=event_type: self._on_alert_volume_change(et, v)
        )
        slider.set(1.0)
        slider.pack(side="left", fill="x", expand=True, padx=(0, 8))

        pct = ctk.CTkLabel(body, text="100%", font=Style.FONT_BOLD_11, text_color=Style.COLOR_PRIMARY, width=42)
        pct.pack(side="left")
        self._alert_volume_labels[event_type] = pct

    def _build_vision_algo_settings(self, panel):
        """Cấu hình chi tiết thuật toán Vision (Lấy mẫu, Mode)."""
        self._neon_section(panel, "THUẬT TOÁN VISION SDH", icon="👁️")

        # Poll Interval (Vision Sampling)
        ctk.CTkLabel(panel, text="TẦN SUẤT QUÉT (GIÂY)", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        poll_f = ctk.CTkFrame(panel, fg_color="transparent")
        poll_f.pack(fill="x", padx=16, pady=5)
        
        self.slider_vision_poll = ctk.CTkSlider(poll_f, from_=1, to=30, number_of_steps=29,
                                               fg_color=Style.SURFACE_CONTAINER, progress_color=Style.COLOR_PRIMARY,
                                               button_color=Style.COLOR_PRIMARY, 
                                               command=self._on_vision_poll_change)
        self.slider_vision_poll.set(5)
        self.slider_vision_poll.pack(side="left", fill="x", expand=True)
        self.lbl_vision_poll = ctk.CTkLabel(poll_f, text="5s", font=Style.FONT_BOLD_11, text_color=Style.COLOR_PRIMARY)
        self.lbl_vision_poll.pack(side="left", padx=10)

        # Detection Mode
        ctk.CTkLabel(panel, text="CHẾ ĐỘ XỬ LÝ ẢNH", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16)
        self._detection_mode_var = ctk.StringVar(value="OpenCV (Edge)")
        self.cmb_vmode = ctk.CTkComboBox(panel, values=["OpenCV (Edge)", "Simple (Fast)"],
                                         variable=self._detection_mode_var, height=32,
                                         fg_color=Style.SURFACE_CONTAINER, border_color=Style.GLASS_BORDER,
                                         button_color=Style.SURFACE_CONTAINER_HIGH, text_color=Style.TEXT_MAIN,
                                         font=Style.FONT_BOLD_11, dropdown_font=Style.FONT_MAIN_11,
                                         command=self._on_vision_mode_change)
        self.cmb_vmode.pack(fill="x", padx=16, pady=5)

        # Red Threshold (Simple Mode Only)
        ctk.CTkLabel(panel, text="NGƯỠNG MÀU ĐỎ (SIMPLE MODE)", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        red_f = ctk.CTkFrame(panel, fg_color="transparent")
        red_f.pack(fill="x", padx=16, pady=(5, 10))
        self.slider_red = ctk.CTkSlider(red_f, from_=50, to=255, number_of_steps=20,
                                        fg_color=Style.SURFACE_CONTAINER, progress_color=Style.COLOR_PRIMARY,
                                        command=self._on_red_threshold_change)
        self.slider_red.set(140)
        self.slider_red.pack(side="left", fill="x", expand=True)
        self.lbl_red = ctk.CTkLabel(red_f, text="140", font=Style.FONT_BOLD_11, text_color=Style.COLOR_PRIMARY)
        self.lbl_red.pack(side="left", padx=10)

        # Min Line Length (OpenCV Mode Only)
        ctk.CTkLabel(panel, text="ĐỘ NHẠY PHÁT HIỆN (OPENCV - PX)", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        minline_f = ctk.CTkFrame(panel, fg_color="transparent")
        minline_f.pack(fill="x", padx=16, pady=5)
        self.slider_min_line_settings = ctk.CTkSlider(minline_f, from_=10, to=200, number_of_steps=19,
                                                      fg_color=Style.SURFACE_CONTAINER, progress_color=Style.COLOR_PRIMARY,
                                                      command=self._on_min_line_change)
        self.slider_min_line_settings.set(70)
        self.slider_min_line_settings.pack(side="left", fill="x", expand=True)
        self.lbl_min_line_settings = ctk.CTkLabel(minline_f, text="70 px", font=Style.FONT_BOLD_11, text_color=Style.COLOR_PRIMARY)
        self.lbl_min_line_settings.pack(side="left", padx=10)

        ctk.CTkLabel(panel, text="THỜI GIAN CÔ LẬP MỖI TUYẾN ĐỨT (PHÚT)", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        cooldown_f = ctk.CTkFrame(panel, fg_color="transparent")
        cooldown_f.pack(fill="x", padx=16, pady=(5, 10))
        self.slider_cluster_cooldown = ctk.CTkSlider(
            cooldown_f, from_=0, to=240, number_of_steps=48,
            fg_color=Style.SURFACE_CONTAINER, progress_color=Style.COLOR_PRIMARY,
            button_color=Style.COLOR_PRIMARY, command=self._on_cluster_cooldown_change
        )
        self.slider_cluster_cooldown.set(180)
        self.slider_cluster_cooldown.pack(side="left", fill="x", expand=True)
        self.lbl_cluster_cooldown = ctk.CTkLabel(cooldown_f, text="180 phút", font=Style.FONT_BOLD_11, text_color=Style.COLOR_PRIMARY)
        self.lbl_cluster_cooldown.pack(side="left", padx=10)

        ctk.CTkLabel(panel, text="SỐ LƯỢT QUÉT ĐỨNG HÌNH ĐỂ CẢNH BÁO TREO", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        freeze_f = ctk.CTkFrame(panel, fg_color="transparent")
        freeze_f.pack(fill="x", padx=16, pady=(5, 10))
        self.slider_freeze_scans = ctk.CTkSlider(
            freeze_f, from_=2, to=100, number_of_steps=98,
            fg_color=Style.SURFACE_CONTAINER, progress_color=Style.COLOR_PRIMARY,
            button_color=Style.COLOR_PRIMARY, command=self._on_freeze_scan_change
        )
        self.slider_freeze_scans.set(6)
        self.slider_freeze_scans.pack(side="left", fill="x", expand=True)
        self.lbl_freeze_scans = ctk.CTkLabel(freeze_f, text="6 lượt", font=Style.FONT_BOLD_11, text_color=Style.COLOR_PRIMARY)
        self.lbl_freeze_scans.pack(side="left", padx=10)

        self._freeze_detection_var = ctk.BooleanVar(value=True)
        self.sw_freeze_detection = ctk.CTkSwitch(
            panel,
            text="BẬT CẢNH BÁO ĐỨNG HÌNH ROI",
            variable=self._freeze_detection_var,
            progress_color=Style.COLOR_PRIMARY,
            fg_color=Style.SURFACE_CONTAINER,
            button_color=Style.COLOR_PRIMARY,
            font=Style.FONT_BOLD_11,
            command=self._on_freeze_detection_toggle,
        )
        self.sw_freeze_detection.pack(anchor="w", padx=16, pady=(0, 10))

        # ── Thời gian báo lại cùng 1 tuyến đứt (phút) ──
        ctk.CTkLabel(panel, text="THỜI GIAN BÁO LẠI SỰ CỐ (PHÚT)", font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        ctk.CTkLabel(
            panel,
            text="Sau khi báo 1 tuyến đứt, hệ thống im lặng trong khoảng này rồi mới báo lại nếu tuyến vẫn còn sự cố. Cụm đã ACK sẽ im hẳn tới khi phục hồi/tái phát.",
            font=(Style.FONT_FAMILY, 10), text_color=Style.TEXT_SUB,
            wraplength=920, justify="left"
        ).pack(anchor="w", padx=16, pady=(0, 4))
        recheck_f = ctk.CTkFrame(panel, fg_color="transparent")
        recheck_f.pack(fill="x", padx=16, pady=(0, 12))
        self.ent_recheck_min = ctk.CTkEntry(
            recheck_f, width=100, height=34, justify="center",
            font=Style.FONT_BOLD_13, fg_color=Style.SURFACE_CONTAINER,
            border_color=Style.GLASS_BORDER, text_color=Style.COLOR_PRIMARY,
        )
        self.ent_recheck_min.insert(0, "180")
        self.ent_recheck_min.pack(side="left")
        self.ent_recheck_min.bind("<Return>", lambda e: self._on_recheck_interval_change())
        self.ent_recheck_min.bind("<FocusOut>", lambda e: self._on_recheck_interval_change())
        ctk.CTkLabel(recheck_f, text="phút", font=Style.FONT_BOLD_11, text_color=Style.TEXT_MAIN).pack(side="left", padx=8)
        ctk.CTkButton(
            recheck_f, text="ÁP DỤNG", width=90, height=34, corner_radius=8,
            fg_color=Style.COLOR_PRIMARY, font=Style.FONT_BOLD_11,
            command=self._on_recheck_interval_change,
        ).pack(side="left", padx=8)

    def _build_filter_settings(self, panel):
        """Inline whitelist / blacklist / keyword filter management."""
        self._neon_section(panel, "BỘ LỌC TRẠM", icon="🎯")
        ctk.CTkLabel(
            panel,
            text="Quản lý whitelist, blacklist và từ khóa chặn trực tiếp trong khung cài đặt này.",
            font=(Style.FONT_FAMILY, 10), text_color=Style.TEXT_SUB,
            wraplength=920, justify="left"
        ).pack(anchor="w", padx=16, pady=(0, 10))

        filter_grid = ctk.CTkFrame(panel, fg_color="transparent")
        filter_grid.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        filter_grid.grid_columnconfigure((0, 1, 2), weight=1, uniform="filter_columns")
        filter_grid.grid_rowconfigure(0, weight=1)

        self._make_filter_editor_column(
            filter_grid, 0, "WHITELIST TRẠM", "Trạm luôn được giữ lại",
            "ent_whitelist", "whitelist_scroll", self._add_to_whitelist
        )
        self._make_filter_editor_column(
            filter_grid, 1, "BLACKLIST TRẠM", "Trạm luôn bị chặn",
            "ent_blacklist", "blacklist_scroll", self._add_to_blacklist
        )
        self._make_filter_editor_column(
            filter_grid, 2, "TỪ KHÓA CHẶN", "Chặn sự kiện có nội dung chứa từ khóa",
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
            col, height=420, fg_color=Style.SURFACE_CONTAINER_LOW, corner_radius=10
        )
        scroll.grid(row=2, column=0, sticky="nsew")
        scroll.grid_columnconfigure(0, weight=1)
        setattr(self, scroll_attr, scroll)

    def _make_filter_editor(self, parent, title, hint, entry_attr, scroll_attr, add_command):
        ctk.CTkLabel(parent, text=title, font=Style.FONT_BOLD_11, text_color=Style.TEXT_SUB).pack(anchor="w", padx=16, pady=(10, 0))
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=5)

        entry = ctk.CTkEntry(
            row, height=34, placeholder_text=hint,
            fg_color=Style.SURFACE_CONTAINER, border_color=Style.GLASS_BORDER,
            text_color=Style.TEXT_MAIN, font=Style.FONT_MAIN_11,
        )
        entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        entry.bind("<Return>", lambda _event: add_command())
        setattr(self, entry_attr, entry)

        ctk.CTkButton(
            row, text="THÊM", width=70, height=34,
            font=Style.FONT_BOLD_11, fg_color=Style.SURFACE_CONTAINER_HIGH,
            hover_color=Style.SURFACE_CONTAINER_HIGHEST, command=add_command,
        ).pack(side="right")

        scroll = ctk.CTkScrollableFrame(
            parent, height=74, fg_color=Style.SURFACE_CONTAINER_LOW, corner_radius=10
        )
        scroll.pack(fill="x", padx=16, pady=(0, 8))
        scroll.grid_columnconfigure(0, weight=1)
        setattr(self, scroll_attr, scroll)

    def _section(self, parent, title):
        ctk.CTkLabel(parent, text=title, font=Style.FONT_BOLD_13,
                      text_color=Style.COLOR_PRIMARY).pack(anchor="w", padx=16, pady=(12, 4))

    # ──────────────────────── THUMBNAIL LOOP ──────────────────
    def _refresh_thumbnail_loop(self):
        """Cập nhật Live Thumbnail từ Vision thread mỗi giây."""
        try:
            if self._vision.is_running() and _PIL_AVAILABLE:
                pil_img = self._vision.get_latest_thumbnail()
                if pil_img is not None:
                    # Convert PIL Image sang CTkImage (Enlarged width)
                    ctk_img = ctk.CTkImage(
                        light_image=pil_img, dark_image=pil_img,
                        size=(480, 280)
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
        print(f"[UI] Đã cập nhật Tần suất quét Vision: {secs} giây.")

    def _on_vision_mode_change(self, val):
        mode = "simple" if "Simple" in str(val) else "opencv"
        self._vision.set_detection_mode(mode)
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
            self.lbl_freeze_scans.configure(text=f"{scans} lượt")
        self._vision.set_freeze_scan_threshold(scans)
        print(f"[UI] Cảnh báo treo ROI sau {scans} lượt quét không đổi.")

    def _on_cluster_cooldown_change(self, val):
        minutes = int(float(val))
        if hasattr(self, 'lbl_cluster_cooldown'):
            self.lbl_cluster_cooldown.configure(text=f"{minutes} phút")
        self._vision.set_cluster_cooldown_seconds(minutes * 60)
        print(f"[UI] Cooldown cô lập mỗi tuyến đứt: {minutes} phút.")

    def _on_freeze_detection_toggle(self):
        enabled = bool(self._freeze_detection_var.get()) if hasattr(self, '_freeze_detection_var') else True
        self._vision.set_freeze_detection_enabled(enabled)
        state_text = "BẬT" if enabled else "TẮT"
        print(f"[UI] Phát hiện ROI đứng hình: {state_text}")

    def _on_recheck_interval_change(self):
        """Áp dụng thời gian báo lại (phút) từ ô nhập vào Vision monitor."""
        if not hasattr(self, 'ent_recheck_min'):
            return
        raw = self.ent_recheck_min.get().strip()
        try:
            minutes = max(1, int(float(raw)))
        except (ValueError, TypeError):
            minutes = self._vision.recheck_interval_min
            messagebox.showwarning("Giá trị không hợp lệ", "Vui lòng nhập số phút hợp lệ (số nguyên ≥ 1).")
        # Đồng bộ lại ô nhập về giá trị đã chuẩn hóa
        self.ent_recheck_min.delete(0, "end")
        self.ent_recheck_min.insert(0, str(minutes))
        self._vision.set_recheck_interval_min(minutes)
        print(f"[UI] Thời gian báo lại sự cố Vision: {minutes} phút.")

    def _on_poll_change(self, val):
        secs = int(float(val))
        for attr in ['lbl_poll_val', 'lbl_poll_val_settings']:
            if hasattr(self, attr): getattr(self, attr).configure(text=f"{secs}s")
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
            self.btn_toggle.configure(text="▶  Bắt đầu Giám sát", fg_color=Style.COLOR_SUCCESS)
            self._set_status("⚫ Đã dừng", _COLOR_DISCONNECTED)
        else:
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
                    "poll_interval": int(poll_slider.get()) if poll_slider else self._scraper.config.get("poll_interval", 30),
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
            "poll_interval": int(poll_slider.get()) if poll_slider else self._scraper.config.get("poll_interval", 30),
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
        combined_events = []
        try:
            while True:
                combined_events.extend(self._event_queue.get_nowait())
        except queue.Empty:
            pass

        if combined_events:
            filtered = EventFilter.filter_events(combined_events)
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

        self.after(100, self._drain_external_callbacks)

    def _alarm_key(self, event_type: str, node: str) -> tuple[str, str]:
        normalized_node = IncidentLogger._sanitize_node(node or "").casefold()
        return event_type, normalized_node

    def _resolve_alarm_node(self, node: str):
        """Đóng các cảnh báo nghiêm trọng thuộc đúng node vừa phục hồi."""
        normalized_node = IncidentLogger._sanitize_node(node or "").casefold()
        self._active_critical_alerts = {
            key for key in self._active_critical_alerts if key[1] != normalized_node
        }

    # ──────────────────────── PINNED INCIDENTS (VISION PANE) ───
    def _pin_node_key(self, node: str) -> str:
        return IncidentLogger._sanitize_node(node or "").casefold()

    def _pin_event_key(self, event_meta: dict) -> str:
        """Tạo khóa pin riêng cho từng interface trên cùng một node."""
        node_key = self._pin_node_key(event_meta.get("node", ""))
        interface = (event_meta.get("interface") or "").casefold()
        if event_meta.get("target_type") == "interface" and interface:
            return f"{node_key}|interface|{interface}"
        return node_key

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
        if isinstance(event, dict):
            key = self._pin_event_key(EventFilter.describe_target(event))
        else:
            key = self._pin_node_key(event)
        entry = self._pinned_incidents.get(key)
        if entry is None:
            return
        entry["status"] = "recovered"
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
        if not hasattr(self, "_pinned_items_frame"):
            return
        for widget in self._pinned_items_frame.winfo_children():
            widget.destroy()

        if not self._pin_active_var.get() or not self._pinned_incidents:
            self._pinned_items_frame.pack_forget()
            self._pinned_empty.configure(
                text="Đã tắt khung pin" if not self._pin_active_var.get() else "Chưa có sự kiện pin"
            )
            self._pinned_empty.pack(fill="x", padx=14, pady=12)
            self.lbl_pinned_hint.configure(text="")
            return

        self._pinned_empty.pack_forget()
        self._pinned_items_frame.pack(fill="x", padx=8, pady=8)

        down_count = sum(1 for e in self._pinned_incidents.values() if e["status"] == "down")
        self.lbl_pinned_hint.configure(
            text=f"{down_count} ĐANG MẤT KẾT NỐI" if down_count else "ĐÃ PHỤC HỒI"
        )

        for entry in sorted(self._pinned_incidents.values(), key=lambda e: e["time"], reverse=True):
            self._render_pinned_item(entry)

    def _render_pinned_item(self, entry):
        is_down = entry["status"] == "down"
        icon, incident_label, incident_color = self._pinned_incident_style(entry)
        color = incident_color if is_down else Style.COLOR_SUCCESS

        row = ctk.CTkFrame(self._pinned_items_frame, fg_color=Style.BG_CARD, corner_radius=8,
                            border_color=color, border_width=1)
        row.pack(fill="x", pady=3)

        state_icon = "✓" if not is_down else icon
        ctk.CTkLabel(row, text=f"{state_icon} {entry.get('display_target') or entry['node']}", font=Style.FONT_BOLD_11,
                     text_color=color, anchor="w").pack(side="left", padx=10, pady=6)

        status_text = "MẤT KẾT NỐI" if is_down else "ĐÃ PHỤC HỒI"
        ctk.CTkLabel(
            row, text=f"{incident_label} • {status_text}", font=Style.FONT_BOLD_11, text_color=color
        ).pack(side="right", padx=10)
        self._bind_pinned_context_menu(row, entry["pin_key"])

    @staticmethod
    def _pinned_incident_style(entry):
        """Trả về biểu tượng, nhãn và màu nhận diện của sự cố đang pin."""
        event_types = entry.get("types", set())
        if TYPE_SDH_STUCK in event_types:
            return "🧊", "SDH TREO ROI", "#7C3AED"
        if TYPE_SDH_DOWN in event_types:
            return "📡", "SDH ĐỨT TUYẾN", "#A855F7"
        if TYPE_INTERFACE in event_types:
            return "🔌", "INTERFACE DOWN", Style.COLOR_WARNING
        return "●", "NODE DOWN", Style.COLOR_DANGER

    def _bind_pinned_context_menu(self, row, key: str):
        """Gắn menu chuột phải xóa riêng dòng đang được pin."""
        menu = tk.Menu(row, tearoff=0)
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

    def _load_recent_incidents(self):
        """Khôi phục tối đa 100 event gần nhất để có thể ACK sau khi mở lại app."""
        rows = self._logger.read_incidents(limit=_MAX_DISPLAY_ROWS)
        events = [
            {
                "time": row.get("timestamp", ""),
                "node": row.get("node", ""),
                "event_type": row.get("event_type", ""),
                "message": "",
                "is_ack": row.get("acknowledged") == "Yes",
            }
            for row in rows
        ]

        self._incidents = list(reversed(events))
        for event in events:
            if not event["is_ack"] and event["event_type"] in _PINNED_EVENT_TYPES:
                if event["event_type"] in _CRITICAL_EVENT_TYPES:
                    self._active_critical_alerts.add(
                        self._alarm_key(event["event_type"], event["node"])
                    )
                self._upsert_pinned_event(event)
            elif event["event_type"] == TYPE_UP:
                self._resolve_alarm_node(event["node"])
                self._mark_pinned_recovered(event)
        self._seed_pinned_from_active()
        self._rebuild_filtered_view()
        self._refresh_stats()

    def _process_events(self, events):
        grouped_events = self._group_neighbor_events(events)
        fresh_events = []
        needs_full_rebuild = False
        # 1. Ghi log + cập nhật state + đưa vào danh sách nội bộ (chưa vẽ UI, chưa phát âm)
        for ev in grouped_events:
            self._logger.log_incident(ev)
            etype = ev.get("event_type", "")
            node  = ev.get("node", "")
            if etype in _CRITICAL_EVENT_TYPES:
                self._active_critical_alerts.add(self._alarm_key(etype, node))
                self._upsert_pinned_event(ev)
            elif etype == TYPE_INTERFACE:
                self._upsert_pinned_event(ev)
            elif etype == TYPE_UP:
                self._resolve_alarm_node(node)
                self._mark_pinned_recovered(ev)
            is_fresh, truncated = self._add_row(ev, rebuild=False)
            if is_fresh:
                fresh_events.append(ev)
            else:
                # Event bị gộp vào dòng neighbor đã render sẵn -> badge/message
                # của dòng đó đã đổi, phải rebuild toàn bộ mới cập nhật đúng.
                needs_full_rebuild = True
            needs_full_rebuild = needs_full_rebuild or truncated

        # 2. Vẽ event mới lên nhật ký TRƯỚC khi phát âm thanh. Khi có event bị
        # gộp vào dòng cũ hoặc danh sách vừa bị cắt bớt, phải rebuild toàn bộ
        # để khớp lại đúng nội dung; ngược lại chỉ cần chèn thêm các dòng mới
        # lên đầu, tránh huỷ/vẽ lại toàn bộ danh sách mỗi lần có event tới.
        if needs_full_rebuild:
            self._rebuild_filtered_view()
        else:
            for ev in fresh_events:
                if self._row_visible(ev):
                    self._render_row(ev, insert_top=True)
            self._update_event_footer()
        self._refresh_stats()

        # 3. Phát âm thanh sau khi event đã hiển thị, để không bị chen trước UI.
        # Các event neighbor bị gộp vào dòng đã tồn tại (is_fresh=False) không
        # phát lại âm thanh vì cảnh báo đó vẫn đang kêu liên tục.
        for ev in fresh_events:
            self._play_sound_windows(ev.get("event_type", ""), ev.get("node", ""))

        print(f"[UI] Đã cập nhật {len(fresh_events)}/{len(grouped_events)} sự cố mới lên bảng.")

    def _play_sound_windows(self, event_type: str, node: str = ""):
        """Phát âm thanh + giọng nói thông báo thông qua Audio Engine V3.

        Âm thanh được đẩy sang background thread để KHÔNG chặn UI thread —
        nhờ đó cảnh báo hiển thị lên bảng ĐỒNG THỜI với lúc âm thanh phát ra,
        thay vì phải chờ MCI mở/phát file xong mới render.
        """
        try:
            muted = self._audio.is_muted(event_type) if hasattr(self._audio, "is_muted") else False
            keep_siren = event_type == TYPE_UP and bool(self._active_critical_alerts)
            # Phát âm thanh song song, không block việc render cảnh báo.
            threading.Thread(
                target=self._audio.trigger,
                kwargs={
                    "event_type": event_type,
                    "node": node,
                    "allow_recovery_sound": not keep_siren,
                },
                daemon=True,
            ).start()
            if keep_siren:
                print(
                    f"[UI] Đã ghi nhận phục hồi {node}, nhưng còn "
                    f"{len(self._active_critical_alerts)} cảnh báo nghiêm trọng; giữ nguyên còi."
                )
                return
            if event_type in _CRITICAL_EVENT_TYPES and not muted:
                self._activate_siren_ui()
            elif event_type == TYPE_UP:
                self._clear_siren_ui()
        except Exception as e:
            print(f"[UI] Lỗi gửi tín hiệu âm thanh: {e}")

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
        first["message"] = self._format_neighbor_message(first)
        return first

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
                f = tkfont.Font(family=family, size=size, weight=weight)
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
        }
        fg, bg = badge_cfg.get(etype, (Style.TEXT_MAIN, Style.BG_CARD))
        
        badge_text = etype.upper()
        if event.get("is_neighbor_group"):
            badge_text = f"NEIGHBOR x{event.get('neighbor_count', 1)}"
        elif etype == TYPE_NODE:
            badge_text = "NODE DOWN"
        elif etype == TYPE_INTERFACE:
            badge_text = "INTF DOWN"
        elif etype == TYPE_SDH_STUCK:
            badge_text = "SDH TREO"
        elif etype == TYPE_UP:
            badge_text = "INTF UP" if target_type == "interface" else "NODE UP"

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
            return etype in (TYPE_NODE, TYPE_INTERFACE, TYPE_SDH_DOWN, TYPE_SDH_STUCK)
        if self._display_filter == _FILTER_UP:
            return etype == TYPE_UP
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
        # ACK chỉ có ý nghĩa với sự cố (DOWN), không áp dụng cho sự kiện phục hồi.
        if event.get("event_type") != TYPE_UP and not event.get("is_ack"):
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
            if not self._active_critical_alerts:
                self._kill_all_alerts()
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
        self._kill_all_alerts()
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
        """
        self._audio.kill_switch()
        self._siren_active = False
        self._show_siren_indicator(False)
        self._stop_blink()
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
        self._audio.start_siren(TYPE_NODE)
        self.after(3000, self._audio.stop_siren)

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
        self.after(3000, self._audio.stop_siren)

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
            current_min_len = int(line_slider.get())    if line_slider    else 70
            freeze_slider    = getattr(self, 'slider_freeze_scans', None)
            current_freeze_scans = int(freeze_slider.get()) if freeze_slider else 6
            freeze_enabled_var = getattr(self, '_freeze_detection_var', None)
            current_freeze_enabled = bool(freeze_enabled_var.get()) if freeze_enabled_var else True
            recheck_entry = getattr(self, 'ent_recheck_min', None)
            try:
                current_recheck_min = max(1, int(float(recheck_entry.get()))) if recheck_entry else self._vision.recheck_interval_min
            except (ValueError, TypeError):
                current_recheck_min = self._vision.recheck_interval_min

            # Ap dung cho Backend truoc khi khoi dong
            self._vision.set_poll_interval(current_poll)
            self._vision.set_detection_mode(current_mode)
            self._vision.set_min_line_length(current_min_len)
            self._vision.set_freeze_scan_threshold(current_freeze_scans)
            self._vision.set_freeze_detection_enabled(current_freeze_enabled)
            self._vision.set_recheck_interval_min(current_recheck_min)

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

