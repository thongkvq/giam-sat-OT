"""Vòng đời phiên scraper SolarWinds: không được "văng" người vận hành ra khỏi SolarWinds.

Lỗi thật trên máy vận hành (v2.1, 13/10/2026): mọi lỗi tạm thời (timeout, mạng OT
chậm, điều hướng hỏng) đều nổi lên `_run_loop`, ở đó trình duyệt bị đóng và mở lại
⇒ mất cookie ⇒ người vận hành phải gõ lại tài khoản. Các test dưới đây dùng đối
tượng page/context giả (không cần Playwright thật) để chốt lại quy tắc:

  - lỗi tạm thời: giữ nguyên trang/context, thử lại lượt sau;
  - hết phiên: đăng nhập lại NGAY trong context đang mở, giữ nguyên chỉ mục chống trùng;
  - trang/context chết thật: mới dựng lại trình duyệt;
  - nhận diện trang login chỉ theo path kết thúc Login.aspx / form đăng nhập.
"""

import os
import tempfile
import threading
import unittest
from collections import deque
from datetime import datetime
from unittest import mock

from scraper import solarwinds_scraper as sw
from scraper.solarwinds_scraper import SessionExpiredError, SolarWindsScraper

# Không để test ghi vào logs/scraper_session.log thật của dự án.
sw.BASE_PATH = tempfile.mkdtemp(prefix="scraper_session_test_")

BASE_URL = "https://sw.example"
EVENTS_URL = f"{BASE_URL}/Orion/NetPerfMon/Events.aspx"
LOGIN_URL = f"{BASE_URL}/Orion/Login.aspx"
LOGIN_PROBE_MARKER = "password"


# ─── Đối tượng giả Playwright ────────────────────────────────────────────────

class FakePage:
    """Page giả: điều hướng chỉ đổi self.url; mọi hành vi khác do `plan` quyết định.

    `login_flip_after_probes`: sau ngần ấy lần bị đọc URL khi đang ở trang login thì
    URL tự nhảy về trang Events — mô phỏng người vận hành gõ xong tài khoản.
    """

    def __init__(self, url=EVENTS_URL, plan=None, login_flip_after_probes=None,
                 url_after_goto=None):
        self._url = url
        self.plan = plan
        self.login_flip_after_probes = login_flip_after_probes
        self.login_url_reads = 0
        self.url_after_goto = url_after_goto
        self.frames = []
        self.main_frame = None
        self.gotos = 0
        self.reloads = 0
        self.default_timeout = None

    # -- URL (đếm số lần đọc để mô phỏng người dùng đăng nhập xong) --
    @property
    def url(self):
        if sw.SolarWindsScraper._url_is_login_path(self._url):
            self.login_url_reads += 1
            if (self.login_flip_after_probes is not None
                    and self.login_url_reads > self.login_flip_after_probes):
                self._url = EVENTS_URL
                self.login_url_reads = 0
        return self._url

    @url.setter
    def url(self, value):
        self._url = value
        self.login_url_reads = 0

    # -- API Playwright tối thiểu mà scraper dùng --
    def set_default_timeout(self, value):
        self.default_timeout = value

    closed = False

    def is_closed(self):
        return self.closed

    def wait_for_timeout(self, ms):
        if self.closed:
            raise RuntimeError("Target page, context or browser has been closed")
        threading.Event().wait(ms / 1000)

    def title(self):
        return "Orion Event Log"

    def goto(self, url, **kwargs):
        self.gotos += 1
        self.url = self.url_after_goto or url
        return self._hook("goto")

    def reload(self, **kwargs):
        self.reloads += 1
        return self._hook("reload")

    def evaluate(self, script):
        return self._hook("evaluate", script) or []

    def wait_for_load_state(self, *args, **kwargs):
        return None

    def is_visible(self, selector, timeout=None):
        return False

    def fill(self, *args, **kwargs):
        return None

    def click(self, *args, **kwargs):
        return None

    def _hook(self, kind, script=None):
        if self.plan is None:
            return None
        return self.plan(self, kind, script)


