"""Native Qt dashboard for the EVN OT Alert Center.

This is a real desktop UI (PySide6), not a browser-based dashboard.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QSplitter,
    QTableView,
    QTabWidget,
    QTextEdit,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from evn_alert_center.models import AckStatus, EventSource, Severity, UnifiedEvent
from evn_alert_center.services import EventService


COLS = ["Time", "Source", "Severity", "Region", "Site / Node / ROI", "Event Type", "Message", "ACK Status"]


class EventTableModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.events: list[UnifiedEvent] = []

    def set_events(self, events: list[UnifiedEvent]) -> None:
        self.beginResetModel()
        self.events = events
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self.events)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(COLS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return COLS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        event = self.events[index.row()]
        values = [
            event.timestamp.strftime("%H:%M:%S"),
            event.source.value,
            event.severity.value,
            event.region,
            event.target,
            event.event_type,
            event.message,
            event.ack_status.value,
        ]
        if role == Qt.DisplayRole:
            return values[index.column()]
        if role == Qt.ForegroundRole:
            if event.severity == Severity.CRITICAL:
                return QColor("#fecaca")
            if event.severity == Severity.MAJOR:
                return QColor("#fde68a")
            if event.severity == Severity.RESTORED:
                return QColor("#bbf7d0")
            return QColor("#E5E7EB")
        if role == Qt.BackgroundRole:
            if event.ack_status == AckStatus.UNACKED and event.severity in {Severity.CRITICAL, Severity.MAJOR}:
                return QColor("#2a1418")
            if event.is_new:
                return QColor("#11243a")
            return QColor("#151A22")
        if role == Qt.FontRole and event.ack_status == AckStatus.UNACKED:
            font = QFont()
            font.setBold(True)
            return font
        return None

    def event_at(self, row: int) -> UnifiedEvent | None:
        if 0 <= row < len(self.events):
            return self.events[row]
        return None


class NativeAlertCenter(QMainWindow):
    def __init__(self, service: EventService):
        super().__init__()
        self.service = service
        self.current_events: list[UnifiedEvent] = []
        self.selected_event: UnifiedEvent | None = None
        self.setWindowTitle("EVN OT Alert Center - Native NOC Dashboard")
        self.resize(1680, 980)
        self.setMinimumSize(1280, 760)
        self._build_ui()
        self._apply_style()
        self.refresh()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(3000)

    def _build_ui(self) -> None:
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(18, 14, 18, 18)
        root_layout.setSpacing(12)
        self.setCentralWidget(root)

        header = QHBoxLayout()
        title = QLabel("EVN OT Alert Center")
        title.setObjectName("Title")
        subtitle = QLabel("Native event-log-first NOC dashboard - SolarWinds + Vision SDH/ROI")
        subtitle.setObjectName("Muted")
        title_box = QVBoxLayout()
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box, 1)
        self.status = QLabel("● Offline")
        self.status.setObjectName("StatusPill")
        self.last_update = QLabel("Last update: --:--:--")
        self.last_update.setObjectName("Muted")
        self.btn_toggle = QPushButton("Start monitoring")
        self.btn_toggle.clicked.connect(self.toggle_monitoring)
        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_mute = QPushButton("Tắt chuông")
        self.btn_mute.clicked.connect(self.service._audio.kill_switch)
        for w in [self.status, self.last_update, self.btn_toggle, self.btn_refresh, self.btn_mute]:
            header.addWidget(w)
        root_layout.addLayout(header)

        self.kpi_grid = QGridLayout()
        self.kpi_labels: dict[str, QLabel] = {}
        kpis = [
            ("active", "Total active"), ("unacked", "Unacknowledged"), ("solarwinds", "SolarWinds"), ("vision", "Vision SDH/ROI"),
            ("node_down", "Node Down"), ("interface_down", "Interface Down"), ("restored", "Restored"), ("critical_major", "Critical/Major"),
        ]
        for i, (key, label) in enumerate(kpis):
            card = QFrame()
            card.setObjectName("Card")
            lay = QVBoxLayout(card)
            value = QLabel("0")
            value.setObjectName("KpiValue")
            caption = QLabel(label)
            caption.setObjectName("KpiLabel")
            lay.addWidget(value)
            lay.addWidget(caption)
            self.kpi_labels[key] = value
            self.kpi_grid.addWidget(card, 0, i)
        root_layout.addLayout(self.kpi_grid)

        self.main_tabs = QTabWidget()
        root_layout.addWidget(self.main_tabs, 1)

        dashboard = QWidget()
        dashboard_layout = QVBoxLayout(dashboard)
        splitter = QSplitter(Qt.Horizontal)
        dashboard_layout.addWidget(splitter, 1)
        splitter.addWidget(self._build_center())
        splitter.addWidget(self._build_vision_dashboard_panel())
        splitter.setSizes([1120, 420])

        self.main_tabs.addTab(dashboard, "Realtime Event Log")
        self.main_tabs.addTab(self._build_settings_area(), "Settings")
        self.main_tabs.addTab(self._build_solarwinds_page(), "SolarWinds")
        self.main_tabs.addTab(self._build_system_logs_page(), "System Logs")

        toolbar = QToolBar("Actions")
        self.addToolBar(Qt.BottomToolBarArea, toolbar)
        for text, func in [
            ("ACK selected", self.ack_selected), ("ACK all displayed", self.ack_all), ("Clear displayed", self.clear_displayed),
            ("Export CSV", self.export_csv), ("Neighbor Down", lambda: self.generate(EventSource.SOLARWINDS, "neighbor")),
            ("Interface Down", lambda: self.generate(EventSource.SOLARWINDS, "interface_down")),
            ("Interface Up", lambda: self.generate(EventSource.SOLARWINDS, "interface_up")),
            ("Node Down", lambda: self.generate(EventSource.SOLARWINDS, "node_down")),
            ("Node Up", lambda: self.generate(EventSource.SOLARWINDS, "node_up")),
            ("SDH Down", lambda: self.generate(EventSource.VISION, "sdh_down")),
            ("SDH Stuck", lambda: self.generate(EventSource.VISION, "sdh_stuck")),
            ("Emergency", lambda: self.generate(EventSource.MANUAL)),
        ]:
            act = QAction(text, self)
            act.triggered.connect(func)
            toolbar.addAction(act)

    def _build_filters(self) -> QWidget:
        box = QFrame()
        box.setObjectName("Card")
        lay = QVBoxLayout(box)
        lay.addWidget(QLabel("Filters"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search site/node/ROI/message")
        self.search.textChanged.connect(self.refresh)
        self.source = self._combo(["All"] + [s.value for s in EventSource])
        self.severity = self._combo(["All"] + [s.value for s in Severity])
        self.ack = self._combo(["All", "Unacknowledged", "Acknowledged"])
        self.event_type = self._combo(["All", "NODE_DOWN", "INTERFACE_DOWN", "NODE_UP", "SDH_DOWN", "SDH_STUCK", "SYSTEM_STATUS", "MANUAL_EMERGENCY"])
        self.active_only = QCheckBox("Show only active events")
        self.active_only.stateChanged.connect(self.refresh)
        self.autoscroll = QCheckBox("Auto-scroll event log")
        self.autoscroll.setChecked(True)
        for label, widget in [("Search", self.search), ("Source", self.source), ("Severity", self.severity), ("ACK", self.ack), ("Event type", self.event_type)]:
            lay.addWidget(QLabel(label))
            lay.addWidget(widget)
        lay.addWidget(self.active_only)
        lay.addWidget(self.autoscroll)
        clear = QPushButton("Clear filters")
        clear.clicked.connect(self.clear_filters)
        lay.addWidget(clear)
        lay.addStretch(1)
        return box

    def _combo(self, items: list[str]) -> QComboBox:
        combo = QComboBox()
        combo.addItems(items)
        combo.currentTextChanged.connect(self.refresh)
        return combo

    def _build_center(self) -> QWidget:
        box = QFrame()
        box.setObjectName("Card")
        lay = QVBoxLayout(box)
        self.tabs = QTabWidget()
        for name in ["All", "Unacknowledged", "SolarWinds", "Vision SDH", "Node Down", "Interface Down", "Restored"]:
            self.tabs.addTab(QWidget(), name)
        self.tabs.currentChanged.connect(self.refresh)
        lay.addWidget(self.tabs)
        self.table_model = EventTableModel()
        self.table = QTableView()
        self.table.setModel(self.table_model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setAlternatingRowColors(False)
        self.table.doubleClicked.connect(self.open_related_module)
        self.table.selectionModel().selectionChanged.connect(self.update_selected_from_table)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.Stretch)
        lay.addWidget(self.table, 1)
        self.empty = QLabel("Không có sự kiện đang hoạt động\nHệ thống đang giám sát bình thường")
        self.empty.setObjectName("Empty")
        self.empty.hide()
        lay.addWidget(self.empty)
        return box

    def _build_vision_dashboard_panel(self) -> QWidget:
        box = QFrame()
        box.setObjectName("Card")
        lay = QVBoxLayout(box)
        title = QLabel("Vision SDH / ROI")
        title.setObjectName("SectionTitle")
        lay.addWidget(title)
        self.vision_status = QLabel("Vision status: waiting for ROI configuration")
        self.vision_status.setObjectName("Muted")
        lay.addWidget(self.vision_status)
        self.vision_preview = QLabel("Live image/map/ROI preview\n\nROI calibration and SDH detection controls are in Settings > Vision SDH detection.")
        self.vision_preview.setObjectName("Empty")
        lay.addWidget(self.vision_preview, 1)
        row = QHBoxLayout()
        btn_settings = QPushButton("Vision settings")
        btn_settings.clicked.connect(lambda: self.main_tabs.setCurrentIndex(1))
        btn_mock = QPushButton("Mock Vision event")
        btn_mock.clicked.connect(lambda: self.generate(EventSource.VISION))
        btn_stop = QPushButton("Stop Vision")
        btn_stop.clicked.connect(self.service._vision.stop)
        row.addWidget(btn_settings)
        row.addWidget(btn_mock)
        row.addWidget(btn_stop)
        lay.addLayout(row)
        self.vision_recent = QTextEdit()
        self.vision_recent.setReadOnly(True)
        self.vision_recent.setFixedHeight(170)
        lay.addWidget(QLabel("Recent Vision SDH events"))
        lay.addWidget(self.vision_recent)
        return box
    def _build_detail(self) -> QWidget:
        box = QFrame()
        box.setObjectName("Card")
        lay = QVBoxLayout(box)
        title = QLabel("Event Detail")
        title.setObjectName("SectionTitle")
        self.detail = QTextEdit()
        self.detail.setReadOnly(True)
        self.note = QTextEdit()
        self.note.setPlaceholderText("Operator note...")
        self.note.setFixedHeight(90)
        btn_ack = QPushButton("ACK event")
        btn_ack.clicked.connect(self.ack_selected)
        btn_open = QPushButton("Open related module")
        btn_open.clicked.connect(self.open_related_module)
        lay.addWidget(title)
        lay.addWidget(self.detail, 1)
        lay.addWidget(QLabel("Note"))
        lay.addWidget(self.note)
        lay.addWidget(btn_ack)
        lay.addWidget(btn_open)
        return box

    def _form_row(self, layout: QVBoxLayout, label: str, widget: QWidget) -> QWidget:
        layout.addWidget(QLabel(label))
        layout.addWidget(widget)
        return widget

    def _build_settings_area(self) -> QWidget:
        tabs = QTabWidget()
        tabs.addTab(self._build_solarwinds_settings(), "SolarWinds")
        tabs.addTab(self._build_audio_settings(), "Audio alerts")
        tabs.addTab(self._build_vision_settings(), "Vision SDH detection")
        tabs.addTab(self._build_filter_settings(), "Filters")
        tabs.addTab(self._build_test_tools(), "Test tools")
        tabs.addTab(self._build_system_logs_page(), "System logs")
        return tabs

    def _build_solarwinds_settings(self) -> QWidget:
        page = QFrame(); page.setObjectName("Card")
        lay = QVBoxLayout(page)
        lay.addWidget(QLabel("SolarWinds source / configuration"))
        self.sw_endpoint = QLineEdit(os.environ.get("SOLARWINDS_URL", "https://172.31.1.14"))
        self.sw_interval = QSpinBox(); self.sw_interval.setRange(5, 3600); self.sw_interval.setValue(int(os.environ.get("POLL_INTERVAL_SECONDS", "30")))
        self.sw_login_mode = QComboBox(); self.sw_login_mode.addItems(["manual", "auto"]); self.sw_login_mode.setCurrentText(os.environ.get("LOGIN_MODE", "manual"))
        self._form_row(lay, "API endpoint / Orion URL", self.sw_endpoint)
        self._form_row(lay, "Scan interval (seconds)", self.sw_interval)
        self._form_row(lay, "Login mode", self.sw_login_mode)
        self.sw_status_label = QLabel(f"Connection status: {self.service.status_text}")
        self.sw_sync_label = QLabel(f"Latest sync: {self.service.last_update:%d/%m/%Y %H:%M:%S}")
        lay.addWidget(self.sw_status_label); lay.addWidget(self.sw_sync_label)
        row = QHBoxLayout()
        test = QPushButton("Test connection"); test.clicked.connect(lambda: QMessageBox.information(self, "SolarWinds", f"Current status: {self.service.status_text}"))
        save = QPushButton("Save and sync configuration"); save.clicked.connect(self.save_solarwinds_settings)
        row.addWidget(test); row.addWidget(save); lay.addLayout(row); lay.addStretch(1)
        return page

    def _build_audio_settings(self) -> QWidget:
        page = QFrame(); page.setObjectName("Card")
        lay = QVBoxLayout(page)
        lay.addWidget(QLabel("Audio alerts"))
        self.master_volume = QSlider(Qt.Horizontal); self.master_volume.setRange(0, 100); self.master_volume.setValue(100); self.master_volume.valueChanged.connect(lambda v: self.service._audio.set_volume(v / 100))
        self.tts_toggle = QCheckBox("Enable TTS"); self.tts_toggle.setChecked(True); self.tts_toggle.stateChanged.connect(lambda s: self.service._audio.set_voice_enabled(bool(s)))
        self.voice_speed = QSlider(Qt.Horizontal); self.voice_speed.setRange(80, 350); self.voice_speed.setValue(165); self.voice_speed.valueChanged.connect(self.service._audio.set_voice_rate)
        self._form_row(lay, "Master volume", self.master_volume)
        lay.addWidget(self.tts_toggle)
        self._form_row(lay, "Voice speed", self.voice_speed)
        for event_type in ["NODE_DOWN", "INTERFACE_DOWN", "NODE_UP", "SDH_DOWN", "SDH_STUCK"]:
            mute = QCheckBox(f"Mute {event_type}"); mute.stateChanged.connect(lambda s, et=event_type: self.service._audio.set_event_muted(et, bool(s)))
            lay.addWidget(mute)
        row = QHBoxLayout()
        for text, func in [("Test gong", lambda: self.service._audio.trigger("NODE_DOWN", "Test")), ("Test bell", lambda: self.service._audio.trigger("INTERFACE_DOWN", "Test")), ("Test restored", lambda: self.service._audio.trigger("NODE_UP", "Test")), ("Mute all / kill switch", self.service._audio.kill_switch)]:
            btn = QPushButton(text); btn.clicked.connect(func); row.addWidget(btn)
        lay.addLayout(row); lay.addStretch(1)
        return page

    def _build_vision_settings(self) -> QWidget:
        page = QFrame(); page.setObjectName("Card")
        lay = QVBoxLayout(page)
        lay.addWidget(QLabel("Vision SDH detection"))
        self.vision_interval = QSpinBox(); self.vision_interval.setRange(2, 60); self.vision_interval.setValue(5); self.vision_interval.valueChanged.connect(self.service._vision.set_poll_interval)
        self.vision_mode = QComboBox(); self.vision_mode.addItems(["opencv", "simple"]); self.vision_mode.currentTextChanged.connect(self.service._vision.set_detection_mode)
        self.red_threshold = QSlider(Qt.Horizontal); self.red_threshold.setRange(50, 255); self.red_threshold.setValue(140); self.red_threshold.valueChanged.connect(self.service._vision.set_red_threshold)
        self.line_length = QSlider(Qt.Horizontal); self.line_length.setRange(10, 300); self.line_length.setValue(70); self.line_length.valueChanged.connect(self.service._vision.set_min_line_length)
        self.freeze_count = QSpinBox(); self.freeze_count.setRange(2, 60); self.freeze_count.setValue(6); self.freeze_count.valueChanged.connect(self.service._vision.set_freeze_scan_threshold)
        self.cluster_cooldown = QSpinBox(); self.cluster_cooldown.setRange(0, 240); self.cluster_cooldown.setValue(180); self.cluster_cooldown.valueChanged.connect(lambda v: self.service._vision.set_cluster_cooldown_seconds(v * 60))
        self.freeze_enabled = QCheckBox("Dangling/falling/frozen ROI alarm enabled"); self.freeze_enabled.setChecked(True); self.freeze_enabled.stateChanged.connect(lambda s: self.service._vision.set_freeze_detection_enabled(bool(s)))
        for label, widget in [("Scan interval", self.vision_interval), ("Image processing mode", self.vision_mode), ("Red threshold", self.red_threshold), ("Detection sensitivity / min line length", self.line_length), ("Consecutive frame count before alert", self.freeze_count), ("Per-line cooldown (minutes)", self.cluster_cooldown)]:
            self._form_row(lay, label, widget)
        lay.addWidget(self.freeze_enabled)
        roi = QPushButton("ROI configuration entry point"); roi.clicked.connect(lambda: QMessageBox.information(self, "ROI", "Use existing ROI selector/calibration flow here.")); lay.addWidget(roi)
        lay.addStretch(1)
        return page

    def _build_filter_settings(self) -> QWidget:
        page = QFrame(); page.setObjectName("Card")
        lay = QVBoxLayout(page)
        lay.addWidget(QLabel("Filter settings"))
        self.whitelist_edit = QTextEdit("\n".join(sorted(getattr(__import__("filters.event_filter", fromlist=["EventFilter"]).EventFilter, "node_whitelist", []))))
        self.blacklist_edit = QTextEdit("\n".join(sorted(getattr(__import__("filters.event_filter", fromlist=["EventFilter"]).EventFilter, "node_blacklist", []))))
        self.keyword_edit = QTextEdit("\n".join(sorted(getattr(__import__("filters.event_filter", fromlist=["EventFilter"]).EventFilter, "keyword_blacklist", []))))
        self._form_row(lay, "Whitelist stations", self.whitelist_edit)
        self._form_row(lay, "Blacklist stations", self.blacklist_edit)
        self._form_row(lay, "Blocked keywords", self.keyword_edit)
        save = QPushButton("Apply filter rules"); save.clicked.connect(self.apply_filter_settings); lay.addWidget(save)
        return page

    def _build_test_tools(self) -> QWidget:
        page = QFrame(); page.setObjectName("Card")
        lay = QVBoxLayout(page)
        lay.addWidget(QLabel("Test tools"))
        for text, source, scenario in [
            ("Neighbor Down", EventSource.SOLARWINDS, "neighbor"),
            ("Interface Down", EventSource.SOLARWINDS, "interface_down"),
            ("Interface Up", EventSource.SOLARWINDS, "interface_up"),
            ("Node Down", EventSource.SOLARWINDS, "node_down"),
            ("Node Up", EventSource.SOLARWINDS, "node_up"),
            ("SDH Down", EventSource.VISION, "sdh_down"),
            ("SDH Stuck", EventSource.VISION, "sdh_stuck"),
            ("Emergency", EventSource.MANUAL, None),
        ]:
            btn = QPushButton(text); btn.clicked.connect(lambda _, s=source, c=scenario: self.generate(s, c)); lay.addWidget(btn)
        for text, func in [("Test gong", lambda: self.service._audio.trigger("NODE_DOWN", "Test")), ("Test bell", lambda: self.service._audio.trigger("INTERFACE_DOWN", "Test")), ("Test beep/restored", lambda: self.service._audio.trigger("NODE_UP", "Test"))]:
            btn = QPushButton(text); btn.clicked.connect(func); lay.addWidget(btn)
        lay.addStretch(1)
        return page

    def _build_vision_page(self) -> QWidget:
        page = QFrame(); page.setObjectName("Card")
        lay = QVBoxLayout(page)
        lay.addWidget(QLabel("Vision SDH / ROI module"))
        preview = QLabel("Live image/map/ROI preview appears here when Vision is configured.\nRecent Vision SDH events stay in the central event log.")
        preview.setObjectName("Empty")
        lay.addWidget(preview, 1)
        open_settings = QPushButton("Open Vision settings"); open_settings.clicked.connect(lambda: self.main_tabs.setCurrentIndex(1)); lay.addWidget(open_settings)
        return page

    def _build_solarwinds_page(self) -> QWidget:
        return self._build_solarwinds_settings()

    def _build_system_logs_page(self) -> QWidget:
        page = QFrame(); page.setObjectName("Card")
        lay = QVBoxLayout(page)
        lay.addWidget(QLabel("System logs"))
        self.log_search = QLineEdit(); self.log_search.setPlaceholderText("Search logs")
        self.log_level = QComboBox(); self.log_level.addItems(["All", "Info", "Warning", "Error"])
        self.logs_text = QTextEdit(); self.logs_text.setReadOnly(True)
        lay.addWidget(self.log_search); lay.addWidget(self.log_level); lay.addWidget(self.logs_text, 1)
        export = QPushButton("Export logs"); export.clicked.connect(lambda: QMessageBox.information(self, "Logs", "Logs are kept in the application logs folder.")); lay.addWidget(export)
        return page

    def save_solarwinds_settings(self) -> None:
        self.service._scraper.set_config({"url": self.sw_endpoint.text(), "poll_interval": int(self.sw_interval.value()), "login_mode": self.sw_login_mode.currentText()})
        QMessageBox.information(self, "SolarWinds", "Configuration applied to scraper service.")

    def apply_filter_settings(self) -> None:
        from filters.event_filter import EventFilter
        EventFilter.node_whitelist = {x.strip() for x in self.whitelist_edit.toPlainText().splitlines() if x.strip()}
        EventFilter.node_blacklist = {x.strip() for x in self.blacklist_edit.toPlainText().splitlines() if x.strip()}
        EventFilter.keyword_blacklist = {x.strip() for x in self.keyword_edit.toPlainText().splitlines() if x.strip()}
        self.refresh()
        QMessageBox.information(self, "Filters", "Filter rules applied.")
    def filters(self) -> dict[str, object]:
        return {
            "query": "",
            "source": "All",
            "severity": "All",
            "ack": "All",
            "event_type": "All",
            "active_only": False,
            "tab": self.tabs.tabText(self.tabs.currentIndex()) if hasattr(self, "tabs") else "All",
        }

    def refresh(self) -> None:
        self.current_events = self.service.get_filtered(self.filters())
        self.table_model.set_events(self.current_events)
        self.empty.setVisible(not self.current_events)
        self.status.setText(f"● {self.service.status_text}")
        self.last_update.setText(f"Last update: {self.service.last_update:%H:%M:%S}")
        if hasattr(self, "sw_status_label"):
            self.sw_status_label.setText(f"Connection status: {self.service.status_text}")
            self.sw_sync_label.setText(f"Latest sync: {self.service.last_update:%d/%m/%Y %H:%M:%S}")
        if hasattr(self, "logs_text"):
            self.logs_text.setPlainText("\n".join(f"{r.get('time','')} [{r.get('level','')}] {r.get('message','')}" for r in self.service.system_logs[:200]))
        if hasattr(self, "vision_recent"):
            vision_events = [e for e in self.service.events if e.source == EventSource.VISION][:8]
            self.vision_recent.setPlainText("\n".join(f"{e.timestamp:%H:%M:%S} | {e.severity.value} | {e.message}" for e in vision_events))
            self.vision_status.setText(f"Vision status: {self.service._vision.get_last_error() or ('running' if self.service._vision.is_running() else 'stopped / not configured')}")
        self.btn_toggle.setText("Stop monitoring" if self.service.monitoring else "Start monitoring")
        for key, value in self.service.kpis().items():
            if key in self.kpi_labels:
                self.kpi_labels[key].setText(str(value))

    def update_selected_from_table(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        self.selected_event = self.table_model.event_at(rows[0].row()) if rows else None
        self.render_detail()

    def render_detail(self) -> None:
        e = self.selected_event
        if not e:
            self.detail.setText("Select an event row to inspect full details.")
            return
        self.detail.setHtml(f"""
        <h2>{e.message}</h2>
        <p><b>Source:</b> {e.source.value} &nbsp; <b>Severity:</b> {e.severity.value}</p>
        <p><b>Time:</b> {e.timestamp:%d/%m/%Y %H:%M:%S}</p>
        <p><b>Region:</b> {e.region}</p>
        <p><b>Site/Node/ROI:</b> {e.target} / {e.roi or '-'}</p>
        <p><b>Event type:</b> {e.event_type}</p>
        <p><b>Status:</b> {e.status}</p>
        <p><b>ACK:</b> {e.ack_status.value}</p>
        <pre>{e.raw_payload}</pre>
        """)

    def toggle_monitoring(self) -> None:
        self.service.stop() if self.service.monitoring else self.service.start()
        self.refresh()

    def ack_selected(self) -> None:
        if self.selected_event:
            self.service.ack_event(self.selected_event.id)
            self.refresh()
            self.render_detail()

    def ack_all(self) -> None:
        self.service.ack_all([e.id for e in self.current_events])
        self.refresh()

    def clear_displayed(self) -> None:
        self.service.clear_displayed([e.id for e in self.current_events])
        self.refresh()

    def export_csv(self) -> None:
        path = self.service.export_csv(self.current_events)
        QMessageBox.information(self, "Export CSV", f"Exported to:\n{path}")

    def generate(self, source: EventSource, scenario: str | None = None) -> None:
        self.service.add_event(self.service.generate_mock_event(source, scenario=scenario))
        self.refresh()

    def generate_neighbor(self) -> None:
        self.generate(EventSource.SOLARWINDS, "neighbor")

    def clear_filters(self) -> None:
        self.search.clear()
        self.source.setCurrentText("All")
        self.severity.setCurrentText("All")
        self.ack.setCurrentText("All")
        self.event_type.setCurrentText("All")
        self.active_only.setChecked(False)
        self.refresh()

    def open_related_module(self) -> None:
        if not self.selected_event:
            return
        if self.selected_event.source == EventSource.VISION:
            QMessageBox.information(self, "Vision SDH", "Vision SDH/ROI module will focus the related ROI when configured.")
        elif self.selected_event.source == EventSource.SOLARWINDS:
            QMessageBox.information(self, "SolarWinds", "SolarWinds source/configuration module.")

    def closeEvent(self, event) -> None:
        self.service.stop()
        super().closeEvent(event)

    def _apply_style(self) -> None:
        self.setStyleSheet("""
        QMainWindow, QWidget { background: #0B0F14; color: #E5E7EB; font-family: Segoe UI; font-size: 12px; }
        QFrame#Card { background: #151A22; border: 1px solid #263244; border-radius: 14px; }
        QLabel#Title { font-size: 26px; font-weight: 900; color: #E5E7EB; }
        QLabel#SectionTitle { font-size: 18px; font-weight: 800; }
        QLabel#Muted, QLabel#KpiLabel { color: #94A3B8; }
        QLabel#KpiValue { font-size: 26px; font-weight: 900; color: #38BDF8; }
        QLabel#StatusPill { color: #10B981; padding: 7px 12px; border: 1px solid #14532d; border-radius: 10px; background: #052e20; }
        QLabel#Empty { color: #94A3B8; font-size: 18px; qproperty-alignment: AlignCenter; padding: 40px; }
        QPushButton { background: #1B2230; border: 1px solid #263244; border-radius: 9px; padding: 8px 12px; }
        QPushButton:hover { background: #243044; }
        QLineEdit, QComboBox, QTextEdit { background: #0F141C; border: 1px solid #263244; border-radius: 8px; padding: 7px; color: #E5E7EB; }
        QTableView { background: #151A22; alternate-background-color: #111827; gridline-color: #263244; selection-background-color: #1d4ed8; }
        QHeaderView::section { background: #111827; color: #94A3B8; border: 0; border-bottom: 1px solid #263244; padding: 8px; font-weight: 800; }
        QTabWidget::pane { border: 1px solid #263244; border-radius: 8px; }
        QTabBar::tab { background: #1B2230; color: #94A3B8; padding: 8px 14px; border-top-left-radius: 8px; border-top-right-radius: 8px; }
        QTabBar::tab:selected { background: #2563eb; color: white; }
        """)


def run_native() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("EVN OT Alert Center")
    service = EventService(use_mock=os.environ.get("EVN_ALERT_USE_MOCK", "1") != "0")
    window = NativeAlertCenter(service)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run_native())




