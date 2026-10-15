"""Câu KHÔNG nhận diện được phải được ghi lại, mỗi DẠNG câu một lần mỗi phiên.

`_scrape_events` bỏ mọi hàng mà `EventFilter.classify` trả None mà không để lại dấu
vết, nên không ai biết dạng câu sự cố nào đang bị sót (ví dụ câu
"X is responding slowly 9 milliseconds."). Quy tắc chốt lại:

  - ghi vào `logs/unclassified_events.log`, cùng thư mục và cùng kiểu xoay vòng 1 MB
    như `scraper_session.log`;
  - mỗi dòng: `[<giờ máy>] <giờ trên trang> | <cả câu, đã gộp khoảng trắng>`;
  - khoá chống trùng = câu đã thay mọi cụm chữ số bằng `#`, nên "9 milliseconds" và
    "12 milliseconds" chỉ sinh MỘT dòng;
  - hàng đã nhận diện được, và hàng bị bộ lọc của người vận hành loại, KHÔNG ghi gì.
"""

import os
import re
import tempfile
import unittest
from unittest import mock

from filters.event_filter import EventFilter
from scraper import solarwinds_scraper as sw
from scraper.solarwinds_scraper import SolarWindsScraper

# Không để test ghi vào logs/ thật của dự án: mỗi test tự đặt BASE_PATH riêng (các
# module test khác cũng đổi `sw.BASE_PATH` lúc import, nên không chốt ở cấp module).
EVENTS_URL = "https://sw.example/Orion/NetPerfMon/Events.aspx"

CAIBE = "CaiBe-SW.spc-scada.com"
SLOW_9 = f"{CAIBE} is responding slowly 9 milliseconds."
SLOW_12 = f"{CAIBE} is responding slowly 12 milliseconds."
NODE_DOWN = f"Node {CAIBE} is Down."
NODE_UP = f"Node {CAIBE} is Up."


def row(stamp: str, node: str, message: str) -> dict:
    return {"time": stamp, "node": node, "message": message}


class FakeEventsPage:
    """Trang giả cho `_scrape_events`: url/reload/goto/evaluate/frames/main_frame."""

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


class UnclassifiedEventLogTests(unittest.TestCase):
    def setUp(self):
        self._saved_base_path = sw.BASE_PATH
        self.base_path = tempfile.mkdtemp(prefix="scraper_unclassified_test_")
        sw.BASE_PATH = self.base_path            # scraper tạo sau đây dùng thư mục này
        self.log_path = os.path.join(self.base_path, sw.LOG_DIR_NAME,
                                     "unclassified_events.log")
        self._saved_filters = (EventFilter.node_blacklist,
                               EventFilter.node_whitelist,
                               EventFilter.keyword_blacklist)
        EventFilter.node_blacklist = set()
        EventFilter.node_whitelist = set()
        EventFilter.keyword_blacklist = set()

    def tearDown(self):
        (EventFilter.node_blacklist,
         EventFilter.node_whitelist,
         EventFilter.keyword_blacklist) = self._saved_filters
        sw.BASE_PATH = self._saved_base_path

    def log_lines(self) -> list:
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path, encoding="utf-8") as handle:
            return [line.rstrip("\n") for line in handle if line.strip()]

    @staticmethod
    def scrape(scraper, rows):
        scraper._scrape_events(FakeEventsPage(rows), EVENTS_URL)

    def test_same_form_with_different_numbers_is_logged_once(self):
        """9 ms và 12 ms là cùng một DẠNG câu ⇒ đúng một dòng, kèm giờ trên trang."""
        scraper = SolarWindsScraper()

        self.scrape(scraper, [row("10/13/2026 2:00 PM", CAIBE, SLOW_9),
                              row("10/13/2026 2:01 PM", CAIBE, SLOW_12)])

        lines = self.log_lines()
        self.assertEqual(len(lines), 1)
        self.assertRegex(
            lines[0],
            r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] 10/13/2026 2:00 PM \| "
            + re.escape(SLOW_9) + r"$",
        )

    def test_next_scan_does_not_log_the_same_form_again(self):
        scraper = SolarWindsScraper()

        self.scrape(scraper, [row("10/13/2026 2:00 PM", CAIBE, SLOW_9)])
        self.scrape(scraper, [row("10/13/2026 2:05 PM", CAIBE, SLOW_12)])

        self.assertEqual(len(self.log_lines()), 1)

    def test_recognised_rows_are_not_logged(self):
        scraper = SolarWindsScraper()

        self.scrape(scraper, [row("10/13/2026 2:00 PM", CAIBE, NODE_DOWN),
                              row("10/13/2026 2:01 PM", CAIBE, NODE_UP)])

        self.assertEqual(self.log_lines(), [])

    def test_rows_dropped_by_the_operator_filter_are_not_logged(self):
        """Bộ lọc của người vận hành loại hàng ⇒ không ghi gì (không phải dạng sót)."""
        EventFilter.node_blacklist = {"CaiBe"}
        scraper = SolarWindsScraper()

        self.scrape(scraper, [row("10/13/2026 2:00 PM", CAIBE, SLOW_9)])

        self.assertEqual(self.log_lines(), [])

    def test_new_form_is_logged_in_the_same_session(self):
        """Giới hạn là theo DẠNG câu: dạng thứ hai trong cùng phiên vẫn được ghi."""
        scraper = SolarWindsScraper()

        self.scrape(scraper, [row("10/13/2026 2:00 PM", CAIBE, SLOW_9)])
        self.scrape(scraper, [row("10/13/2026 2:02 PM", CAIBE,
                                  f"{CAIBE} has an unknown state")])

        self.assertEqual(len(self.log_lines()), 2)

    def test_pattern_count_is_capped(self):
        """Trần số dạng câu mỗi phiên: quá trần thì thôi ghi, không phình vô hạn."""
        scraper = SolarWindsScraper()

        with mock.patch.object(sw, "_MAX_UNCLASSIFIED_PATTERNS", 1):
            self.scrape(scraper, [row("10/13/2026 2:00 PM", CAIBE, SLOW_9)])
            self.scrape(scraper, [row("10/13/2026 2:02 PM", CAIBE,
                                      f"{CAIBE} has an unknown state")])

        self.assertEqual(len(self.log_lines()), 1)

    def test_start_clears_the_logged_patterns(self):
        """Trần là trần CỦA PHIÊN: mở phiên mới thì dạng câu gặp lại được ghi lại."""
        scraper = SolarWindsScraper()
        self.scrape(scraper, [row("10/13/2026 2:00 PM", CAIBE, SLOW_9)])
        self.assertEqual(len(scraper._unclassified_patterns), 1)

        scraper._run_loop = lambda: None            # không mở phiên Playwright thật
        with mock.patch.object(sw, "_playwright_available", True):
            self.assertTrue(scraper.start())

        self.assertEqual(scraper._unclassified_patterns, set())


if __name__ == "__main__":
    unittest.main()