class FakeContext:
    def __init__(self, page):
        self.page = page
        self.close_count = 0
        self.closed = False

    def new_page(self):
        return self.page

    def close(self):
        self.close_count += 1
        self.closed = True


class FakeHarness:
    """Giữ các lần `launch_persistent_context` để đếm xem trình duyệt có bị mở lại không."""

    def __init__(self, page_factory):
        self.page_factory = page_factory
        self.launch_count = 0
        self.pages = []
        self.contexts = []

    def launch(self, **kwargs):
        self.launch_count += 1
        page = self.page_factory(self.launch_count)
        context = FakeContext(page)
        self.pages.append(page)
        self.contexts.append(context)
        return context


class _FakeChromium:
    def __init__(self, harness):
        self._harness = harness

    def launch_persistent_context(self, **kwargs):
        return self._harness.launch(**kwargs)


class _FakePlaywright:
    def __init__(self, harness):
        self.chromium = _FakeChromium(harness)


class _FakeSyncPlaywright:
    def __init__(self, harness):
        self._harness = harness

    def __enter__(self):
        return _FakePlaywright(self._harness)

    def __exit__(self, *exc_info):
        return False


def make_scraper(**overrides):
    config = {"login_mode": "manual", "poll_interval": 0.01, "page_timeout": 15000}
    config.update(overrides)
    scraper = SolarWindsScraper(config=config)
    scraper._manual_login_probe_s = 0.001
    return scraper


def fast_backoff():
    """Giãn thời gian thử lại / mở lại trình duyệt về mức mili-giây cho test."""
    return mock.patch.multiple(
        sw,
        _RETRY_BACKOFF_BASE_SECONDS=0.01,
        _RETRY_BACKOFF_MAX_SECONDS=0.02,
        _RELAUNCH_BACKOFF_BASE_SECONDS=0.01,
    )


def run_in_thread(target, timeout=5.0, join=True):
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    if join:
        thread.join(timeout)
    return thread


def is_login_probe(script):
    return bool(script) and LOGIN_PROBE_MARKER in script


# ─── 1. Lỗi tạm thời liên tiếp không đóng trình duyệt ────────────────────────

class TransientFailureKeepsBrowserTests(unittest.TestCase):
    def test_transient_failures_do_not_close_browser_or_profile(self):
        scraper = make_scraper()
        seen = {"polls": 0, "launch_at_stop": None, "context_close_at_stop": None,
                "tmpdir_at_stop": None}

        def plan(page, kind, script):
            if kind == "evaluate" and is_login_probe(script):
                return None
            if kind == "evaluate":
                seen["polls"] += 1
                if seen["polls"] >= 5:
                    seen["launch_at_stop"] = harness.launch_count
                    seen["context_close_at_stop"] = harness.contexts[0].close_count
                    seen["tmpdir_at_stop"] = os.path.isdir(scraper._browser_tmpdir or "")
                    scraper._stop_event.set()
                raise TimeoutError("Timeout 30000ms exceeded")
            return None

        harness = FakeHarness(
            lambda index: FakePage(url=LOGIN_URL, plan=plan, login_flip_after_probes=1)
        )

        with fast_backoff(), \
                mock.patch.object(sw, "sync_playwright",
                                  lambda: _FakeSyncPlaywright(harness), create=True):
            thread = run_in_thread(scraper._run_playwright_session)

        self.assertFalse(thread.is_alive())
        self.assertEqual(seen["polls"], 5)
        self.assertEqual(harness.launch_count, 1)                 # không mở trình duyệt mới
        self.assertEqual(seen["launch_at_stop"], 1)
        self.assertEqual(seen["context_close_at_stop"], 0)        # context không bị đóng khi đang lỗi
        self.assertTrue(seen["tmpdir_at_stop"])                   # profile tạm còn nguyên
        self.assertEqual(scraper._poll_failures, 5)
        self.assertIn("thử lại", scraper.get_status())
        # Phiên kết thúc vì stop_event: đóng context và xoá profile tạm như cũ.
        self.assertEqual(harness.contexts[0].close_count, 1)
        self.assertIsNone(scraper._browser_tmpdir)


