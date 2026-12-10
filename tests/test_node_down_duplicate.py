"""tests/test_node_down_duplicate.py — NODE_DOWN bị báo HAI lần cho MỘT lần rớt.

Dữ liệu thật (ảnh nhật ký sự cố bản 2.1, 12/10/2026): trang Events in LẠI cùng một
câu `Node <trạm> is Down.` với phút lệch 1 (1:29 và 1:30), không có câu Up ở giữa:

    12/10/2026 1:29  HamKiem-SW.spc-cada.com  NODE DOWN  Node … is Down.
    12/10/2026 1:30  HamKiem-SW.spc-cada.com  NODE DOWN  Node … is Down.
    12/10/2026 1:32  HamKiem-SW.spc-cada.com  NODE UP    … is responding again.

Dấu vân tay `_event_fingerprint` có chứa NGUYÊN chuỗi giờ nên bản in lại thành event
MỚI; từ task-31 hai quy tắc chống phát lại chỉ áp cho câu PHỤC HỒI, nên câu Down in
lại đi thẳng tới giao diện: hai hàng nhật ký, hai lần chuông, bộ đếm tăng hai.

Quy tắc nghiệp vụ: **một node đang Down không thể Down lại khi chưa có Up**. Test đi
qua đúng pipeline của `_handle_scrape_result` (warm-up → `_enqueue_new_events` →
`_take_pending_events`), và một test đi tiếp tới `UIScadaMonitor._process_events` để
chứng minh nhật ký / âm thanh / bộ đếm chỉ tăng MỘT lần.
"""

import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta

def _ensure_gui_modules():
    """Máy chạy test không có tkinter/customtkinter: cắm stub tối thiểu để import
    được ui_dashboard (chỉ dùng lớp UIScadaMonitor, không vẽ gì)."""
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

from filters.event_filter import EventFilter  # noqa: E402
from filters.incident_tracker import IncidentTracker  # noqa: E402
from scraper import solarwinds_scraper as sw  # noqa: E402
from scraper.solarwinds_scraper import SolarWindsScraper  # noqa: E402
from storage.incident_logger import IncidentLogger  # noqa: E402
from ui_dashboard import UIScadaMonitor, _FILTER_ALL  # noqa: E402

# Không để test ghi vào logs/scraper_session.log thật của dự án.
sw.BASE_PATH = tempfile.mkdtemp(prefix="node_down_duplicate_test_")

DUPLICATE_LOG_PREFIX = "Gộp bản trùng NODE_DOWN của node đang Down (chưa có Up):"

NODE = "HamKiem-SW.spc-scada.com"
OTHER = "Other-SW.spc-scada.com"
SW1 = "Bc-SW1.spc-scada.com"

def iso(when: datetime) -> str:
    """Mốc giờ KHÔNG mơ hồ (ISO) — loại nhiễu ngày/tháng khỏi kịch bản."""
    return when.strftime("%Y-%m-%d %H:%M:%S")

def node_row(node: str, stamp: str, state: str = "Down") -> dict:
    message = f"Node {node} is {state}."
    return {
        "time": stamp,
        "node": node,
        "message": message,
        "event_type": EventFilter.classify(message),
    }

def timeout_row(node: str, stamp: str) -> dict:
    message = f"{node} has stopped responding (Request Timed Out)"
    return {
        "time": stamp,
        "node": node,
        "message": message,
        "event_type": EventFilter.classify(message),
    }

def interface_row(stamp: str, message: str) -> dict:
    return {
        "time": stamp,
        "node": message.rsplit(" ", 1)[0],
        "message": message,
        "event_type": EventFilter.classify(message),
    }

class Harness:
    """Chạy scraper THẬT qua đúng pipeline của `_handle_scrape_result`."""

    def __init__(self):
        self.emitted = []
        self.logged = []
        self.scraper = SolarWindsScraper(on_events=self.emitted.extend)
        real_log = self.scraper._session_log

        def spy(message):
            self.logged.append(message)
            real_log(message)

        self.scraper._session_log = spy

    def poll(self, rows: list) -> list:
        self.scraper._last_row_count = len(rows)
        return self.scraper._handle_scrape_result(list(rows))

    def times(self) -> list:
        return [ev["time"] for ev in self.emitted]

    @property
    def duplicate_skips(self) -> list:
        return [m for m in self.logged if m.startswith(DUPLICATE_LOG_PREFIX)]

