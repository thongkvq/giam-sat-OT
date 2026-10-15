import tempfile
import unittest

from scraper import solarwinds_scraper as sw
from scraper.solarwinds_scraper import SessionExpiredError, SolarWindsScraper

# Không để test ghi vào logs/scraper_session.log thật của dự án.
sw.BASE_PATH = tempfile.mkdtemp(prefix="scraper_queue_test_")


def make_event(index: int) -> dict:
    return {
        "time": str(index),
        "node": f"NODE-{index}",
        "message": f"Node NODE-{index} is Down",
    }


EVENTS_URL = "https://sw.example/Orion/NetPerfMon/Events.aspx"


class FakeNavFailPage:
    """Trang giả: mọi lần điều hướng đều lỗi (cửa sổ trình duyệt đã bị đóng)."""

    url = "x"

    def goto(self, *args, **kwargs):
        raise RuntimeError("Target page, context or browser has been closed")


class FakeLoginPage:
    """Trang giả: điều hướng 'thành công' nhưng bị đá về trang login."""

    url = "https://sw.example/Orion/Login.aspx"

    def goto(self, *args, **kwargs):
        return None


class FakeReloadPage:
    """Trang giả cho _poll_once: vẫn sống, không phải trang login."""

    url = EVENTS_URL

    def __init__(self):
        self.reloads = 0

    def reload(self, **kwargs):
        self.reloads += 1
        return None

    def evaluate(self, script):
        return []


class ScrapeErrorTests(unittest.TestCase):
    def test_navigation_error_is_not_swallowed(self):
        scraper = SolarWindsScraper()
        page = FakeNavFailPage()

        with self.assertRaises(RuntimeError):
            scraper._scrape_events(page, EVENTS_URL)

    def test_login_redirect_raises_session_expired(self):
        scraper = SolarWindsScraper()
        page = FakeLoginPage()

        with self.assertRaises(SessionExpiredError):
            scraper._scrape_events(page, EVENTS_URL)

    def _make_poll_scraper(self, exc_factory):
        scraper = SolarWindsScraper()

        def always_fail(page, events_url):
            raise exc_factory()

        scraper._scrape_events = always_fail
        return scraper

    def test_poll_once_keeps_session_on_transient_failures(self):
        """Lỗi tạm thời: đếm, báo status đang thử lại, KHÔNG ném ra ngoài (không đóng trình duyệt)."""
        scraper = self._make_poll_scraper(lambda: TimeoutError("Timeout 30000ms exceeded"))
        page = FakeReloadPage()

        for expected in (1, 2, 3):
            self.assertEqual(scraper._poll_once(page, EVENTS_URL), [])
            self.assertEqual(scraper._poll_failures, expected)

        self.assertIn("🔴", scraper.get_status())
        self.assertIn("thử lại", scraper.get_status())

    def test_poll_once_raises_immediately_on_session_expired(self):
        scraper = self._make_poll_scraper(
            lambda: SessionExpiredError("Phiên SolarWinds đã hết hạn")
        )
        page = FakeReloadPage()

        with self.assertRaises(SessionExpiredError):
            scraper._poll_once(page, EVENTS_URL)
        self.assertEqual(scraper._poll_failures, 0)
        self.assertEqual(page.reloads, 0)

    def test_poll_once_recovers_status_after_a_failure(self):
        scraper = self._make_poll_scraper(lambda: RuntimeError("tạm lỗi"))
        page = FakeReloadPage()

        scraper._poll_once(page, EVENTS_URL)
        self.assertIn("🔴", scraper.get_status())

        scraper._scrape_events = lambda page, events_url: []
        scraper._poll_once(page, EVENTS_URL)
        self.assertEqual(scraper._poll_failures, 0)
        self.assertIsNone(scraper._first_failure_at)
        self.assertIn("🟢", scraper.get_status())