# ─── 2. Hết phiên ⇒ đăng nhập lại trong CÙNG context ─────────────────────────

class SessionExpiryReloginTests(unittest.TestCase):
    def test_expiry_relogins_in_same_context_and_keeps_dedup_index(self):
        scraper = make_scraper()
        statuses = []
        scraper.on_status_change = statuses.append

        old_fingerprint = "13/10/2026 08:00|NODE-1|Node NODE-1 is Down"
        scraper._last_event_ids = {old_fingerprint}
        # Chỉ mục phụ chống phát lại cũng thuộc phiên: đăng nhập lại KHÔNG được xoá.
        seen_key = "NODE-1|Node NODE-1 is Down"
        seen_mark = datetime(2026, 10, 13, 8, 0)
        scraper._seen_event_times = {seen_key: deque([seen_mark])}
        scraper._event_time_order.append((seen_key, seen_mark))
        scraper._is_first_poll = False

        state = {"scrapes": 0, "expired": False,
                 "close_at_relogin_scan": None, "launch_at_relogin_scan": None}

        def plan(page, kind, script):
            if kind == "evaluate" and is_login_probe(script):
                return None
            if kind == "reload":
                # Lượt quét đầu: Orion đá về trang login (phiên hết hạn thật).
                if not state["expired"]:
                    state["expired"] = True
                    page.url = LOGIN_URL
                return None
            if kind == "evaluate":
                state["scrapes"] += 1
                if state["scrapes"] >= 2:
                    state["launch_at_relogin_scan"] = harness.launch_count
                    state["close_at_relogin_scan"] = harness.contexts[0].close_count
                    scraper._stop_event.set()
                return []
            return None

        page = FakePage(url=EVENTS_URL, plan=plan, login_flip_after_probes=2)
        harness = FakeHarness(lambda index: page)

        with fast_backoff(), \
                mock.patch.object(sw, "sync_playwright",
                                  lambda: _FakeSyncPlaywright(harness), create=True):
            thread = run_in_thread(scraper._run_playwright_session)

        self.assertFalse(thread.is_alive())
        self.assertEqual(harness.launch_count, 1)                 # KHÔNG launch lần hai
        self.assertIs(harness.contexts[0].page, page)             # vẫn đúng trang cũ
        self.assertEqual(state["launch_at_relogin_scan"], 1)
        self.assertEqual(state["close_at_relogin_scan"], 0)       # context cũ vẫn mở
        self.assertEqual(scraper._last_event_ids, {old_fingerprint})   # chỉ mục chống trùng còn nguyên
        self.assertEqual(scraper._seen_event_times, {seen_key: deque([seen_mark])})
        self.assertFalse(scraper._is_first_poll)                  # không chạy lại warm-up
        self.assertTrue(any("🟠 Phiên SolarWinds hết hạn" in s for s in statuses))
        self.assertTrue(any(s.startswith("🟢") for s in statuses))     # quét tiếp sau khi đăng nhập lại


# ─── 3. Trang/context chết ⇒ dựng lại trình duyệt ────────────────────────────

class DeadTargetRebuildTests(unittest.TestCase):
    def test_dead_page_triggers_browser_rebuild_with_reason(self):
        scraper = make_scraper()
        statuses = []
        scraper.on_status_change = statuses.append

        def plan_for(launch_index):
            def plan(page, kind, script):
                if kind == "evaluate" and is_login_probe(script):
                    return None
                if kind == "evaluate":
                    if launch_index == 1:
                        raise RuntimeError("Target page, context or browser has been closed")
                    scraper._stop_event.set()
                    return []
                return None
            return plan

        harness = FakeHarness(
            lambda index: FakePage(url=LOGIN_URL, plan=plan_for(index), login_flip_after_probes=1)
        )

        with fast_backoff(), \
                mock.patch.object(sw, "sync_playwright",
                                  lambda: _FakeSyncPlaywright(harness), create=True):
            thread = run_in_thread(scraper._run_loop)

        self.assertFalse(thread.is_alive())
        self.assertEqual(harness.launch_count, 2)                     # dựng lại đúng một lần
        self.assertEqual(harness.contexts[0].close_count, 1)          # phiên chết được đóng
        self.assertEqual(harness.contexts[1].close_count, 1)
        self.assertIsNone(scraper._browser_tmpdir)
        self.assertTrue(any(s.startswith("🟠 Dựng lại trình duyệt") for s in statuses))


