"""Ghép cặp Down–Up theo tên trạm đã chuẩn hoá (lỗi: event Up không gỡ được pin).

Dữ liệu dùng đúng như trên SolarWinds thật: `node` == `message` (link trong ô nội
dung bọc cả câu thông báo, kèm trạng thái ở cuối).
"""

import os
import sys
import tempfile
import types
import unittest


def _ensure_gui_modules():
    """Máy chạy test không có tkinter/customtkinter: cắm stub tối thiểu để import
    được ui_dashboard (chỉ dùng cho lớp UIScadaMonitor, không vẽ gì)."""
    class _Dummy:
        def __init__(self, *a, **k):
            pass

        def __call__(self, *a, **k):
            return _Dummy()

        def __getattr__(self, name):
            return _Dummy

    def _stub(name):
        mod = types.ModuleType(name)
        mod.__path__ = []
        mod.__getattr__ = lambda attr: _Dummy
        return mod

    for name in ("tkinter", "tkinter.messagebox", "tkinter.font", "customtkinter"):
        try:
            __import__(name)
        except Exception:
            sys.modules.setdefault(name, _stub(name))


_ensure_gui_modules()

from filters.event_filter import (  # noqa: E402
    EventFilter,
    TYPE_INTERFACE,
    TYPE_NODE,
    TYPE_UP,
    normalize_station_name,
)
from storage.incident_logger import IncidentLogger  # noqa: E402
from filters.incident_tracker import IncidentTracker  # noqa: E402
from ui_dashboard import UIScadaMonitor, _FILTER_ALL  # noqa: E402

STATION = "TC1-DTP-SW1.spc-scada.com"
IFACE_17 = "GigabitEthernet1/0/17"
IFACE_18 = "GigabitEthernet1/0/18"
PORT_DOWN = f"{STATION} - {IFACE_17} · *TC1-DTP-SW2* Down"
PORT_UP = f"{STATION} - {IFACE_17} · *TC1-DTP-SW2* Up"
PORT2_DOWN = f"{STATION} - {IFACE_18} · *TC1-DTP-SW2* Down"
NODE_DOWN = f"Node {STATION} is Down."
NODE_UP = f"Node {STATION} is Up."
CABE_DOWN = "Node CaiBe-SW.spc-scada.com is Down."
CABE_UP = "Node CaiBe-SW.spc-scada.com is Up."

KEY_IFACE_17 = f"{STATION.casefold()}|interface|{IFACE_17.casefold()}"


class FakeAudio:
    def __init__(self):
        self.notify_calls = []
        self.adopted = None
        self.siren_active = False

    def is_muted(self, event_type):
        return False

    def notify(self, events, active):
        self.notify_calls.append((list(events), set(active)))
        self.siren_active = bool(active)

    def sync_active(self, active):
        self.siren_active = bool(active)

    def adopt_silenced(self, active):
        self.adopted = set(active)

    def kill_switch(self):
        self.siren_active = False


class PinEnabled:
    def get(self):
        return True


def make_ui(tmpdir):
    ui = object.__new__(UIScadaMonitor)
    ui._pinned_incidents = {}
    ui._pinned_remove_jobs = {}
    ui._pin_active_var = PinEnabled()
    ui._pinned_refresh_suspended = False
    ui._active_critical_alerts = set()
    ui._audio = FakeAudio()
    ui._siren_active = False
    ui._incidents = []
    ui._display_filter = _FILTER_ALL
    ui._incident_tracker = IncidentTracker()
    ui._logger = IncidentLogger(csv_path=os.path.join(tmpdir, "scada_incidents.csv"))
    ui.after = lambda _delay, _callback: "remove-job"
    ui.after_cancel = lambda _job: None
    # Phần vẽ: không cần cho logic ghép cặp.
    ui._refresh_pinned_view = lambda: None
    ui._rebuild_filtered_view = lambda: None
    ui._render_row = lambda ev, insert_top=False: None
    ui._update_event_footer = lambda: None
    ui._refresh_stats = lambda: None

    # Chỉ báo còi: giữ đúng logic thật (bật/tắt theo trạng thái bộ phát âm thanh)
    # nhưng không đụng widget Tkinter.
    def _activate_siren_ui():
        ui._siren_active = True

    def _clear_siren_ui():
        ui._siren_active = False

    ui._activate_siren_ui = _activate_siren_ui
    ui._clear_siren_ui = _clear_siren_ui
    return ui


def feed(ui, time, node, message=None):
    """Đi đúng đường thật: EventFilter.filter_events → _process_events."""
    raw = [{"time": time, "node": node, "message": node if message is None else message}]
    filtered = EventFilter.filter_events(raw)
    assert filtered, f"event bị lọc mất: {node!r}"
    ui._process_events(filtered)
    return filtered


class RecoveryPairingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ui = make_ui(self._tmp.name)

    # ── 1. Up của cổng gỡ đúng mục ghim của cổng đó ──────────────────────────
    def test_port_up_clears_its_pin_and_nothing_else(self):
        ui = self.ui
        feed(ui, "10/13/2026 9:04 AM", PORT_UP)          # Up trước đó (chưa có pin)
        feed(ui, "10/13/2026 9:12 AM", PORT_DOWN)        # Down → ghim
        feed(ui, "10/13/2026 9:12 AM", PORT2_DOWN)       # cổng khác cùng trạm
        feed(ui, "10/13/2026 9:12 AM", NODE_DOWN)        # mục NODE DOWN cùng trạm

        self.assertIn(KEY_IFACE_17, ui._pinned_incidents)
        self.assertEqual(ui._pinned_incidents[KEY_IFACE_17]["status"], "down")

        feed(ui, "10/13/2026 9:14 AM", PORT_UP)          # Up thật → phải gỡ

        self.assertEqual(ui._pinned_incidents[KEY_IFACE_17]["status"], "recovered")

        statuses = {e["status"] for k, e in ui._pinned_incidents.items() if k != KEY_IFACE_17}
        self.assertEqual(statuses, {"down"}, "Up của một cổng không được đụng mục khác")

    def test_up_sequence_from_operating_screen_leaves_no_open_pin(self):
        ui = self.ui
        feed(ui, "10/13/2026 9:04 AM", PORT_UP)
        feed(ui, "10/13/2026 9:12 AM", PORT_DOWN)
        feed(ui, "10/13/2026 9:14 AM", PORT_UP)

        open_pins = [k for k, e in ui._pinned_incidents.items() if e["status"] == "down"]
        self.assertEqual(open_pins, [], "khung SỰ CỐ ĐANG DIỄN RA còn giữ cổng đã Up")

    def test_port_up_does_not_close_the_node_alarm_of_the_same_station(self):
        ui = self.ui
        feed(ui, "10/13/2026 9:12 AM", NODE_DOWN)
        feed(ui, "10/13/2026 9:12 AM", PORT_DOWN)
        alarm = {(TYPE_NODE, STATION.casefold())}
        self.assertEqual(ui._active_critical_alerts, alarm)

        feed(ui, "10/13/2026 9:14 AM", PORT_UP)          # chỉ cổng 17 lên

        self.assertEqual(ui._active_critical_alerts, alarm, "Up của cổng không được đóng cảnh báo Node Down")
        self.assertTrue(ui._audio.siren_active)
        self.assertEqual(ui._pinned_incidents[STATION.casefold()]["status"], "down")

        feed(ui, "10/13/2026 9:20 AM", NODE_UP)          # node lên thật

        self.assertEqual(ui._active_critical_alerts, set())
        self.assertFalse(ui._audio.siren_active)
        self.assertEqual(ui._pinned_incidents[STATION.casefold()]["status"], "recovered")

    def test_station_names_starting_like_port_abbreviations_stay_nodes(self):
        for station in ("GiongTrom-SW.spc-scada.com", "GiaRai-SW.spc-scada.com", "Posco-SW", "TelecomHub-SW", "Fabric-SW"):
            for state in ("Down", "Up"):
                message = f"Node {station} is {state}."
                event = {"node": message, "message": message, "event_type": EventFilter.classify(message)}
                target = EventFilter.describe_target(event)
                self.assertEqual((target["target_type"], target["display_target"]), ("node", station), message)
            self.assertEqual(EventFilter.voice_kind(event), "NODE_UP")
        # cổng viết tắt thật vẫn nhận ra
        for iface in ("Gi1/0/17", "Te1/1/1", "Fa0/24", "Po12", "Eth1/5", "GigabitEthernet1/0/17", "Port-channel3", "ge-1/1/1.0"):
            self.assertEqual(EventFilter.extract_interface_name(f"SW-A - {iface} · uplink Down"), iface)

    def test_node_up_of_gi_named_station_closes_its_alarm(self):
        ui = self.ui
        feed(ui, "10/13/2026 9:10 AM", "Node GiongTrom-SW.spc-scada.com is Down.")
        self.assertEqual(len(ui._active_critical_alerts), 1)

        feed(ui, "10/13/2026 9:20 AM", "Node GiongTrom-SW.spc-scada.com is Up.")

        self.assertEqual(ui._active_critical_alerts, set())
        self.assertTrue(all(e["status"] == "recovered" for e in ui._pinned_incidents.values()))

    # ── ACK / xoá trong log khi nhiều dòng cùng trạm cùng phút ──────────────
    def log_three_rows(self):
        logger = self.ui._logger
        for message, event_type in ((NODE_DOWN, TYPE_NODE), (PORT_DOWN, TYPE_INTERFACE), (PORT2_DOWN, TYPE_INTERFACE)):
            logger.log_incident({"time": "10/13/2026 9:12 AM", "node": message, "event_type": event_type})
        rows = logger._read_all()
        return logger, rows[0]["timestamp"]

    def test_ack_marks_exactly_the_chosen_row(self):
        logger, stamp = self.log_three_rows()

        self.assertTrue(logger.acknowledge_incident(stamp, PORT2_DOWN))

        acked = [row["node"] for row in logger._read_all() if row["acknowledged"] == "Yes"]
        self.assertEqual(acked, [IncidentLogger._sanitize_node(PORT2_DOWN)])

    def test_delete_removes_exactly_the_chosen_row(self):
        logger, stamp = self.log_three_rows()

        self.assertTrue(logger.delete_incident(stamp, PORT2_DOWN, TYPE_INTERFACE))

        left = [row["node"] for row in logger._read_all()]
        self.assertEqual(left, [IncidentLogger._sanitize_node(NODE_DOWN), IncidentLogger._sanitize_node(PORT_DOWN)])

    def test_ack_still_finds_a_row_by_station_when_the_name_was_shortened(self):
        logger, stamp = self.log_three_rows()

        self.assertTrue(logger.acknowledge_incident(stamp, STATION))      # chỉ còn tên trạm

        self.assertEqual(sum(row["acknowledged"] == "Yes" for row in logger._read_all()), 1)

    # ── 2. Up của node đóng đúng cảnh báo node đó ───────────────────────────
    def test_node_up_closes_alert_pin_and_siren(self):
        ui = self.ui
        feed(ui, "10/13/2026 9:10 AM", CABE_DOWN)
        self.assertEqual(len(ui._active_critical_alerts), 1)
        self.assertTrue(ui._pinned_incidents)

        feed(ui, "10/13/2026 9:20 AM", CABE_UP)

        self.assertEqual(ui._active_critical_alerts, set())
        self.assertTrue(all(e["status"] == "recovered" for e in ui._pinned_incidents.values()))
        self.assertFalse(ui._audio.siren_active)
        self.assertFalse(ui._siren_active)

    # ── 3. Nạp lại từ log CSV (message rỗng) rồi Up thật đến sau ────────────
    def test_reloaded_interface_pin_is_cleared_by_later_up(self):
        ui = self.ui
        ui._logger.log_incident(
            {"time": "10/13/2026 9:12 AM", "node": PORT_DOWN, "event_type": TYPE_INTERFACE}
        )
        ui._load_recent_incidents()

        self.assertIn(KEY_IFACE_17, ui._pinned_incidents)
        self.assertEqual(ui._pinned_incidents[KEY_IFACE_17]["status"], "down")

        feed(ui, "10/13/2026 9:14 AM", PORT_UP)

        self.assertEqual(ui._pinned_incidents[KEY_IFACE_17]["status"], "recovered")

    # ── 4. Chuẩn hoá tên trạm: Down/Up cùng đối tượng ra cùng một chuỗi ─────
    def test_station_name_is_identical_for_down_and_up(self):
        self.assertEqual(
            normalize_station_name(PORT_DOWN),
            normalize_station_name(PORT_UP),
        )
        self.assertEqual(normalize_station_name(PORT_DOWN), STATION)
        self.assertEqual(normalize_station_name(NODE_DOWN), STATION)
        self.assertEqual(normalize_station_name(NODE_UP), STATION)
        self.assertEqual(normalize_station_name(CABE_DOWN), "CaiBe-SW.spc-scada.com")
        self.assertEqual(normalize_station_name(CABE_UP), "CaiBe-SW.spc-scada.com")

    def test_legacy_ip_form_pairs_down_with_up(self):
        from filters.event_filter import normalize_node_key

        down = normalize_node_key("Node 172.31.1.5:8080 Down")
        up = normalize_node_key("Node 172.31.1.5:8080 Up")
        self.assertEqual(down, up)

    def test_clean_and_vision_names_are_unchanged(self):
        for name in (
            "CORE-01",
            "Phần mềm SDH / ROI Vision",
            "Tuyến Truyền Dẫn (SDH)",
            "EVN-HCM-CORE-01",
        ):
            self.assertEqual(normalize_station_name(name), name)
        self.assertEqual(
            normalize_station_name("Interface Gi0/1 on Node CORE-01 is Down"),
            "CORE-01",
        )
        self.assertEqual(
            normalize_station_name("Interface Gi0/1 on Node CORE-01 is Up"),
            "CORE-01",
        )


if __name__ == "__main__":
    unittest.main()