class ReloadEachPollTests(unittest.TestCase):
    def test_scrape_reloads_when_already_on_events_page(self):
        """Đang ở đúng trang Events thì mỗi lượt quét phải tải lại trang."""
        events_url = "https://sw/Orion/NetPerfMon/Events.aspx"

        class Page:
            url = events_url
            frames = []
            main_frame = None
            reloads = 0
            gotos = 0

            def reload(self, **kwargs):
                Page.reloads += 1

            def goto(self, *args, **kwargs):
                Page.gotos += 1

            def evaluate(self, script):
                return []

        scraper = SolarWindsScraper()
        scraper._scrape_events(Page(), events_url)
        scraper._scrape_events(Page(), events_url)

        self.assertEqual(Page.reloads, 2)
        self.assertEqual(Page.gotos, 0)


class WarmupTests(unittest.TestCase):
    def test_warmup_survives_empty_scans_until_data_appears(self):
        emitted = []
        scraper = SolarWindsScraper(on_events=emitted.extend)

        scraper._last_row_count = 0
        self.assertEqual(scraper._handle_scrape_result([]), [])
        self.assertEqual(scraper._handle_scrape_result([]), [])
        self.assertTrue(scraper._is_first_poll)

        scraper._last_row_count = 5
        self.assertEqual(scraper._handle_scrape_result([make_event(i) for i in range(5)]), [])
        self.assertFalse(scraper._is_first_poll)
        self.assertEqual(emitted, [])

        batch = scraper._handle_scrape_result([make_event(99)])
        self.assertEqual(len(batch), 1)
        self.assertEqual(emitted, [make_event(99)])


class OrderOldestFirstTests(unittest.TestCase):
    @staticmethod
    def _event(stamp, message="Node X is Down"):
        return {"time": stamp, "node": "X", "message": message}

    def test_three_events_reversed_to_oldest_first(self):
        events = [
            self._event("11/10/2026 10:07"),
            self._event("11/10/2026 10:06"),
            self._event("11/10/2026 10:05"),
        ]

        ordered = SolarWindsScraper._order_oldest_first(events)

        self.assertEqual(
            [ev["time"] for ev in ordered],
            ["11/10/2026 10:05", "11/10/2026 10:06", "11/10/2026 10:07"],
        )

    def test_same_minute_down_before_up(self):
        events = [
            self._event("11/10/2026 10:05", "Node X is Up"),
            self._event("11/10/2026 10:05", "Node X is Down"),
        ]

        ordered = SolarWindsScraper._order_oldest_first(events)

        self.assertTrue(ordered[0]["message"].endswith("is Down"))
        self.assertTrue(ordered[1]["message"].endswith("is Up"))

    def test_unparsable_time_keeps_page_order(self):
        events = [
            self._event("11/10/2026 10:07"),
            self._event("không rõ"),
            self._event("11/10/2026 10:05"),
        ]

        ordered = SolarWindsScraper._order_oldest_first(events)

        self.assertEqual([ev["time"] for ev in ordered], [ev["time"] for ev in events])


class HealthTests(unittest.TestCase):
    def test_get_health_has_expected_keys(self):
        health = SolarWindsScraper().get_health()

        self.assertEqual(
            set(health.keys()),
            {"last_ok", "rows", "consecutive_failures",
             "state", "state_since", "reason", "session_expired"},
        )


class ScraperQueueTests(unittest.TestCase):
    def test_events_over_batch_limit_are_delivered_later(self):
        scraper = SolarWindsScraper()
        events = [make_event(index) for index in range(25)]

        scraper._enqueue_new_events(events)
        first_batch = scraper._take_pending_events(20)
        second_batch = scraper._take_pending_events(20)
        scraper._enqueue_new_events(events)

        self.assertEqual(len(first_batch), 20)
        self.assertEqual(len(second_batch), 5)
        self.assertEqual(len(scraper._pending_events), 0)

    def test_poll_interval_has_safe_minimum(self):
        scraper = SolarWindsScraper()
        scraper.update_poll_interval(0)
        self.assertEqual(scraper.config["poll_interval"], 2)

    def test_start_refuses_while_old_thread_is_stopping(self):
        class AliveThread:
            @staticmethod
            def is_alive():
                return True

        scraper = SolarWindsScraper()
        scraper._thread = AliveThread()
        scraper._is_running = True
        scraper._stop_event.set()

        self.assertFalse(scraper.start())


if __name__ == "__main__":
    unittest.main()