class FakeClock:
    def __init__(self, start: float = 0.0):
        self.value = float(start)

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float):
        self.value += float(seconds)

class _PinEnabled:
    def get(self):
        return True

class FakeAudio:
    def __init__(self):
        self.notify_calls = []

    def is_muted(self, event_type):
        return False

    def notify(self, events, active):
        self.notify_calls.append((list(events), set(active)))

    def beep_warning(self, event_type=None):
        pass

    def sync_active(self, active):
        pass

    def adopt_silenced(self, active):
        pass

    def kill_switch(self):
        pass

    def _log(self, message):
        pass

def make_ui(tmpdir, clock):
    """Giao diện thật (không vẽ): đủ thuộc tính cho `_process_events`."""
    ui = object.__new__(UIScadaMonitor)
    ui._pinned_incidents = {}
    ui._pinned_remove_jobs = {}
    ui._pin_active_var = _PinEnabled()
    ui._pinned_refresh_suspended = False
    ui._active_critical_alerts = set()
    ui._audio = FakeAudio()
    ui._siren_active = False
    ui._incidents = []
    ui._display_filter = _FILTER_ALL
    ui._incident_tracker = IncidentTracker(repeat_window_seconds=20, clock=clock)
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

class ReprintedNodeDownIsFoldedTests(unittest.TestCase):
    """TÁI HIỆN: NODE_DOWN in lại lệch 1 phút, KHÔNG có Up ở giữa."""

    def setUp(self):
        self.now = datetime.now()
        self.base = self.now - timedelta(minutes=45)
        self.h = Harness()
        # Warm-up: trang đã có hàng cũ, chưa có gì để phát.
        self.assertEqual(self.h.poll([node_row(OTHER, iso(self.base), "Up")]), [])

    def test_second_down_one_minute_later_is_folded(self):
        first = iso(self.base + timedelta(minutes=1))
        second = iso(self.base + timedelta(minutes=2))

        self.assertEqual([ev["time"] for ev in self.h.poll([node_row(NODE, first)])], [first])

        # 1:30 — trang in lại CÙNG câu của CÙNG node (chưa có Up): KHÔNG phát.
        batch = self.h.poll([node_row(NODE, first), node_row(NODE, second)])

        self.assertEqual(batch, [], "NODE_DOWN in lại lệch 1 phút vẫn bị phát thành event mới")
        self.assertEqual(self.h.times(), [first])
        self.assertEqual(len(self.h.scraper._pending_events), 0)
        # Đúng MỘT dòng chẩn đoán, và lượt quét sau không sinh thêm dòng nào.
        self.assertEqual(len(self.h.duplicate_skips), 1, self.h.duplicate_skips)
        self.assertIn(second, self.h.duplicate_skips[0])
        self.assertEqual(self.h.poll([node_row(NODE, first), node_row(NODE, second)]), [])
        self.assertEqual(len(self.h.duplicate_skips), 1, self.h.duplicate_skips)

    def test_timeout_row_then_is_down_row_is_the_same_incident(self):
        """Một lần rớt sinh HAI câu ("stopped responding" rồi "is Down"): một sự cố."""
        first = iso(self.base + timedelta(minutes=1))
        second = iso(self.base + timedelta(minutes=2))

        self.assertEqual(len(self.h.poll([timeout_row(NODE, first)])), 1)

        batch = self.h.poll([timeout_row(NODE, first), node_row(NODE, second)])

        self.assertEqual(batch, [])
        self.assertEqual(len(self.h.duplicate_skips), 1, self.h.duplicate_skips)

    def test_reprinted_down_does_not_log_or_alarm_twice_in_the_ui(self):
        """Đi tiếp tới giao diện: một hàng nhật ký, một lần chuông, bộ đếm không đổi."""
        clock = FakeClock()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ui = make_ui(tmp.name, clock)

        first = self.base + timedelta(minutes=1)
        second = self.base + timedelta(minutes=2)
        recovered = self.base + timedelta(minutes=3)

        ui._process_events(self.h.poll([node_row(NODE, iso(first))]))
        ui._process_events(self.h.poll([node_row(NODE, iso(first)), node_row(NODE, iso(second))]))
        # Lượt quét sau: câu Up thật của node ⇒ cảnh báo đóng bình thường.
        ui._process_events(self.h.poll([node_row(NODE, iso(recovered), "Up")]))

        down_rows = [ev for ev in ui._incidents if ev.get("event_type") == "NODE_DOWN"]
        self.assertEqual(len(down_rows), 1, [ev.get("time") for ev in ui._incidents])
        self.assertEqual(len(ui._audio.notify_calls), 2,
                         "Down + Up phải báo đúng hai lượt, không phải ba")
        self.assertNotIn(("NODE_DOWN", NODE), ui._active_critical_alerts)

