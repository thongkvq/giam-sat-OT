"""Còi NODE_DOWN hú mãi dù có event Interface Up: tái hiện + chốt hành vi đúng.

Dữ liệu lấy nguyên văn từ bảng sự cố trên SolarWinds thật (`node` == `message`).

Ba lỗi được chốt ở đây:
  1. "X has stopped responding (Request Timed Out)" dựng khoá bằng CẢ CÂU nên
     "Node X is Up." / "X is responding again..." không đóng được cảnh báo.
  2. Câu dạng cổng `<trạm> - <cổng> · <mô tả> Down|Up` với tên cổng không nằm
     trong danh sách nhận diện (Ethernet1/0/5, Serial0/0/1, Bridge-Aggregation1…)
     bị xếp NODE_DOWN (hú còi) hoặc bị bỏ hẳn.
  3. Câu dạng cổng bị xếp theo chữ trong MÔ TẢ thay vì trạng thái ở CUỐI câu.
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
    TYPE_INTERFACE_UP,
    TYPE_NODE,
    TYPE_UP,
    normalize_node_key,
    normalize_station_name,
)
from filters.incident_tracker import IncidentTracker  # noqa: E402
from storage.incident_logger import IncidentLogger  # noqa: E402
from ui_dashboard import UIScadaMonitor, _FILTER_ALL  # noqa: E402

# ── Bảng sự cố trên SolarWinds thật ──────────────────────────────────────────
CABE = "CaiBe-SW.spc-scada.com"
STATION = "TC1-DTP-SW1.spc-scada.com"

TIMEOUT_DOWN = f"{CABE} has stopped responding (Request Timed Out)"
TIMEOUT_DOWN_NODE = f"Node {CABE} has stopped responding (Request Timed Out)"
RESPONDING_AGAIN = f"{CABE} is responding again. Response time is 3 milliseconds."
NODE_DOWN = f"Node {CABE} is Down."
NODE_UP = f"Node {CABE} is Up."

PORT_ETH_DOWN = f"{STATION} - Ethernet1/0/5 · to node B Down"
PORT_ETH_UP = f"{STATION} - Ethernet1/0/5 · to node B Up"
PORT_SERIAL_DOWN = f"{STATION} - Serial0/0/1 · NODE-B Down"
PORT_SERIAL_UP = f"{STATION} - Serial0/0/1 · NODE-B Up"
PORT_BAGG_DOWN = f"{STATION} - Bridge-Aggregation1 · uplink Down"
PORT_BAGG_UP = f"{STATION} - Bridge-Aggregation1 · uplink Up"
PORT_TRAP_UP = f"{STATION} - GigabitEthernet1/0/17 · Node Down link Up"
PORT_TRAP_DOWN = f"{STATION} - GigabitEthernet1/0/17 · Node Up link Down"

KEY_CABE = normalize_node_key(CABE)
KEY_STATION = normalize_node_key(STATION)


def key_of_port(port: str) -> str:
    return f"{KEY_STATION}|interface|{port.casefold()}"


class FakeAudio:
    def __init__(self):
        self.notify_calls = []
        self.siren_active = False

    def is_muted(self, event_type):
        return False

    def notify(self, events, active):
        self.notify_calls.append((list(events), set(active)))
        self.siren_active = bool(active)

    def sync_active(self, active):
        self.siren_active = bool(active)

    def adopt_silenced(self, active):
        pass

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
    ui._refresh_pinned_view = lambda: None
    ui._rebuild_filtered_view = lambda: None
    ui._render_row = lambda ev, insert_top=False: None
    ui._update_event_footer = lambda: None
    ui._refresh_stats = lambda: None
    ui._activate_siren_ui = lambda: setattr(ui, "_siren_active", True)
    ui._clear_siren_ui = lambda: setattr(ui, "_siren_active", False)
    return ui


def feed(ui, time, node, message=None):
    """Đi đúng đường thật: EventFilter.filter_events → _process_events."""
    raw = [{"time": time, "node": node, "message": node if message is None else message}]
    filtered = EventFilter.filter_events(raw)
    assert filtered, f"event bị lọc mất: {node!r}"
    ui._process_events(filtered)
    return filtered


def classified(message: str) -> dict:
    """Event như `filter_events` trả về (node == message, đúng như SolarWinds thật)."""
    events = EventFilter.filter_events([{"time": "10/13/2026 9:12 AM", "node": message, "message": message}])
    assert events, f"event bị lọc mất: {message!r}"
    return events[0]


class AlarmClosingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ui = make_ui(self._tmp.name)

    # ── 1. "has stopped responding" phải dùng khoá TÊN TRẠM ─────────────────
    def test_timeout_sentence_is_node_down_keyed_by_station_only(self):
        for message in (TIMEOUT_DOWN, TIMEOUT_DOWN_NODE):
            event = classified(message)
            self.assertEqual(event["event_type"], TYPE_NODE, message)
            self.assertEqual(normalize_node_key(message), KEY_CABE, message)
            target = EventFilter.describe_target(event)
            self.assertEqual(target["target_type"], "node", message)
            self.assertEqual(target["display_target"], CABE, message)

        self.assertEqual(normalize_node_key(TIMEOUT_DOWN), normalize_node_key(NODE_DOWN))
        self.assertEqual(normalize_node_key(TIMEOUT_DOWN), normalize_node_key(NODE_UP))

    def test_responding_again_is_node_recovery_with_the_same_key(self):
        event = classified(RESPONDING_AGAIN)
        self.assertEqual(event["event_type"], TYPE_UP)
        self.assertEqual(EventFilter.voice_kind(event), TYPE_UP)
        target = EventFilter.describe_target(event)
        self.assertEqual(target["target_type"], "node")
        self.assertEqual(target["display_target"], CABE)
        self.assertEqual(normalize_node_key(RESPONDING_AGAIN), KEY_CABE)

    def test_responding_again_stops_the_timeout_siren(self):
        feed(self.ui, "10/13/2026 9:12 AM", TIMEOUT_DOWN)
        self.assertEqual(self.ui._active_critical_alerts, {(TYPE_NODE, KEY_CABE)})
        self.assertTrue(self.ui._audio.siren_active)

        feed(self.ui, "10/13/2026 9:14 AM", RESPONDING_AGAIN)

        self.assertEqual(self.ui._active_critical_alerts, set())
        self.assertFalse(self.ui._audio.siren_active)

    def test_node_up_stops_the_timeout_siren(self):
        feed(self.ui, "10/13/2026 9:12 AM", TIMEOUT_DOWN)
        feed(self.ui, "10/13/2026 9:20 AM", NODE_UP)

        self.assertEqual(self.ui._active_critical_alerts, set())
        self.assertFalse(self.ui._audio.siren_active)

    # ── 2. Dạng cổng: LUÔN là event cổng, bất kể tên cổng / mô tả ───────────
    def test_port_form_is_always_an_interface_event(self):
        # Điểm cuối CHỈ hiện khi mô tả là MỘT TÊN THIẾT BỊ; mô tả nhiều từ
        # ("to node B") là ghi chú ⇒ dòng hiển thị giữ NGUYÊN câu gốc.
        cases = (
            (PORT_ETH_DOWN, "Ethernet1/0/5", "", TYPE_INTERFACE),
            (PORT_SERIAL_DOWN, "Serial0/0/1", "NODE-B", TYPE_INTERFACE),
            (PORT_BAGG_DOWN, "Bridge-Aggregation1", "uplink", TYPE_INTERFACE),
            (PORT_ETH_UP, "Ethernet1/0/5", "", TYPE_UP),
            (PORT_SERIAL_UP, "Serial0/0/1", "NODE-B", TYPE_UP),
            (PORT_BAGG_UP, "Bridge-Aggregation1", "uplink", TYPE_UP),
        )
        for message, port, endpoint, expected in cases:
            event = classified(message)
            self.assertEqual(event["event_type"], expected, message)
            self.assertEqual(normalize_node_key(message), KEY_STATION, message)
            self.assertEqual(normalize_station_name(message), STATION, message)
            self.assertEqual(EventFilter.extract_interface_name(message), port, message)
            target = EventFilter.describe_target(event)
            self.assertEqual(target["target_type"], "interface", message)
            self.assertEqual(target["interface"], port, message)
            self.assertEqual(target["endpoint_a"], STATION, message)
            self.assertEqual(target["endpoint_b"], endpoint, message)
            self.assertEqual(
                target["display_target"],
                f"{STATION} [{port}] → {endpoint}" if endpoint else message,
                message,
            )

    def test_port_down_alerts_nothing_and_port_up_closes_its_pin(self):
        for down, up, port in (
            (PORT_ETH_DOWN, PORT_ETH_UP, "Ethernet1/0/5"),
            (PORT_SERIAL_DOWN, PORT_SERIAL_UP, "Serial0/0/1"),
            (PORT_BAGG_DOWN, PORT_BAGG_UP, "Bridge-Aggregation1"),
        ):
            ui = make_ui(self._tmp.name)
            feed(ui, "10/13/2026 9:12 AM", down)
            self.assertEqual(ui._active_critical_alerts, set(), f"{port}: còi không được hú")
            self.assertFalse(ui._audio.siren_active, port)
            self.assertEqual(ui._pinned_incidents[key_of_port(port)]["status"], "down", port)

            feed(ui, "10/13/2026 9:14 AM", up)
            self.assertEqual(ui._pinned_incidents[key_of_port(port)]["status"], "recovered", port)

    # ── 3. Trạng thái lấy từ TỪ CUỐI CÂU, không lấy từ mô tả ────────────────
    def test_port_description_state_words_do_not_override_trailing_state(self):
        event = classified(PORT_TRAP_UP)
        self.assertEqual(event["event_type"], TYPE_UP, PORT_TRAP_UP)
        self.assertEqual(EventFilter.voice_kind(event), TYPE_INTERFACE_UP, PORT_TRAP_UP)
        self.assertEqual(EventFilter.describe_target(event)["target_type"], "interface")

        event = classified(PORT_TRAP_DOWN)
        self.assertEqual(event["event_type"], TYPE_INTERFACE, PORT_TRAP_DOWN)

        # Down rồi Up của cùng cổng: khung ghim phải được gỡ
        ui = self.ui
        feed(ui, "10/13/2026 9:12 AM", PORT_TRAP_DOWN)
        feed(ui, "10/13/2026 9:14 AM", PORT_TRAP_UP)
        self.assertEqual(ui._active_critical_alerts, set())
        self.assertEqual(
            ui._pinned_incidents[key_of_port("GigabitEthernet1/0/17")]["status"], "recovered"
        )

    # ── 4. Bất biến: NODE_DOWN không bao giờ là "cổng" ─────────────────────
    def test_no_node_down_event_reports_an_interface_target(self):
        for message in (
            TIMEOUT_DOWN, TIMEOUT_DOWN_NODE, NODE_DOWN, NODE_UP, RESPONDING_AGAIN,
            PORT_ETH_DOWN, PORT_ETH_UP, PORT_SERIAL_DOWN, PORT_SERIAL_UP,
            PORT_BAGG_DOWN, PORT_BAGG_UP, PORT_TRAP_UP, PORT_TRAP_DOWN,
            "Node CORE-SW-01 is Down", "Node 172.31.1.5:8080 Down",
            "Interface Gi1/0/1 is Down",
            "Interface GigabitEthernet0/1 on Node CORE-01 is Down",
            "Node CORE-01 lost connectivity", "Node CORE-01 is unreachable",
        ):
            event = classified(message)
            target = EventFilter.describe_target(event)
            if event["event_type"] == TYPE_NODE:
                self.assertNotEqual(
                    target["target_type"], "interface",
                    f"{message!r} xếp NODE_DOWN nhưng lại là cổng",
                )

    # ── 5. Từng cặp Down/Up: sau Up thì không còn cảnh báo nào ──────────────
    def test_every_down_up_pair_closes_its_alarm(self):
        pairs = (
            (TIMEOUT_DOWN, RESPONDING_AGAIN),
            (TIMEOUT_DOWN, NODE_UP),
            (TIMEOUT_DOWN_NODE, NODE_UP),
            (NODE_DOWN, NODE_UP),
            (PORT_ETH_DOWN, PORT_ETH_UP),
            (PORT_SERIAL_DOWN, PORT_SERIAL_UP),
            (PORT_BAGG_DOWN, PORT_BAGG_UP),
            (PORT_TRAP_DOWN, PORT_TRAP_UP),
        )
        for down, up in pairs:
            ui = make_ui(self._tmp.name)
            feed(ui, "10/13/2026 9:12 AM", down)
            feed(ui, "10/13/2026 9:14 AM", up)
            self.assertEqual(ui._active_critical_alerts, set(), f"{down!r} → {up!r}")
            self.assertFalse(ui._audio.siren_active, f"{down!r} → {up!r}")

    def test_node_alarm_survives_a_port_up_but_dies_on_node_up(self):
        ui = self.ui
        feed(ui, "10/13/2026 9:12 AM", TIMEOUT_DOWN)
        feed(ui, "10/13/2026 9:12 AM", PORT_ETH_DOWN)
        alarm = {(TYPE_NODE, KEY_CABE)}
        self.assertEqual(ui._active_critical_alerts, alarm)

        feed(ui, "10/13/2026 9:14 AM", PORT_ETH_UP)      # chỉ một cổng lên

        self.assertEqual(ui._active_critical_alerts, alarm, "Up của cổng không được tắt còi trạm")
        self.assertTrue(ui._audio.siren_active)

        feed(ui, "10/13/2026 9:20 AM", NODE_UP)          # trạm lên thật

        self.assertEqual(ui._active_critical_alerts, set())
        self.assertFalse(ui._audio.siren_active)

    def test_station_names_that_look_like_ports_are_still_node_alarms(self):
        """Tên trạm trùng tiền tố tên cổng không được biến Node Down thành sự cố cổng."""
        for name in ("Site1-SW.spc-scada.com", "BRIDGE-1.spc-scada.com", "Base2-SW",
                     "Net-1-SW", "Te1-SW.spc-scada.com", "SE1-SW", "Tunnel5-SW"):
            with self.subTest(name=name):
                ui = make_ui(self._tmp.name)
                key = {(TYPE_NODE, name.casefold())}
                for down in (f"{name} has stopped responding (Request Timed Out)",
                             f"Node {name} is Down."):
                    self.assertEqual(classified(down)["event_type"], TYPE_NODE, down)
                    feed(ui, "10/13/2026 9:12 AM", down)
                    self.assertEqual(ui._active_critical_alerts, key, down)

                feed(ui, "10/13/2026 9:14 AM", f"Node {name} is Up.")

                self.assertEqual(ui._active_critical_alerts, set(), name)
                self.assertFalse(ui._audio.siren_active)

    def test_routing_neighbor_down_is_not_a_node_alarm(self):
        """Log máy vận hành 13/10: 'The neighbor on Node X went down.' từng hú còi Node Down
        mà không câu phục hồi nào đóng được."""
        ui = self.ui
        down = "The neighbor  on Node BCC01.evnspc.com.vn went down."
        self.assertEqual(classified(down)["event_type"], TYPE_INTERFACE)

        feed(ui, "10/13/2026 10:52 AM", down)

        self.assertEqual(ui._active_critical_alerts, set())
        self.assertFalse(ui._audio.siren_active)
        # Láng giềng lên lại bị bỏ qua: không được đóng nhầm cảnh báo Node Down của trạm.
        for up in ("The neighbor  on Node BCC01.evnspc.com.vn came up.",
                   "The neighbor  on Node BCC01.evnspc.com.vn is up."):
            self.assertEqual(
                EventFilter.filter_events([{"time": "10/13/2026 10:55 AM", "node": up, "message": up}]), [])

    # ── 6. Tên trạm có " - " mà KHÔNG phải cổng: giữ nguyên ────────────────
    def test_station_names_with_a_dash_stay_nodes(self):
        for station in ("A - Telecom", "A - Power", "A - Service"):
            for state in ("Down", "Up"):
                message = f"Node {station} is {state}."
                event = classified(message)
                self.assertEqual(normalize_station_name(message), station, message)
                target = EventFilter.describe_target(event)
                self.assertEqual((target["target_type"], target["display_target"]), ("node", station), message)
        self.assertNotEqual(normalize_node_key("Node A - Telecom is Down."),
                            normalize_node_key("Node A - Power is Down."))

    # ── 7. Tên cổng phổ biến còn thiếu phải được nhận diện ─────────────────
    def test_common_interface_names_are_recognised(self):
        for port in (
            "Ethernet1/0/5", "Serial0/0/1", "Bridge-Aggregation1", "Eth-Trunk1",
            "XGigabitEthernet1/0/1", "Tunnel10", "Loopback0", "Port-channel3",
            "10GE1/0/1", "25GE1/0/1", "40GE1/0/1", "100GE1/0/1",
            "GigabitEthernet1/0/17", "Gi1/0/17", "Te1/1/1", "Fa0/24", "Po12",
            "ge-1/1/1.0", "Vlan100", "Route-Aggregation1",
        ):
            message = f"SW-A - {port} · uplink Down"
            self.assertEqual(EventFilter.extract_interface_name(message), port, message)
            self.assertEqual(EventFilter.classify(message), TYPE_INTERFACE, message)
            self.assertEqual(normalize_station_name(message), "SW-A", message)
            self.assertEqual(EventFilter.classify(f"SW-A - {port} · uplink Up"), TYPE_UP, message)

    # ── 8. Log CSV cũ (cột node là nguyên câu) vẫn đóng được ────────────────
    def test_reloaded_timeout_incident_is_closed_by_later_up(self):
        for up in (NODE_UP, RESPONDING_AGAIN):
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            ui = make_ui(tmp.name)
            ui._logger.log_incident(
                {"time": "10/13/2026 9:12 AM", "node": TIMEOUT_DOWN, "event_type": TYPE_NODE}
            )
            ui._load_recent_incidents()

            self.assertEqual(ui._active_critical_alerts, {(TYPE_NODE, KEY_CABE)}, up)

            feed(ui, "10/13/2026 9:20 AM", up)

            self.assertEqual(ui._active_critical_alerts, set(), up)


if __name__ == "__main__":
    unittest.main()
