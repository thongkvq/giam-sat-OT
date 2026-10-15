"""Sự cố lặp: cùng một sự cố (cùng khoá mục tiêu, cùng trạng thái) chỉ báo âm thanh MỘT lần.

Dữ liệu dùng nguyên văn các câu trên trang Events của SolarWinds thật (14/10/2026),
trường `node` == cả câu `message`.
"""

import os
import queue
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
    TYPE_SDH_DOWN,
    TYPE_SDH_STUCK,
    TYPE_SDH_UP,
    TYPE_UP,
)
from filters.incident_tracker import IncidentTracker  # noqa: E402
from storage.incident_logger import IncidentLogger  # noqa: E402
from ui_dashboard import UIScadaMonitor, _FILTER_ALL  # noqa: E402

# ── Các câu thật của SolarWinds ──────────────────────────────────────────────
C = "110kV-DuLong-SW.spc-scada.com is responding again. Response time is 9 milliseconds."
D = "Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak Down"
E = "Node 110kV-DuLong-SW.spc-scada.com is Down."
G = "110kV-DuLong-SW.spc-scada.com has stopped responding (Request Timed Out)"
B = "Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak Up"
STATION_DULONG = "110kV-DuLong-SW.spc-scada.com"

PORT_17_DOWN = "TC1-DTP-SW1.spc-scada.com - GigabitEthernet1/0/17 · uplink Down"
PORT_18_DOWN = "TC1-DTP-SW1.spc-scada.com - GigabitEthernet1/0/18 · uplink Down"
NODE_DOWN_SAME_STATION = "Node TC1-DTP-SW1.spc-scada.com is Down."
NEIGHBOR_DOWN = "The neighbor 10.10.10.2 on Node EVN-HCM-CORE-01 changed state to Down"


def event_of(message: str, event_type=None, time="10/14/2026 5:50 AM") -> dict:
    return {
        "time": time,
        "node": message,
        "message": message,
        "event_type": event_type or EventFilter.classify(message),
    }


class FakeClock:
    def __init__(self, start=0.0):
        self.value = float(start)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += float(seconds)


class IncidentTrackerTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        # Cửa sổ lặp của bộ đếm: 20 giây (mặc định mới).
        self.tracker = IncidentTracker(clock=self.clock)

    # ── Một sự cố node (G + E + E) chỉ báo MỘT lần ──────────────────────────
    def test_timeout_then_two_down_lines_is_one_incident(self):
        self.assertTrue(self.tracker.observe(event_of(G)))
        self.assertFalse(self.tracker.observe(event_of(E)))
        self.assertFalse(self.tracker.observe(event_of(E)))

    def test_recovery_is_reported_right_after_the_repeats(self):
        self.assertTrue(self.tracker.observe(event_of(G)))
        self.assertFalse(self.tracker.observe(event_of(E)))
        self.assertFalse(self.tracker.observe(event_of(E)))
        self.assertTrue(self.tracker.observe(event_of(C)))     # phục hồi → báo

    # ── Down → Up → Down → Up luôn là bốn lần báo ───────────────────────────
    def test_down_up_down_up_of_one_port_is_four_reports(self):
        for message in (D, B, D, B):
            self.assertTrue(self.tracker.observe(event_of(message)), message)

    def test_node_down_up_down_is_three_reports(self):
        for message in (E, C, E):
            self.assertTrue(self.tracker.observe(event_of(message)), message)

    # ── Cửa sổ lặp: 20 giây ─────────────────────────────────────────────────
    def test_default_window_is_twenty_seconds(self):
        self.assertEqual(IncidentTracker().repeat_window_seconds, 20)

    def test_same_down_sentence_is_reported_again_after_the_window(self):
        self.assertTrue(self.tracker.observe(event_of(E)))
        self.clock.advance(19)
        self.assertFalse(self.tracker.observe(event_of(E)))
        self.clock.advance(2)                                  # quá 20s kể từ lần BÁO
        self.assertTrue(self.tracker.observe(event_of(E)))

    def test_repeats_do_not_push_the_remembered_moment_forward(self):
        self.assertTrue(self.tracker.observe(event_of(E)))
        self.clock.advance(7)
        self.assertFalse(self.tracker.observe(event_of(E)))
        self.clock.advance(7)
        self.assertFalse(self.tracker.observe(event_of(E)))
        self.clock.advance(7)                                  # 21s kể từ lần BÁO đầu
        self.assertTrue(self.tracker.observe(event_of(E)))

    # ── Hai cổng khác nhau trên cùng một trạm không lẫn nhau ────────────────
    def test_two_ports_of_one_station_do_not_mix(self):
        self.assertTrue(self.tracker.observe(event_of(PORT_17_DOWN)))
        self.assertTrue(self.tracker.observe(event_of(PORT_18_DOWN)))
        self.assertFalse(self.tracker.observe(event_of(PORT_17_DOWN)))
        self.assertFalse(self.tracker.observe(event_of(PORT_18_DOWN)))

    def test_node_incident_of_that_station_is_a_separate_incident(self):
        self.assertTrue(self.tracker.observe(event_of(PORT_17_DOWN)))
        self.assertTrue(self.tracker.observe(event_of(NODE_DOWN_SAME_STATION)))
        self.assertFalse(self.tracker.observe(event_of(NODE_DOWN_SAME_STATION)))

    # ── SDH và láng giềng: luôn báo, không theo dõi ─────────────────────────
    def test_sdh_events_are_always_reported(self):
        sdh_events = (
            {"node": "Tuyến Truyền Dẫn (SDH)", "message": "[Vision] Phát hiện 1 tuyến đứt",
             "event_type": TYPE_SDH_DOWN},
            {"node": "Vision SDH Console", "roi": "ROI-03",
             "message": "[Vision] ROI image unchanged", "event_type": TYPE_SDH_STUCK},
            {"node": "Phần mềm SDH / ROI Vision", "message": "[Vision] ROI đã thay đổi trở lại",
             "event_type": TYPE_SDH_UP},
        )
        for _ in range(3):
            for event in sdh_events:
                self.assertTrue(self.tracker.observe(dict(event)), event["event_type"])

    def test_neighbor_events_are_always_reported(self):
        for _ in range(3):
            self.assertTrue(self.tracker.observe(event_of(NEIGHBOR_DOWN)))

    # ── Không dựng được khoá mục tiêu: luôn báo, không ghi nhớ ──────────────
    def test_two_events_without_a_target_are_both_reported(self):
        no_target = {"time": "10/14/2026 6:00 AM", "node": "", "message": "",
                     "event_type": TYPE_NODE}
        self.assertEqual(EventFilter.target_key(no_target), "")

        self.assertTrue(self.tracker.observe(dict(no_target)))
        self.clock.advance(10)
        self.assertTrue(self.tracker.observe(dict(no_target)))
        self.assertEqual(len(self.tracker), 0)

    # ── Giới hạn bộ nhớ ─────────────────────────────────────────────────────
    def test_oldest_keys_are_dropped_when_memory_is_full(self):
        tracker = IncidentTracker(clock=self.clock, max_keys=3)
        for index in range(5):
            self.clock.advance(1)
            self.assertTrue(tracker.observe(event_of(f"Node CORE-{index} is Down.")))
        self.assertLessEqual(len(tracker), 3)
        # Khoá MỚI NHẤT vẫn được nhớ nên dòng lặp của nó vẫn bị chặn.
        self.assertFalse(tracker.observe(event_of("Node CORE-4 is Down.")))


class FakeAudio:
    def __init__(self, fail_notify=False):
        self.notify_calls = []      # (events, active)
        self.beep_calls = 0
        self.siren_active = False
        self.fail_notify = fail_notify

    def is_muted(self, event_type):
        return False

    def notify(self, events, active):
        if self.fail_notify:
            raise RuntimeError("bộ phát âm thanh hỏng")
        self.notify_calls.append((list(events), set(active)))
        self.siren_active = bool(active)

    def beep_warning(self, event_type=None):
        self.beep_calls += 1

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


