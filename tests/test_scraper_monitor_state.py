"""Trạng thái giám sát CÓ CẤU TRÚC để giao diện báo động khi MẤT GIÁM SÁT.

Khi phiên SolarWinds hết hạn (máy trực đăng nhập thủ công), mất mạng, hay cửa sổ
trình duyệt bị đóng, app chỉ đổi dòng chữ trạng thái có emoji — giao diện không suy
ra được "đang mất giám sát" từ chuỗi đó. `get_health()` trả thêm:

  - `state`: "stopped" | "starting" | "waiting_login" | "connected" | "retrying" | "no_rows";
  - `state_since`: epoch giây của LẦN ĐỔI trạng thái gần nhất (KHÔNG đổi khi state
    không đổi — lượt lỗi thứ hai liên tiếp vẫn giữ nguyên mốc cũ);
  - `reason`: lý do ngắn, đã qua `_safe_text` (không query string / mật khẩu);
  - `session_expired`: True khi đang `waiting_login` vì HẾT PHIÊN (không phải lần đầu).

Các trang/đối tượng giả dùng lại từ `tests/test_scraper_session.py`.
"""

import contextlib
import io
import threading
import time
import unittest
from unittest import mock

from scraper import solarwinds_scraper as sw

try:                                        # `python3 -m unittest discover -s tests`
    from tests.test_scraper_session import (
        EVENTS_URL, LOGIN_URL, FakeHarness, FakePage, _FakeSyncPlaywright,
        fast_backoff, is_login_probe, make_scraper, run_in_thread,
    )
except ImportError:                         # chạy trực tiếp trong thư mục tests/
    from test_scraper_session import (
        EVENTS_URL, LOGIN_URL, FakeHarness, FakePage, _FakeSyncPlaywright,
        fast_backoff, is_login_probe, make_scraper, run_in_thread,
    )

NODE = "CaiBe-SW.spc-scada.com"
EMPTY_ALERT = "🟠 Không đọc được hàng nào từ trang Events"


def row(stamp: str = "10/13/2026 5:00 PM") -> dict:
    return {"time": stamp, "node": NODE, "message": f"Node {NODE} is Down."}


class FakeClock:
    """Đồng hồ tiêm được: `state_since` phải lấy từ đây, không phải `time.time`."""

    def __init__(self, value: float = 1000.0):
        self.value = value

    def __call__(self) -> float:
        return self.value


class RowSource:
    """Nguồn hàng đổi được giữa các lượt quét (giống bảng Events thật)."""

    def __init__(self, rows=None):
        self.rows = list(rows or [])


def rows_page(rows=None, url=EVENTS_URL):
    """FakePage trả về `source.rows` ở mỗi lần `evaluate` (bỏ qua phép dò trang login)."""
    source = RowSource(rows)

    def plan(page, kind, script):
        if kind == "evaluate" and is_login_probe(script):
            return None
        if kind == "evaluate":
            return list(source.rows)
        return None

    return FakePage(url=url, plan=plan), source


def poll(scraper, page, source=None, rows=None) -> list:
    """Một lượt quét trực tiếp (không cần trình duyệt thật)."""
    if source is not None and rows is not None:
        source.rows = list(rows)
    with contextlib.redirect_stdout(io.StringIO()):
        return scraper._poll_once(page, EVENTS_URL)