# ─── 4. Nhận diện trang login không được nhầm ────────────────────────────────

class LoginPageDetectionTests(unittest.TestCase):
    def test_returnurl_query_and_login_node_are_not_session_expired(self):
        scraper = SolarWindsScraper()
        events_url_with_returnurl = f"{EVENTS_URL}?ReturnUrl=%2fOrion%2fLogin.aspx"
        page = FakePage(
            url=events_url_with_returnurl,
            plan=lambda page, kind, script: (
                [{"time": "13/10/2026 09:15", "node": "login-sw",
                  "message": "Node login-sw is Down"}]
                if kind == "evaluate" and not is_login_probe(script) else None
            ),
        )

        self.assertFalse(scraper._is_login_page(page))
        # Không được ném SessionExpiredError dù URL có ReturnUrl=...Login.aspx và node tên login-sw.
        scraper._scrape_events(page, events_url_with_returnurl)

    def test_login_aspx_path_is_session_expired(self):
        scraper = SolarWindsScraper()
        login_with_returnurl = f"{LOGIN_URL}?ReturnUrl=%2fOrion%2fNetPerfMon%2fEvents.aspx"
        page = FakePage(url=login_with_returnurl, url_after_goto=login_with_returnurl)

        self.assertTrue(scraper._is_login_page(page))
        with self.assertRaises(SessionExpiredError):
            scraper._scrape_events(page, EVENTS_URL)


# ─── 5. Manual chờ đăng nhập lâu: không đóng/mở lại, dừng được ───────────────

class ManualLoginWaitTests(unittest.TestCase):
    def test_waiting_for_manual_login_keeps_window_open_and_stops_on_event(self):
        scraper = make_scraper()
        page = FakePage(url=LOGIN_URL)      # người dùng chưa đăng nhập
        harness = FakeHarness(lambda index: page)

        with fast_backoff(), \
                mock.patch.object(sw, "_REBUILD_AFTER_FAILURE_SECONDS", 0.05), \
                mock.patch.object(sw, "sync_playwright",
                                  lambda: _FakeSyncPlaywright(harness), create=True):
            thread = run_in_thread(scraper._run_playwright_session, join=False)
            # Chờ LÂU hơn cả ngưỡng "lỗi liên tục quá lâu" trong lúc người dùng chưa
            # gõ xong tài khoản: vẫn không được đóng/mở lại cửa sổ.
            for _ in range(300):
                if page.login_url_reads >= 20:
                    break
                threading.Event().wait(0.01)

            self.assertTrue(thread.is_alive())                     # vẫn đang chờ, chưa bỏ cuộc
            self.assertEqual(harness.launch_count, 1)              # không mở cửa sổ mới
            self.assertEqual(harness.contexts[0].close_count, 0)   # không đóng cửa sổ đang chờ
            self.assertIn("Chờ đăng nhập", scraper.get_status())
            self.assertGreaterEqual(page.login_url_reads, 20)

            scraper._stop_event.set()                              # dừng app
            thread.join(5.0)

        self.assertFalse(thread.is_alive())                        # vòng chờ thoát được
        self.assertEqual(harness.contexts[0].close_count, 1)
        self.assertIsNone(scraper._browser_tmpdir)

    def test_closing_the_window_while_waiting_ends_the_wait(self):
        """Người dùng đóng cửa sổ Edge lúc đang chờ đăng nhập: không được chờ mãi."""
        scraper = make_scraper()
        page = FakePage(url=LOGIN_URL)
        page.closed = True

        with self.assertRaises(sw.PageDeadError):
            scraper._wait_for_manual_login(page)


if __name__ == "__main__":
    unittest.main()
