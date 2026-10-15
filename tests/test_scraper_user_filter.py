"""Bộ lọc của NGƯỜI VẬN HÀNH không được nuốt câu PHỤC HỒI.

Chuỗi log sự cố 13/10/2026: người vận hành đặt bộ lọc trạm/từ khoá trong app, và từ
15:59 KHÔNG có câu "… is responding again …" nào được ghi; sự cố NODE_DOWN của
`110kV-DuLong-SW` mở từ 02:43 không hề được đóng tới 05:50 dù trạm đã lên lại nhiều
lần. Nguyên nhân: `_scrape_events` bỏ MỌI hàng bị danh sách chặn trạm / danh sách ưu
tiên / từ khoá chặn loại, kể cả hàng mà `classify` đã xác định là PHỤC HỒI.

Quy tắc chốt lại: hàng bị lọc mà `EventFilter.is_recovery_type` ⇒ GIỮ LẠI với
`event_type` và `filtered_out = True` (tầng giao diện chỉ dùng nhóm này để ĐÓNG sự cố
đang mở). Hàng sự cố (Down) bị lọc vẫn bỏ như cũ.

Kèm theo: `_poll_once` phải nói được lúc nào hết chuỗi lỗi — log hiện chỉ có dòng lỗi.
"""

import contextlib
import io
import tempfile
import unittest

from filters.event_filter import EventFilter
from scraper import solarwinds_scraper as sw
from scraper.solarwinds_scraper import SolarWindsScraper

# Không để test ghi vào logs/scraper_session.log thật của dự án.
sw.BASE_PATH = tempfile.mkdtemp(prefix="scraper_user_filter_test_")

EVENTS_URL = "https://sw.example/Orion/NetPerfMon/Events.aspx"

KEPT_RECOVERY_LOG = "phục hồi bị lọc giữ lại"

DU_LONG_DOWN = "Node 110kV-DuLong-SW.spc-scada.com is Down."
DU_LONG_RECOVERY = ("110kV-DuLong-SW.spc-scada.com is responding again. "
                    "Response time is 9 milliseconds.")
DU_LONG_TIMEOUT = "110kV-DuLong-SW.spc-scada.com has stopped responding (Request Timed Out)"
PORT_DOWN = ("Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak Down")


def row(stamp: str, node: str, message: str) -> dict:
    return {"time": stamp, "node": node, "message": message}


class FakeEventsPage:
    """Trang giả cho `_scrape_events`: đủ url/reload/goto/evaluate/frames/main_frame.

    `evaluate` phục vụ hai việc: dò trang login (script có chữ "password") và đọc
    bảng sự kiện (JS quét hàng) — cùng cách các test hiện có dựng page giả.
    """

    def __init__(self, rows, url=EVENTS_URL):
        self._url = url
        self.rows = list(rows)
        self.frames = []
        self.main_frame = None
        self.reloads = 0
        self.gotos = 0

    @property
    def url(self):
        return self._url

    @url.setter
    def url(self, value):
        self._url = value

    def reload(self, **kwargs):
        self.reloads += 1

    def goto(self, url, **kwargs):
        self.gotos += 1
        self._url = url

    def evaluate(self, script):
        if "password" in script:
            return False
        return list(self.rows)


