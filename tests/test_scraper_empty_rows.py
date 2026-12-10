"""Trang có vấn đề mà trạng thái vẫn xanh: đọc 0 hàng liên tiếp phải được báo.

Cửa sổ SolarWinds bị thu nhỏ / tab bị đóng / bảng Events đổi cấu trúc ⇒ `_scrape_events`
trả 0 hàng mà KHÔNG lỗi, nên `_poll_once` vẫn coi là thành công và trạng thái vẫn
"🟢 Đã kết nối": người vận hành tưởng đang giám sát trong khi thực tế không đọc được
hàng nào. Quy tắc chốt lại (sau warm-up, chỉ khi trước đó ĐÃ từng đọc được hàng):

  - 3 lượt quét THÀNH CÔNG liên tiếp đọc 0 hàng ⇒
    `🟠 Không đọc được hàng nào từ trang Events — kiểm tra cửa sổ SolarWinds`
    và MỘT dòng `_session_log`; mỗi chuỗi chỉ báo một lần;
  - đọc lại được hàng ⇒ `🟢 Đã kết nối SolarWinds` và MỘT dòng log;
  - không ném lỗi, không dựng lại trình duyệt vì việc này.
"""

import contextlib
import io
import tempfile
import unittest

from scraper import solarwinds_scraper as sw
from scraper.solarwinds_scraper import SolarWindsScraper

# Không để test ghi vào logs/scraper_session.log thật của dự án.
sw.BASE_PATH = tempfile.mkdtemp(prefix="scraper_empty_rows_test_")

EVENTS_URL = "https://sw.example/Orion/NetPerfMon/Events.aspx"

EMPTY_ALERT = "🟠 Không đọc được hàng nào từ trang Events — kiểm tra cửa sổ SolarWinds"
ALERT_LOG = "Không đọc được hàng nào từ trang Events"
RECOVER_LOG = "Đọc lại được hàng từ trang Events"

NODE = "CaiBe-SW.spc-scada.com"


def row(stamp: str, message: str = None) -> dict:
    return {"time": stamp, "node": NODE, "message": message or f"Node {NODE} is Down."}


class FakeEventsPage:
    """Trang giả: đổi `rows` giữa các lượt để mô phỏng bảng Events không đọc được nữa."""

    def __init__(self, rows=None, url=EVENTS_URL):
        self._url = url
        self.rows = list(rows or [])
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


class EmptyRowStatusTests(unittest.TestCase):
    def setUp(self):
        self.scraper = SolarWindsScraper()
        self.statuses = []
        self.logged = []
        self.scraper.on_status_change = self.statuses.append
        self.scraper._session_log = self.logged.append   # không ghi file thật
        self.page = FakeEventsPage()

    def poll(self, rows) -> list:
        self.page.rows = list(rows)
        with contextlib.redirect_stdout(io.StringIO()):
            return self.scraper._poll_once(self.page, EVENTS_URL)

    @property
    def alert_logs(self) -> list:
        return [m for m in self.logged if ALERT_LOG in m]

    @property
    def recover_logs(self) -> list:
        return [m for m in self.logged if RECOVER_LOG in m]

    def test_three_empty_successful_rounds_alert_once_and_rows_again_recover(self):
        # Lượt đầu: warm-up đọc được hàng ⇒ đã từng đọc được hàng.
        self.assertEqual(self.poll([row("10/13/2026 5:00 PM")]), [])
        self.assertFalse(self.scraper._is_first_poll)

        # Hai lượt 0 hàng: chưa đủ 3 lượt nên CHƯA báo.
        for _ in range(2):
            self.assertEqual(self.poll([]), [])
        self.assertNotIn(EMPTY_ALERT, self.statuses)
        self.assertEqual(self.alert_logs, [])

        # Lượt 0 hàng thứ ba: báo 🟠 đúng một lần + một dòng log.
        self.assertEqual(self.poll([]), [])
        self.assertEqual(self.statuses.count(EMPTY_ALERT), 1)
        self.assertEqual(len(self.alert_logs), 1)

        # Vẫn 0 hàng ở lượt sau: KHÔNG báo lại (mỗi chuỗi một lần).
        self.assertEqual(self.poll([]), [])
        self.assertEqual(self.statuses.count(EMPTY_ALERT), 1)
        self.assertEqual(len(self.alert_logs), 1)

        # Đọc lại được hàng: trạng thái 🟢 và một dòng log. Mốc 5:06 PM (không phải
        # 5:05) để hàng còn là sự cố MỚI: quy tắc gộp bản trùng NODE_DOWN của scraper
        # (task-33) gộp lần Down thứ hai cùng node trong vòng 5 phút khi chưa có Up.
        batch = self.poll([row("10/13/2026 5:06 PM")])
        self.assertEqual(len(batch), 1)
        self.assertEqual(self.statuses[-1], "🟢 Đã kết nối SolarWinds")
        self.assertEqual(len(self.recover_logs), 1)

        # Không phải lỗi: không đếm lượt lỗi, không có gì để dựng lại trình duyệt.
        self.assertEqual(self.scraper._poll_failures, 0)
        self.assertIsNone(self.scraper._browser_tmpdir)

    def test_alert_is_logged_again_only_after_rows_come_back(self):
        """Chuỗi 0 hàng thứ hai (sau khi đã đọc lại được) phải được báo lại."""
        self.poll([row("10/13/2026 5:00 PM")])
        for _ in range(3):
            self.poll([])
        self.assertEqual(len(self.alert_logs), 1)

        self.poll([row("10/13/2026 5:10 PM")])          # đọc lại được hàng ⇒ 🟢
        for _ in range(3):
            self.poll([])

        self.assertEqual(self.statuses.count(EMPTY_ALERT), 2)
        self.assertEqual(len(self.alert_logs), 2)
        self.assertEqual(len(self.recover_logs), 1)

    def test_empty_scans_before_any_row_are_not_reported(self):
        """Chưa từng đọc được hàng (trang vốn trống): không phải sự cố mới."""
        for _ in range(4):
            self.assertEqual(self.poll([]), [])

        self.assertNotIn(EMPTY_ALERT, self.statuses)
        self.assertEqual(self.alert_logs, [])


if __name__ == "__main__":
    unittest.main()