class ProcessEventsRepeatTests(unittest.TestCase):
    """Đi đúng đường thật: EventFilter.filter_events → _process_events."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ui = make_ui(tmp.name)

    def test_one_turn_with_timeout_and_two_down_lines_sounds_once(self):
        raw = [
            {"time": "10/14/2026 5:50 AM", "node": G, "message": G},
            {"time": "10/14/2026 5:50 AM", "node": E, "message": E},
            {"time": "10/14/2026 5:51 AM", "node": E, "message": E},
        ]
        filtered = EventFilter.filter_events(raw)
        self.assertEqual([ev["event_type"] for ev in filtered], [TYPE_NODE] * 3)

        self.ui._process_events(filtered)

        # Nhật ký (file log + danh sách hiển thị) vẫn đủ 3 dòng.
        self.assertEqual(len(self.ui._logger.read_incidents(limit=100)), 3)
        self.assertEqual(len(self.ui._incidents), 3)

        # Âm thanh chỉ MỘT event Node Down cho cả lượt.
        self.assertEqual(len(self.ui._audio.notify_calls), 1)
        events, _active = self.ui._audio.notify_calls[0]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], TYPE_NODE)
        self.assertEqual(EventFilter.normalize_node_key(events[0][1]), STATION_DULONG.casefold())

    def test_repeated_line_still_keeps_the_open_alarm_and_the_pin(self):
        raw = [
            {"time": "10/14/2026 5:50 AM", "node": E, "message": E},
            {"time": "10/14/2026 5:51 AM", "node": E, "message": E},
        ]
        self.ui._process_events(EventFilter.filter_events(raw))

        self.assertEqual(self.ui._active_critical_alerts, {(TYPE_NODE, STATION_DULONG.casefold())})
        self.assertEqual(self.ui._audio.siren_active, True)
        self.assertEqual(
            self.ui._pinned_incidents[STATION_DULONG.casefold()]["status"], "down"
        )
        events, _active = self.ui._audio.notify_calls[0]
        self.assertEqual(len(events), 1)


class NodeUpRecoveryTests(unittest.TestCase):
    """"Node X is Up." LUÔN là phục hồi của trạm (có log, có âm thanh NODE_UP).

    Cửa sổ dòng lặp là 20 giây: "… is responding again …" rồi "Node … is Up." của
    cùng trạm trong cửa sổ ⇒ câu thứ hai KHÔNG kêu lại (vẫn vào nhật ký).
    """

    UP = f"Node {STATION_DULONG} is Up."

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clock = FakeClock()
        self.ui = make_ui(tmp.name)
        # Đồng hồ tiêm được: cửa sổ lặp tính bằng giây thật của bộ đếm sự cố.
        self.ui._incident_tracker = IncidentTracker(clock=self.clock)

    def _feed(self, message, minute):
        self.ui._process_events(EventFilter.filter_events([
            {"time": f"10/14/2026 6:{minute:02d} AM", "node": message, "message": message},
        ]))

    def test_node_up_without_an_open_incident_still_logs_and_sounds(self):
        self._feed(self.UP, 0)

        self.assertEqual([ev["message"] for ev in self.ui._incidents], [self.UP])
        self.assertEqual(len(self.ui._logger.read_incidents(limit=100)), 1)
        events, _active = self.ui._audio.notify_calls[-1]
        self.assertEqual([(item[0], item[2]) for item in events], [(TYPE_UP, TYPE_UP)])

    def test_responding_again_then_node_up_within_the_window_sounds_once(self):
        self._feed(C, 0)
        self.assertEqual(len(self.ui._audio.notify_calls), 1)

        self.clock.advance(10)
        self._feed(self.UP, 1)

        # Nhật ký có CẢ HAI dòng; dòng thứ hai là dòng LẶP ⇒ không kêu lại.
        self.assertEqual([ev["message"] for ev in self.ui._incidents], [self.UP, C])
        self.assertEqual(len(self.ui._logger.read_incidents(limit=100)), 2)
        self.assertEqual(len(self.ui._audio.notify_calls), 1)

    def test_responding_again_then_node_up_beyond_the_window_sounds_twice(self):
        self._feed(C, 0)

        self.clock.advance(30)
        self._feed(self.UP, 4)

        self.assertEqual(len(self.ui._audio.notify_calls), 2)
        events, _active = self.ui._audio.notify_calls[-1]
        self.assertEqual([(item[0], item[2]) for item in events], [(TYPE_UP, TYPE_UP)])


# ── Trang Events thật 14/10/2026 (xếp CŨ → MỚI), `node` == cả câu `message` ───
ROWS = [
    "110kV-DuLong-SW.spc-scada.com has stopped responding (Request Timed Out)",
    "Group Khanh Hoa is in a Warning state due to member status. 2 members are Down, 11 members are in a Warning state.",
    "Node 110kV-DuLong-SW.spc-scada.com is Down.",
    "Node 110kV-DuLong-SW.spc-scada.com is Down.",
    "110kV-DuLong-SW.spc-scada.com is responding again. Response time is 9 milliseconds.",
    "Node 110kV-DuLong-SW.spc-scada.com is Critical.",
    "Node 110kV-DuLong-SW.spc-scada.com is Critical.",
    "Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak Down",
    "110kV-DuLong-SW.spc-scada.com has stopped responding (Request Timed Out)",
    "ThotNot-SW.spc-scada.com - GigabitEthernet1/0/11 · ***Access port vlan 66*** Down",
    "Node ThotNot-SW.spc-scada.com is Warning.",
    "Node 110kV-DuLong-SW.spc-scada.com is Down.",
    "Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak Up",
    "Node 110kV-DuLong-SW.spc-scada.com is Down.",
    "110kV-DuLong-SW.spc-scada.com is responding again. Response time is 9 milliseconds.",
    "Node 110kV-DuLong-SW.spc-scada.com is Critical.",
    "Node 110kV-DuLong-SW.spc-scada.com is Critical.",
    "Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak Down",
    "Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak Up",
    "ThotNot-SW.spc-scada.com - GigabitEthernet1/0/11 · ***Access port vlan 66*** Up",
    "Node ThotNot-SW.spc-scada.com is Up.",
]

# Số thứ tự các dòng (1-based) bị BỘ LỌC loại — không phải sự cố.
FILTERED_OUT = (2, 6, 7, 11, 16, 17)
# Mọi dòng còn lại đều vào nhật ký và (nếu là dòng MỚI) đều có âm thanh. Dòng 21
# "Node ThotNot-SW.spc-scada.com is Up." LUÔN là phục hồi của trạm.
KEPT = tuple(index for index in range(1, len(ROWS) + 1) if index not in FILTERED_OUT)
AUDIO_LINES = (1, 5, 8, 9, 10, 13, 15, 18, 19, 20, 21)

KEY_DULONG = "110kv-dulong-sw.spc-scada.com"
KEY_BC_PORT = "bc-sw1.spc-scada.com|interface|gigabitethernet1/0/21"
KEY_THOTNOT_PORT = "thotnot-sw.spc-scada.com|interface|gigabitethernet1/0/11"


class SolarWindsEventsPageTests(unittest.TestCase):
    """21 dòng thật (cũ → mới) đi đúng đường: filter_events → _process_events."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ui = make_ui(tmp.name)

    def _raw(self):
        return [
            {"time": f"10/14/2026 {index}:00 AM", "node": line, "message": line}
            for index, line in enumerate(ROWS, start=1)
        ]

    def test_page_filters_rows_2_6_7_11_16_17(self):
        filtered = EventFilter.filter_events(self._raw())
        kept = [index for index in range(1, len(ROWS) + 1) if index not in FILTERED_OUT]
        self.assertEqual([ev["message"] for ev in filtered], [ROWS[i - 1] for i in kept])

    def test_audio_events_and_the_journal_of_the_whole_page(self):
        filtered = EventFilter.filter_events(self._raw())
        kept = [index for index in range(1, len(ROWS) + 1) if index not in FILTERED_OUT]

        # Từng dòng theo đúng thứ tự cũ → mới, để kiểm được trạng thái GIỮA chuỗi.
        for line_no, event in zip(kept, filtered):
            self.ui._process_events([event])
            if line_no in (5, 15):
                self.assertEqual(
                    {key for key in self.ui._active_critical_alerts if key[0] == TYPE_NODE},
                    set(),
                    f"sau dòng {line_no} không còn cảnh báo NODE_DOWN nào đang mở",
                )

        # 1. Nhật ký: đủ 15 dòng, CÓ cả dòng 21.
        journal = [ev["message"] for ev in reversed(self.ui._incidents)]
        self.assertEqual(len(journal), len(KEPT))
        self.assertIn(ROWS[20], journal)
        self.assertEqual(len(self.ui._logger.read_incidents(limit=100)), len(KEPT))
        for line_no in (3, 4, 12, 14, 21):
            self.assertIn(ROWS[line_no - 1], journal)

        # 2. Âm thanh: đúng MỘT lượt gửi cho mỗi dòng MỚI, gộp lại đúng 11 event.
        sent = [event for call in self.ui._audio.notify_calls for event in call[0]]
        self.assertEqual(len(sent), len(AUDIO_LINES))
        self.assertEqual([item[2] for item in sent], [
            TYPE_NODE,          # 1  has stopped responding
            TYPE_UP,            # 5  is responding again
            TYPE_INTERFACE,     # 8  cổng Bc-SW1 down
            TYPE_NODE,          # 9  has stopped responding (lần hai)
            TYPE_INTERFACE,     # 10 cổng ThotNot down
            TYPE_INTERFACE_UP,  # 13 cổng Bc-SW1 up
            TYPE_UP,            # 15 is responding again
            TYPE_INTERFACE,     # 18 cổng Bc-SW1 down
            TYPE_INTERFACE_UP,  # 19 cổng Bc-SW1 up
            TYPE_INTERFACE_UP,  # 20 cổng ThotNot up
            TYPE_UP,            # 21 Node ThotNot-SW is Up. (phục hồi trạm)
        ])
        self.assertEqual([item[0] for item in sent], [
            TYPE_NODE, TYPE_UP, TYPE_INTERFACE, TYPE_NODE, TYPE_INTERFACE,
            TYPE_UP, TYPE_UP, TYPE_INTERFACE, TYPE_UP, TYPE_UP, TYPE_UP,
        ])
        self.assertEqual([EventFilter.target_key({"node": item[1]}) for item in sent], [
            KEY_DULONG, KEY_DULONG, KEY_BC_PORT, KEY_DULONG, KEY_THOTNOT_PORT,
            KEY_BC_PORT, KEY_DULONG, KEY_BC_PORT, KEY_BC_PORT, KEY_THOTNOT_PORT,
            "thotnot-sw.spc-scada.com",
        ])

        # 3. Cuối chuỗi không còn cảnh báo nào đang mở.
        self.assertEqual(self.ui._active_critical_alerts, set())
        self.assertFalse(self.ui._audio.siren_active)

    def test_node_up_sentence_without_an_open_incident_is_still_a_recovery(self):
        """Dòng 21: "Node … is Up." LUÔN là phục hồi — có log, nhật ký và âm thanh
        NODE_UP, dù trạm không có sự cố NODE_DOWN nào đang mở."""
        filtered = EventFilter.filter_events(self._raw())
        only_21 = [ev for ev in filtered if ev["message"] == ROWS[20]]
        self.assertEqual(len(only_21), 1)

        self.ui._process_events(only_21)

        self.assertEqual([ev["message"] for ev in self.ui._incidents], [ROWS[20]])
        self.assertEqual(
            [row["node"] for row in self.ui._logger.read_incidents(limit=100)],
            ["Node ThotNot-SW.spc-scada.com is Up."],
        )
        events, _active = self.ui._audio.notify_calls[-1]
        self.assertEqual([(item[0], item[2]) for item in events], [(TYPE_UP, TYPE_UP)])
        self.assertEqual(self.ui._active_critical_alerts, set())

    def test_node_up_sentence_closes_an_open_node_down_and_sounds(self):
        """Chỉ nhận "Node X is Up." (không có "responding again") vẫn phải đóng sự cố."""
        down = "Node CORE-SW-01 is Down."
        up = "Node CORE-SW-01 is Up."
        self.ui._process_events(EventFilter.filter_events([
            {"time": "10/14/2026 6:00 AM", "node": down, "message": down},
        ]))
        self.assertIn((TYPE_NODE, "core-sw-01"), self.ui._active_critical_alerts)

        self.ui._process_events(EventFilter.filter_events([
            {"time": "10/14/2026 6:02 AM", "node": up, "message": up},
        ]))

        self.assertEqual(self.ui._active_critical_alerts, set())
        self.assertFalse(self.ui._audio.siren_active)
        # Dòng Up VẪN được ghi nhật ký và VẪN có âm thanh phục hồi.
        self.assertEqual(len(self.ui._logger.read_incidents(limit=100)), 2)
        events, _active = self.ui._audio.notify_calls[-1]
        self.assertEqual([(item[0], item[2]) for item in events], [(TYPE_UP, TYPE_UP)])


