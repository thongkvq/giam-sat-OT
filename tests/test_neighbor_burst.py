"""LOẠT dòng láng giềng = NODE DOWN.

Dữ liệu thật (ba dòng liền nhau trên trang Events của SolarWinds, chỗ địa chỉ
neighbor để trống):

    The neighbor  on Node BCC01.evnspc.com.vn went down.
    The neighbor  on Node BCC02.evnspc.com.vn went down.
    The neighbor  on Node TC2-CMU-Router2.spc-scada.com went down.

Theo người vận hành: khi một node rớt, mạng chuyển kênh tín hiệu và sinh ra CẢ MỘT
LOẠT dòng như trên (mỗi dòng một trạm) ⇒ từ 2 dòng trở lên trong cửa sổ 120 giây là
MỘT cảnh báo NODE_DOWN cho cả loạt. Một dòng lẻ vẫn là sự cố mức cổng (3 tiếng,
"NEIGHBOR x1") như trước.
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
)
from filters.incident_tracker import IncidentTracker  # noqa: E402
from storage.incident_logger import IncidentLogger  # noqa: E402
from ui_dashboard import (  # noqa: E402
    UIScadaMonitor,
    _FILTER_ALL,
    _NEIGHBOR_BURST_COUNT,
    _NEIGHBOR_BURST_WINDOW_SECONDS,
)

# ── Ba dòng thật (mỗi dòng một trạm) ──────────────────────────────────────────
N1 = "The neighbor  on Node BCC01.evnspc.com.vn went down."
N2 = "The neighbor  on Node BCC02.evnspc.com.vn went down."
N3 = "The neighbor  on Node TC2-CMU-Router2.spc-scada.com went down."
NEIGHBOR_UP = "The neighbor  on Node BCC01.evnspc.com.vn came up."

BCC01 = "BCC01.evnspc.com.vn"
BCC02 = "BCC02.evnspc.com.vn"
TC2 = "TC2-CMU-Router2.spc-scada.com"
BURST_MESSAGE = f"NEIGHBOR x3: {BCC01}, {BCC02}, {TC2}"


class FakeClock:
    def __init__(self, start=0.0):
        self.value = float(start)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += float(seconds)


class FakeAudio:
    def __init__(self):
        self.notify_calls = []      # (events, active)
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


def make_ui(tmpdir, clock):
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
    # Đồng hồ tiêm được cho LOẠT láng giềng và cho bộ đếm dòng lặp.
    ui._neighbor_clock = clock
    ui._incident_tracker = IncidentTracker(clock=clock)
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


def events_of(*messages, minute=0):
    """Lượt event như `filter_events` trả về (node == cả câu, đúng SolarWinds thật)."""
    raw = [
        {"time": f"10/13/2026 9:{minute + index:02d} AM", "node": message, "message": message}
        for index, message in enumerate(messages)
    ]
    filtered = EventFilter.filter_events(raw)
    assert len(filtered) == len(messages), f"event bị lọc mất: {raw!r}"
    return filtered


def sent_events(ui):
    return [item for call in ui._audio.notify_calls for item in call[0]]


class NeighborBurstTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clock = FakeClock()
        self.ui = make_ui(tmp.name, self.clock)

    # ── Hằng số theo quyết định của người vận hành ───────────────────────────
    def test_burst_threshold_and_window(self):
        self.assertEqual(_NEIGHBOR_BURST_COUNT, 2)
        self.assertEqual(_NEIGHBOR_BURST_WINDOW_SECONDS, 120)

    # ── (a) Một dòng lẻ vẫn là sự cố mức cổng ────────────────────────────────
    def test_a_single_neighbor_line_is_still_an_interface_incident(self):
        self.ui._process_events(events_of(N1))

        self.assertEqual([(item[0], item[2]) for item in sent_events(self.ui)],
                         [(TYPE_INTERFACE, TYPE_INTERFACE)])
        self.assertEqual(self.ui._active_critical_alerts, set())
        self.assertFalse(self.ui._audio.siren_active)
        self.assertEqual(len(self.ui._logger.read_incidents(limit=100)), 1)

    # ── (b) Ba dòng thật trong CÙNG một lượt = MỘT cảnh báo NODE DOWN ────────
    def test_three_lines_in_one_turn_open_one_node_down_alarm(self):
        self.ui._process_events(events_of(N1, N2, N3, minute=0))

        # Đúng MỘT lần gửi âm thanh, đúng MỘT event NODE_DOWN (còi hú).
        self.assertEqual(len(self.ui._audio.notify_calls), 1)
        self.assertEqual([(item[0], item[2]) for item in sent_events(self.ui)],
                         [(TYPE_NODE, TYPE_NODE)])
        self.assertTrue(self.ui._audio.siren_active)

        # Đúng MỘT khoá cảnh báo, đặt theo TRẠM ĐẦU TIÊN của loạt.
        self.assertEqual(self.ui._active_critical_alerts, {(TYPE_NODE, BCC01.casefold())})

        # Log CSV là NODE_DOWN; nhật ký nói rõ đây là loạt kèm số dòng + tên trạm.
        rows = self.ui._logger.read_incidents(limit=100)
        self.assertEqual([row["event_type"] for row in rows], [TYPE_NODE])
        self.assertEqual(len(self.ui._incidents), 1)
        burst_row = self.ui._incidents[0]
        self.assertEqual(burst_row["message"], BURST_MESSAGE)
        self.assertEqual(burst_row["display_target"], "NEIGHBOR x3")

    # ── (c) Cộng dồn trong cửa sổ 120 giây → mở cảnh báo ở dòng thứ hai ──────
    def test_second_line_within_the_window_opens_the_node_down_alarm(self):
        self.ui._process_events(events_of(N1))
        self.assertEqual(self.ui._active_critical_alerts, set())

        self.clock.advance(60)
        self.ui._process_events(events_of(N2, minute=1))

        self.assertEqual(self.ui._active_critical_alerts, {(TYPE_NODE, BCC01.casefold())})
        self.assertEqual([(item[0], item[2]) for item in sent_events(self.ui)],
                         [(TYPE_INTERFACE, TYPE_INTERFACE), (TYPE_NODE, TYPE_NODE)])
        self.assertEqual(
            self.ui._logger.read_incidents(limit=100)[-1]["event_type"], TYPE_NODE
        )

        # Dòng thứ ba khi loạt còn mở: chỉ cập nhật số đếm / danh sách trạm.
        self.clock.advance(30)
        self.ui._process_events(events_of(N3, minute=2))

        self.assertEqual(len(self.ui._audio.notify_calls), 2)
        self.assertEqual(self.ui._active_critical_alerts, {(TYPE_NODE, BCC01.casefold())})
        self.assertEqual(self.ui._incidents[0]["message"], BURST_MESSAGE)
        self.assertEqual(self.ui._incidents[0]["display_target"], "NEIGHBOR x3")
        self.assertEqual(len(self.ui._incidents), 2, "không mở thêm dòng cho loạt")

    # ── (d) Hai dòng cách nhau QUÁ cửa sổ = hai sự cố cổng, không NODE DOWN ──
    def test_two_lines_beyond_the_window_stay_port_incidents(self):
        self.ui._process_events(events_of(N1))

        self.clock.advance(130)
        self.ui._process_events(events_of(N2, minute=3))

        self.assertEqual([(item[0], item[2]) for item in sent_events(self.ui)],
                         [(TYPE_INTERFACE, TYPE_INTERFACE), (TYPE_INTERFACE, TYPE_INTERFACE)])
        self.assertEqual(self.ui._active_critical_alerts, set())
        self.assertFalse(self.ui._audio.siren_active)

    # ── (e) Loạt sau (đã hết cửa sổ) là cảnh báo MỚI ─────────────────────────
    def test_a_new_burst_after_the_window_sounds_again(self):
        self.ui._process_events(events_of(N1, N2))
        self.assertEqual(len(self.ui._audio.notify_calls), 1)

        self.clock.advance(130)
        self.ui._process_events(events_of(N1, N2, minute=4))

        self.assertEqual(len(self.ui._audio.notify_calls), 2)
        self.assertEqual([(item[0], item[2]) for item in self.ui._audio.notify_calls[-1][0]],
                         [(TYPE_NODE, TYPE_NODE)])

    # ── Cảnh báo của loạt do người trực ACK / xoá mà đóng ────────────────────
    def test_the_burst_alarm_is_closed_by_the_operator_ack(self):
        self.ui._process_events(events_of(N1, N2, N3))
        burst_row = self.ui._incidents[0]

        # `_ack_event` gỡ cảnh báo bằng ĐÚNG khoá (loại, node) của dòng nhật ký.
        self.assertIn(self.ui._alarm_key(burst_row["event_type"], burst_row["node"]),
                      self.ui._active_critical_alerts)

        # Láng giềng lên lại KHÔNG phải câu phục hồi: bị bỏ qua, loạt vẫn đang kêu.
        self.assertEqual(EventFilter.filter_events(
            [{"time": "10/13/2026 9:10 AM", "node": NEIGHBOR_UP, "message": NEIGHBOR_UP}]
        ), [])
        self.assertEqual(self.ui._active_critical_alerts, {(TYPE_NODE, BCC01.casefold())})


if __name__ == "__main__":
    unittest.main()