def wait_until(predicate, timeout=5.0) -> bool:
    """Chờ (có hạn) cho tới khi `predicate()` đúng — test không phụ thuộc may rủi."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        threading.Event().wait(0.005)
    return False


def wait_for_state(scraper, expected, timeout=5.0) -> bool:
    return wait_until(lambda: scraper.get_health()["state"] == expected, timeout)


# ─── 1. Chưa chạy ⇒ "stopped" ────────────────────────────────────────────────

class StoppedStateTests(unittest.TestCase):
    def test_fresh_scraper_reports_stopped_with_epoch_and_reason(self):
        health = make_scraper().get_health()

        self.assertEqual(health["state"], "stopped")
        self.assertIsInstance(health["state_since"], float)
        self.assertGreater(health["state_since"], 0)
        self.assertIsInstance(health["reason"], str)
        self.assertTrue(health["reason"])
        self.assertFalse(health["session_expired"])
        # Khoá cũ vẫn nguyên.
        for key in ("last_ok", "rows", "consecutive_failures"):
            self.assertIn(key, health)

    def test_every_reported_state_is_a_declared_contract_value(self):
        self.assertEqual(make_scraper().get_health()["state"], sw.MONITOR_STOPPED)
        self.assertIn("stopped", sw.MONITOR_STATES)
        self.assertEqual(len(set(sw.MONITOR_STATES)), 6)


# ─── 2. Chờ đăng nhập thủ công lần đầu ⇒ "waiting_login", chưa hết phiên ─────

class ManualLoginStateTests(unittest.TestCase):
    def test_first_manual_login_waits_without_session_expired(self):
        scraper = make_scraper()
        page = FakePage(url=LOGIN_URL)          # người dùng chưa gõ tài khoản
        harness = FakeHarness(lambda index: page)

        with fast_backoff(), \
                mock.patch.object(sw, "sync_playwright",
                                  lambda: _FakeSyncPlaywright(harness), create=True):
            thread = run_in_thread(scraper._run_playwright_session, join=False)
            try:
                self.assertTrue(wait_for_state(scraper, "waiting_login"))
                health = scraper.get_health()
                self.assertFalse(health["session_expired"])
                self.assertNotEqual(health["state"], "connected")
                self.assertEqual(harness.launch_count, 1)
            finally:
                scraper._stop_event.set()
                thread.join(5.0)

        self.assertFalse(thread.is_alive())


# ─── 3. Hết phiên ⇒ "waiting_login" + session_expired True ───────────────────

class SessionExpiredStateTests(unittest.TestCase):
    def test_expired_session_reports_waiting_login_and_session_expired(self):
        scraper = make_scraper()
        seen = {"expired": False}

        def plan(page, kind, script):
            if kind == "evaluate" and is_login_probe(script):
                return None
            if kind == "reload" and not seen["expired"]:
                seen["expired"] = True
                # Từ đây Orion đá về trang login và KHÔNG tự đăng nhập lại nữa:
                # trạng thái phải đứng ở "waiting_login" cho tới khi người dùng gõ.
                page.login_flip_after_probes = None
                page.url = LOGIN_URL
            return None

        page = FakePage(url=EVENTS_URL, plan=plan, login_flip_after_probes=1)
        harness = FakeHarness(lambda index: page)

        with fast_backoff(), \
                mock.patch.object(sw, "sync_playwright",
                                  lambda: _FakeSyncPlaywright(harness), create=True):
            thread = run_in_thread(scraper._run_playwright_session, join=False)
            try:
                # Chờ đúng mốc HẾT PHIÊN (lần chờ đăng nhập đầu tiên chưa phải hết phiên).
                self.assertTrue(wait_until(lambda: scraper.get_health()["session_expired"]))
                health = scraper.get_health()
                self.assertEqual(health["state"], "waiting_login")
                self.assertTrue(health["session_expired"])
                self.assertTrue(seen["expired"])
                self.assertEqual(harness.launch_count, 1)    # không dựng lại trình duyệt
            finally:
                scraper._stop_event.set()
                thread.join(5.0)

        self.assertFalse(thread.is_alive())


# ─── 4. Lượt quét lỗi ⇒ "retrying", mốc thời gian đứng yên ở lượt lỗi thứ hai ─

class RetryStateTests(unittest.TestCase):
    def _failing_scraper(self, message):
        scraper = make_scraper()
        scraper._clock = FakeClock(1000.0)
        scraper._scrape_events = mock.Mock(side_effect=TimeoutError(message))
        return scraper

    def test_two_consecutive_timeouts_keep_the_same_state_since(self):
        scraper = self._failing_scraper("Timeout 30000ms exceeded")
        page = FakePage(url=EVENTS_URL)

        poll(scraper, page)
        first = scraper.get_health()
        self.assertEqual(first["state"], "retrying")
        self.assertEqual(first["state_since"], 1000.0)
        self.assertEqual(first["consecutive_failures"], 1)

        scraper._clock = FakeClock(1100.0)
        poll(scraper, page)
        second = scraper.get_health()
        self.assertEqual(second["state"], "retrying")
        self.assertEqual(second["state_since"], first["state_since"])   # KHÔNG đổi
        self.assertEqual(second["consecutive_failures"], 2)

    def test_recovered_poll_reports_connected_with_a_new_state_since(self):
        scraper = self._failing_scraper("Timeout 30000ms exceeded")
        page, source = rows_page([row()])

        poll(scraper, page)
        self.assertEqual(scraper.get_health()["state"], "retrying")

        scraper._clock = FakeClock(1200.0)
        del scraper._scrape_events          # trả lại phương thức thật của lớp
        poll(scraper, page, source, [row()])

        recovered = scraper.get_health()
        self.assertEqual(recovered["state"], "connected")
        self.assertEqual(recovered["state_since"], 1200.0)
        self.assertEqual(recovered["consecutive_failures"], 0)
        self.assertNotEqual(recovered["state_since"], 1000.0)

    def test_successful_poll_with_rows_reports_connected(self):
        scraper = make_scraper()
        page, source = rows_page()

        batch = poll(scraper, page, source, [row()])

        self.assertEqual(batch, [])                       # warm-up: chưa phát event
        health = scraper.get_health()
        self.assertEqual(health["state"], "connected")
        self.assertEqual(health["rows"], 1)
        self.assertFalse(health["session_expired"])

    def test_reason_is_short_and_strips_query_string(self):
        scraper = self._failing_scraper(
            "Timeout 30000ms exceeded while waiting for "
            "https://sw.example/Orion/Events.aspx?ReturnUrl=%2fx&token=secret"
        )
        poll(scraper, FakePage(url=EVENTS_URL))

        reason = scraper.get_health()["reason"]
        self.assertIn("TimeoutError", reason)
        self.assertNotIn("?", reason)
        self.assertNotIn("token=secret", reason)
        self.assertLessEqual(len(reason), 120)


# ─── 5. Chuỗi 0 hàng ⇒ "no_rows" ─────────────────────────────────────────────

class NoRowsStateTests(unittest.TestCase):
    def test_three_empty_successful_rounds_report_no_rows(self):
        scraper = make_scraper()
        page, source = rows_page()

        poll(scraper, page, source, [row()])                      # warm-up đọc được hàng
        self.assertEqual(scraper.get_health()["state"], "connected")

        for _ in range(2):                                        # chưa đủ 3 lượt
            poll(scraper, page, source, [])
        self.assertEqual(scraper.get_health()["state"], "connected")

        poll(scraper, page, source, [])
        health = scraper.get_health()
        self.assertEqual(health["state"], "no_rows")
        self.assertEqual(health["rows"], 0)
        self.assertIn(EMPTY_ALERT, scraper.get_status())

        # Đọc lại được hàng ⇒ quay về "connected".
        poll(scraper, page, source, [row("10/13/2026 5:05 PM")])
        self.assertEqual(scraper.get_health()["state"], "connected")


# ─── 6. stop() ⇒ cuối cùng "stopped" ────────────────────────────────────────

class StopStateTests(unittest.TestCase):
    def test_stop_ends_in_stopped_state(self):
        scraper = make_scraper()
        page = FakePage(url=LOGIN_URL)         # đứng chờ đăng nhập
        harness = FakeHarness(lambda index: page)

        with fast_backoff(), \
                mock.patch.object(sw, "sync_playwright",
                                  lambda: _FakeSyncPlaywright(harness), create=True):
            thread = run_in_thread(scraper._run_loop, join=False)
            self.assertTrue(wait_for_state(scraper, "waiting_login"))
            self.assertNotEqual(scraper.get_health()["state"], "stopped")

            scraper.stop()
            thread.join(5.0)

        self.assertFalse(thread.is_alive())
        health = scraper.get_health()
        self.assertEqual(health["state"], "stopped")
        self.assertFalse(health["session_expired"])


if __name__ == "__main__":
    unittest.main()