# ── Event PHỤC HỒI bị bộ lọc của người vận hành loại (scraper gắn cờ) ──────────
KEY_BC_PORT = "bc-sw1.spc-scada.com|interface|gigabitethernet1/0/21"


def filtered_recovery(message: str, event_type=None) -> dict:
    """Event phục hồi mà bộ lọc trạm/từ khoá của người vận hành đã loại."""
    event = event_of(message, event_type)
    event["filtered_out"] = True
    return event


class FilteredOutRecoveryTests(unittest.TestCase):
    """Câu phục hồi bị lọc VẪN phải đóng sự cố đang mở; không có gì để đóng thì bỏ hẳn."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ui = make_ui(tmp.name)

    def _feed(self, *messages):
        self.ui._process_events(EventFilter.filter_events([
            {"time": f"10/14/2026 6:0{index} AM", "node": message, "message": message}
            for index, message in enumerate(messages)
        ]))

    def test_filtered_recovery_closes_the_open_incident_and_a_new_down_sounds_again(self):
        self._feed(E)
        self.assertIn((TYPE_NODE, STATION_DULONG.casefold()), self.ui._active_critical_alerts)
        self.assertEqual(self.ui._pinned_incidents[STATION_DULONG.casefold()]["status"], "down")

        # (a) câu phục hồi bị bộ lọc loại ⇒ đóng cảnh báo, mục ghim phục hồi, có tiếng phục hồi.
        self.ui._process_events([filtered_recovery(C)])

        self.assertEqual(self.ui._active_critical_alerts, set())
        self.assertFalse(self.ui._audio.siren_active)
        self.assertEqual(self.ui._pinned_incidents[STATION_DULONG.casefold()]["status"], "recovered")
        self.assertEqual(
            [ev["message"] for ev in reversed(self.ui._incidents)], [E, C]
        )
        self.assertEqual(
            [row["node"] for row in self.ui._logger.read_incidents(limit=100)],
            [E, C],
        )
        events, _active = self.ui._audio.notify_calls[-1]
        self.assertEqual([(item[0], item[2]) for item in events], [(TYPE_UP, TYPE_UP)])

        # … và một câu Down MỚI của trạm đó lại được gửi cho âm thanh là NODE_DOWN.
        self._feed(E)
        self.assertIn((TYPE_NODE, STATION_DULONG.casefold()), self.ui._active_critical_alerts)
        events, _active = self.ui._audio.notify_calls[-1]
        self.assertEqual([(item[0], item[2]) for item in events], [(TYPE_NODE, TYPE_NODE)])

    def test_filtered_recovery_without_an_open_incident_is_dropped_completely(self):
        # (b) trạm không có sự cố nào đang mở.
        self.ui._process_events([filtered_recovery(
            "Other-SW.spc-scada.com is responding again. Response time is 4 milliseconds."
        )])

        self.assertEqual(self.ui._incidents, [])
        self.assertEqual(self.ui._logger.read_incidents(limit=100), [])
        self.assertEqual(self.ui._audio.notify_calls, [])
        self.assertEqual(self.ui._active_critical_alerts, set())
        self.assertEqual(self.ui._pinned_incidents, {})

    def test_filtered_recovery_of_an_unpinned_port_is_dropped_completely(self):
        self.ui._process_events([filtered_recovery(B)])

        self.assertEqual(self.ui._incidents, [])
        self.assertEqual(self.ui._logger.read_incidents(limit=100), [])
        self.assertEqual(self.ui._audio.notify_calls, [])
        self.assertEqual(self.ui._pinned_incidents, {})

    def test_filtered_recovery_releases_the_pin_of_its_own_port(self):
        # (c) cổng: câu Down không bị lọc, câu Up bị lọc.
        self._feed(D)
        entry = self.ui._pinned_incidents[KEY_BC_PORT]
        self.assertEqual(entry["status"], "down")

        self.ui._process_events([filtered_recovery(B)])

        self.assertEqual(self.ui._pinned_incidents[KEY_BC_PORT]["status"], "recovered")
        self.assertEqual(
            [ev["message"] for ev in reversed(self.ui._incidents)], [D, B]
        )
        events, _active = self.ui._audio.notify_calls[-1]
        self.assertEqual([(item[0], item[2]) for item in events], [(TYPE_UP, TYPE_INTERFACE_UP)])

    def test_filtered_recovery_does_not_touch_another_port_of_the_same_station(self):
        self._feed(
            D,
            "Bc-SW1.spc-scada.com - GigabitEthernet1/0/22 · BC-SW-bak Down",
        )
        self.ui._process_events([filtered_recovery(B)])

        self.assertEqual(self.ui._pinned_incidents[KEY_BC_PORT]["status"], "recovered")
        other = self.ui._pinned_incidents["bc-sw1.spc-scada.com|interface|gigabitethernet1/0/22"]
        self.assertEqual(other["status"], "down")


# ── Một khâu phụ lỗi KHÔNG được làm mất tiếng cảnh báo ──────────────────────
NODE_A = "Node AA-SW.spc-scada.com is Down."
NODE_B = "Node BB-SW.spc-scada.com is Down."
PORT_DOWN = "CC-SW.spc-scada.com - GigabitEthernet1/0/9 · RTU-X Down"
KEY_A = "aa-sw.spc-scada.com"
KEY_B = "bb-sw.spc-scada.com"


def raw_of(*messages):
    return [
        {"time": f"10/14/2026 6:0{index} AM", "node": message, "message": message}
        for index, message in enumerate(messages)
    ]


def boom(*_args, **_kwargs):
    raise RuntimeError("khâu phụ hỏng")


class HalfBrokenLogger:
    """`IncidentLogger` thật, nhưng lần ghi ĐẦU TIÊN ném lỗi (CSV/đĩa hỏng)."""

    def __init__(self, inner, fail_times=1):
        self._inner = inner
        self._remaining = fail_times
        self.calls = 0

    def log_incident(self, event):
        self.calls += 1
        if self._remaining > 0:
            self._remaining -= 1
            raise OSError("không ghi được CSV")
        return self._inner.log_incident(event)

    def read_incidents(self, limit=100):
        return self._inner.read_incidents(limit)


class ProcessEventsFailureTests(unittest.TestCase):
    """Thiếu tiếng cảnh báo là bỏ sót sự cố: lỗi ở khâu phụ vẫn phải có âm thanh."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ui = make_ui(tmp.name)

    def _feed(self, *messages):
        self.ui._process_events(EventFilter.filter_events(raw_of(*messages)))

    def _sent(self):
        return [
            (event[0], event[2])
            for call in self.ui._audio.notify_calls
            for event in call[0]
        ]

    def test_logger_error_on_the_first_event_keeps_every_event_and_both_alerts(self):
        self.ui._logger = HalfBrokenLogger(self.ui._logger)

        self._feed(NODE_A, PORT_DOWN, NODE_B)

        # Cả ba event vẫn tới bộ phát âm thanh, theo đúng thứ tự.
        self.assertEqual(self._sent(), [
            (TYPE_NODE, TYPE_NODE),
            (TYPE_INTERFACE, TYPE_INTERFACE),
            (TYPE_NODE, TYPE_NODE),
        ])
        # Trạng thái cảnh báo của event ghi log LỖI vẫn được cập nhật.
        self.assertIn((TYPE_NODE, KEY_A), self.ui._active_critical_alerts)
        self.assertIn((TYPE_NODE, KEY_B), self.ui._active_critical_alerts)

    def test_add_row_error_still_sends_that_event_to_audio(self):
        real_add_row = self.ui._add_row

        def flaky_add_row(event, rebuild=True):
            if event.get("node") == NODE_A:
                raise RuntimeError("vẽ dòng hỏng")
            return real_add_row(event, rebuild=rebuild)

        self.ui._add_row = flaky_add_row
        self._feed(NODE_A, NODE_B)

        self.assertEqual(self._sent(), [(TYPE_NODE, TYPE_NODE), (TYPE_NODE, TYPE_NODE)])
        self.assertIn((TYPE_NODE, KEY_A), self.ui._active_critical_alerts)

    def test_audio_is_still_sent_when_a_drawing_step_fails(self):
        cases = (
            # khung ghim
            lambda: setattr(self.ui, "_refresh_pinned_view", boom),
            # vẽ lại nhật ký: _add_row báo danh sách vừa bị cắt bớt
            lambda: (
                setattr(self.ui, "_add_row", lambda event, rebuild=True: (True, True)),
                setattr(self.ui, "_rebuild_filtered_view", boom),
            ),
            # thống kê
            lambda: setattr(self.ui, "_refresh_stats", boom),
        )
        for setup in cases:
            with self.subTest(setup=setup):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                self.ui = make_ui(tmp.name)
                setup()

                with self.assertRaises(RuntimeError):
                    self._feed(NODE_A)

                self.assertEqual(self._sent(), [(TYPE_NODE, TYPE_NODE)])

    def test_notify_error_falls_back_to_the_raw_warning_beep(self):
        self.ui._audio.fail_notify = True

        self._feed(NODE_A)

        self.assertEqual(self.ui._audio.notify_calls, [])
        self.assertEqual(self.ui._audio.beep_calls, 1)

    def test_a_broken_element_does_not_swallow_the_other_events(self):
        self.ui._event_queue = queue.Queue()
        self.ui._status_queue = queue.Queue()
        statuses = []
        self.ui._set_status = lambda text, color=None: statuses.append(text)
        self.ui._event_queue.put(
            raw_of(NODE_A)[0:] + ["KHÔNG PHẢI DICT"] + raw_of(NODE_B)
        )

        self.ui._drain_external_callbacks()

        self.assertEqual(statuses, [])
        self.assertEqual(
            [row["node"] for row in self.ui._logger.read_incidents(limit=100)],
            [NODE_A, NODE_B],
        )
        self.assertEqual(self._sent(), [(TYPE_NODE, TYPE_NODE), (TYPE_NODE, TYPE_NODE)])


if __name__ == "__main__":
    unittest.main()