class UserFilterKeepsRecoveryTests(unittest.TestCase):
    def setUp(self):
        self._saved = (EventFilter.node_blacklist,
                       EventFilter.node_whitelist,
                       EventFilter.keyword_blacklist)
        EventFilter.node_blacklist = set()
        EventFilter.node_whitelist = set()
        EventFilter.keyword_blacklist = set()

    def tearDown(self):
        (EventFilter.node_blacklist,
         EventFilter.node_whitelist,
         EventFilter.keyword_blacklist) = self._saved

    @staticmethod
    def scrape(rows):
        """Quét trang giả, trả về (events giữ lại, stdout của dòng tóm tắt Poll)."""
        scraper = SolarWindsScraper()
        page = FakeEventsPage(rows)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            events = scraper._scrape_events(page, EVENTS_URL)
        return events, out.getvalue()

    def test_recovery_survives_node_whitelist(self):
        EventFilter.node_whitelist = {"Node"}

        events, poll_line = self.scrape([
            row("10/13/2026 2:43 AM", "Node 110kV-DuLong-SW.spc-scada.com", DU_LONG_DOWN),
            row("10/13/2026 5:50 AM", "110kV-DuLong-SW.spc-scada.com", DU_LONG_RECOVERY),
            row("10/13/2026 4:20 AM", "Bc-SW1.spc-scada.com", PORT_DOWN),
        ])

        messages = [ev["message"] for ev in events]
        self.assertEqual(messages, [DU_LONG_DOWN, DU_LONG_RECOVERY])   # hàng cổng Down bị bỏ
        self.assertFalse(events[0].get("filtered_out"))
        self.assertEqual(events[0]["event_type"], "NODE_DOWN")
        self.assertTrue(events[1]["filtered_out"])
        self.assertTrue(EventFilter.is_recovery_type(events[1]["event_type"]))
        self.assertIn(KEPT_RECOVERY_LOG, poll_line)
        self.assertIn("| 1 " + KEPT_RECOVERY_LOG, poll_line)

    def test_recovery_survives_keyword_blacklist(self):
        EventFilter.keyword_blacklist = {"responding"}

        events, poll_line = self.scrape([
            row("10/13/2026 2:43 AM", "110kV-DuLong-SW.spc-scada.com", DU_LONG_DOWN),
            row("10/13/2026 5:50 AM", "110kV-DuLong-SW.spc-scada.com", DU_LONG_RECOVERY),
            row("10/13/2026 2:44 AM", "110kV-DuLong-SW.spc-scada.com", DU_LONG_TIMEOUT),
        ])

        self.assertEqual([ev["message"] for ev in events], [DU_LONG_DOWN, DU_LONG_RECOVERY])
        self.assertFalse(events[0].get("filtered_out"))
        self.assertTrue(events[1]["filtered_out"])
        self.assertTrue(EventFilter.is_recovery_type(events[1]["event_type"]))
        self.assertIn("| 1 " + KEPT_RECOVERY_LOG, poll_line)

    def test_filtered_incident_rows_are_dropped_as_before(self):
        EventFilter.node_blacklist = {"110kV-DuLong-SW"}

        events, poll_line = self.scrape([
            row("10/13/2026 2:43 AM", "110kV-DuLong-SW.spc-scada.com", DU_LONG_DOWN),
        ])

        self.assertEqual(events, [])
        self.assertIn("| 0 " + KEPT_RECOVERY_LOG, poll_line)

    def test_kept_recovery_events_reach_the_ui_batch(self):
        """Event phục hồi bị lọc vẫn đi qua `_poll_once` để UI đóng sự cố đang mở."""
        EventFilter.node_whitelist = {"Node"}
        emitted = []
        scraper = SolarWindsScraper(on_events=emitted.extend)
        scraper._is_first_poll = False          # bỏ warm-up, đi thẳng vào phát batch
        page = FakeEventsPage([
            row("10/13/2026 2:43 AM", "Node 110kV-DuLong-SW.spc-scada.com", DU_LONG_DOWN),
            row("10/13/2026 5:50 AM", "110kV-DuLong-SW.spc-scada.com", DU_LONG_RECOVERY),
        ])

        with contextlib.redirect_stdout(io.StringIO()):
            batch = scraper._poll_once(page, EVENTS_URL)

        self.assertEqual([ev["message"] for ev in batch], [DU_LONG_DOWN, DU_LONG_RECOVERY])
        self.assertFalse(batch[0].get("filtered_out"))
        self.assertTrue(batch[1]["filtered_out"])
        self.assertTrue(EventFilter.is_recovery_type(batch[1]["event_type"]))
        self.assertEqual(emitted, batch)


class RescanAfterFailuresTests(unittest.TestCase):
    def test_successful_scan_after_failure_streak_is_logged(self):
        scraper = SolarWindsScraper()
        logged = []
        scraper._session_log = logged.append

        def failing(page, events_url):
            raise TimeoutError("Timeout 30000ms exceeded")

        scraper._scrape_events = failing
        scraper._poll_once(None, EVENTS_URL)
        scraper._poll_once(None, EVENTS_URL)
        self.assertEqual(scraper._poll_failures, 2)

        scraper._scrape_events = lambda page, events_url: []
        scraper._poll_once(None, EVENTS_URL)
        scraper._poll_once(None, EVENTS_URL)      # lượt thành công kế tiếp: không log lại

        self.assertEqual(
            [m for m in logged if m.startswith("Quét lại bình thường")],
            ["Quét lại bình thường sau 2 lượt lỗi"],
        )
        self.assertEqual(scraper._poll_failures, 0)


if __name__ == "__main__":
    unittest.main()