class RealReDropIsStillReportedTests(unittest.TestCase):
    """KHÔNG được làm sống lại lỗi "lần rớt LẠI thật bị nuốt mất âm báo"."""

    def setUp(self):
        self.base = datetime.now() - timedelta(minutes=45)
        self.h = Harness()
        self.assertEqual(self.h.poll([node_row(OTHER, iso(self.base), "Up")]), [])

    def test_down_after_an_up_is_always_reported_however_soon(self):
        first = self.base + timedelta(minutes=1)
        recovered = self.base + timedelta(minutes=2)
        again = self.base + timedelta(minutes=3)

        self.assertEqual(len(self.h.poll([node_row(NODE, iso(first))])), 1)
        self.assertEqual(len(self.h.poll([node_row(NODE, iso(recovered), "Up")])), 1)

        batch = self.h.poll([node_row(NODE, iso(again))])

        self.assertEqual([ev["time"] for ev in batch], [iso(again)],
                         "rớt LẠI sau khi có Up phải luôn được báo")
        self.assertEqual(self.h.duplicate_skips, [])

    def test_down_more_than_five_minutes_later_without_up_is_a_new_incident(self):
        first = self.base + timedelta(minutes=1)
        late = self.base + timedelta(minutes=7)

        self.assertEqual(len(self.h.poll([node_row(NODE, iso(first))])), 1)

        batch = self.h.poll([node_row(NODE, iso(late))])

        self.assertEqual([ev["time"] for ev in batch], [iso(late)],
                         "quá 5 phút chưa thấy Up ⇒ vẫn là sự cố MỚI")
        self.assertEqual(self.h.duplicate_skips, [])

    def test_two_different_nodes_down_one_minute_apart_are_both_reported(self):
        first = self.base + timedelta(minutes=1)
        second = self.base + timedelta(minutes=2)

        self.assertEqual(len(self.h.poll([node_row(NODE, iso(first))])), 1)
        batch = self.h.poll([node_row(NODE, iso(first)),
                             node_row(OTHER, iso(second))])

        self.assertEqual([ev["time"] for ev in batch], [iso(second)])
        self.assertEqual(self.h.duplicate_skips, [])

class InterfaceDownIsNotAffectedTests(unittest.TestCase):
    """KHÔNG áp quy tắc cho INTERFACE_DOWN.

    Chưa có bằng chứng (log phiên / `logs/scada_incidents.csv` / fixture) rằng SolarWinds
    in lại hàng sự cố CỔNG lệch phút, và "Down của một cổng" không nói gì về trạng thái
    node. Giữ nguyên hành vi cũ: hai hàng cổng là hai event — ghi lại để nếu sau này có
    bằng chứng thì mở rộng theo khoá node+cổng (Up của ĐÚNG cổng đó mới mở khoá).
    """

    def test_two_interface_down_rows_one_minute_apart_are_both_reported(self):
        base = datetime.now() - timedelta(minutes=45)
        h = Harness()
        self.assertEqual(h.poll([node_row(OTHER, iso(base), "Up")]), [])

        message = f"{SW1} - GigabitEthernet1/0/21 · BC-SW-bak Down"
        first = iso(base + timedelta(minutes=1))
        second = iso(base + timedelta(minutes=2))

        self.assertEqual([ev["time"] for ev in h.poll([interface_row(first, message)])], [first])
        batch = h.poll([interface_row(first, message), interface_row(second, message)])

        self.assertEqual([ev["time"] for ev in batch], [second])
        self.assertEqual(h.duplicate_skips, [])

class NodeDownStateLifecycleTests(unittest.TestCase):
    def test_start_clears_the_node_down_state(self):
        """Trạng thái "node đang Down" thuộc PHIÊN: mở phiên mới phải xét lại từ đầu."""
        from unittest import mock

        scraper = SolarWindsScraper()
        scraper._node_down_since[NODE] = datetime(2026, 10, 12, 1, 29)
        scraper._run_loop = lambda: None                # không mở phiên Playwright thật

        with mock.patch.object(sw, "_playwright_available", True):
            self.assertTrue(scraper.start())

        self.assertEqual(scraper._node_down_since, {})

if __name__ == "__main__":
    unittest.main()
