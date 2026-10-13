"""
scraper/solarwinds_scraper.py
==============================
Playwright-based scraper cho SolarWinds Orion Event Log.

Hỗ trợ:
  - Auto-login bằng credentials trong .env
  - Manual login: mở browser cho user tự đăng nhập
  - Auto-restart khi trang bị lag / crash
  - Trả về list[dict] events mỗi lần poll
"""

import asyncio
import threading
import time
import os
import re
import sys
import shutil
import tempfile
from collections import deque
from datetime import datetime
from typing import Optional, Callable

# Playwright sẽ được import lazy để tránh lỗi nếu chưa cài
_playwright_available = False
try:
    from playwright.sync_api import sync_playwright, Page, Browser, Playwright
    _playwright_available = True
except ImportError:
    pass

# Số event tối đa emit ra UI trong 1 lần poll (tránh flood)
_MAX_NEW_EVENTS_PER_POLL = 20
_MAX_FINGERPRINTS = 5000
_MAX_PENDING_EVENTS = 10000

# Số lượt quét trống liên tiếp tối đa trong lúc warm-up trước khi coi trang là trống thật
_MAX_EMPTY_WARMUPS = 3
# Số lỗi quét liên tiếp tối đa trước khi buộc đóng phiên và đăng nhập lại
_MAX_POLL_FAILURES = 3


class SessionExpiredError(Exception):
    """Phiên SolarWinds đã hết hạn (bị đá về trang login) — phải đăng nhập lại."""


# Các định dạng thời gian SolarWinds Orion có thể trả về
_EVENT_TIME_FORMATS = (
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y %I:%M:%S %p",
    "%d/%m/%Y %I:%M %p",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %I:%M %p",
    "%Y-%m-%d %H:%M:%S",
)


def _parse_event_time(text) -> Optional[datetime]:
    """Đổi chuỗi thời gian của SolarWinds thành datetime, None nếu không hiểu."""
    if not text:
        return None
    value = str(text).strip()
    if not value:
        return None
    # SolarWinds dùng hậu tố tiếng Việt: SA = AM, CH = PM
    value = re.sub(r"\bSA\b", "AM", value, flags=re.IGNORECASE)
    value = re.sub(r"\bCH\b", "PM", value, flags=re.IGNORECASE)
    for fmt in _EVENT_TIME_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


# ─── Cấu hình SolarWinds mặc định (KHÔNG chứa credentials) ──────────────────
# Credentials được load từ .env.enc qua security/config_crypto.py
DEFAULT_CONFIG = {
    "url":            "https://172.31.1.14",
    "user":           "",   # Không để plaintext — load từ config_crypto
    "password":       "",   # Không để plaintext — load từ config_crypto
    "poll_interval":  10,      # giây
    "login_mode":     "manual",  # Mặc định 'manual' theo yêu cầu ATTT mới
    "max_retries":    5,
    "page_timeout":   30000,   # ms
}

# Các đường dẫn trang SolarWinds Orion thường gặp
_LOGIN_PATHS  = ["/Orion/Login.aspx", "/orion/login.aspx"]
_EVENTS_PATHS = [
    "/Orion/NetPerfMon/Events.aspx", # Đường dẫn chuẩn nhất của user
    "/Orion/Alerts/AlertList.aspx",
    "/Orion/Alerts/Active.aspx",
]

# CSS selectors (thử lần lượt)
_USERNAME_SELECTORS = ["#Username", "#username", "input[name='username']", "input[type='text']"]
_PASSWORD_SELECTORS = ["#Password", "#password", "input[name='password']", "input[type='password']"]
_SUBMIT_SELECTORS   = ["#LoginButton", "input[type='submit']", "button[type='submit']", ".login-btn"]
_TABLE_SELECTORS    = [
    "table.GridViewControl",
    "table[id*='Event']",
    "table[id*='event']",
    "#EventsTable",
    "div.SwAlert table",
    "table.data-grid",
    "tbody tr",
]


class SolarWindsScraper:
    """
    Quản lý vòng đời Playwright để scrape SolarWinds Event Log.
    Chạy poll-loop trong background thread.
    """

    def __init__(self, config: dict = None, on_events: Optional[Callable] = None,
                 on_status_change: Optional[Callable] = None):
        """
        config: dict cấu hình ghi đè DEFAULT_CONFIG
        on_events: callback(list[dict]) được gọi mỗi khi có events mới
        on_status_change: callback(str) với status = "connected" | "disconnected" | "error" | str
        """
        self.config = {**DEFAULT_CONFIG, **(config or {})}
        self.on_events        = on_events
        self.on_status_change = on_status_change

        self._last_event_order = deque()
        self._pending_events = deque()
        self._pending_event_ids: set = set()
        self._stop_event  = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._is_running  = False
        self._status      = "stopped"
        self._last_event_ids: set = set()  # Tránh duplicate trong 1 phiên
        self._consecutive_errors = 0
        self._is_first_poll = True   # Lần poll đầu chỉ warm-up, không emit events
        self._browser_tmpdir: Optional[str] = None   # Ephemeral browser temp dir
        self._poll_failures = 0      # Số lượt quét lỗi liên tiếp
        self._last_poll_ok: Optional[float] = None   # epoch giây của lượt quét thành công gần nhất
        self._last_row_count = 0     # Số hàng thô đọc được ở lượt quét gần nhất
        self._empty_warmups = 0      # Số lượt warm-up trả 0 hàng liên tiếp

    # ─── Public API ──────────────────────────────────────────────────────────

    def set_config(self, new_config: dict):
        """Cập nhật cấu hình scraper (thread-safe vì chỉ ghi dict)."""
        self.config.update(new_config)
        print(f"[Scraper] Đã cập nhật cấu hình: url={self.config.get('url')}")

    def update_poll_interval(self, seconds: int):
        """Cập nhật chu kỳ quét trong khi scraper đang chạy."""
        self.config["poll_interval"] = max(2, int(seconds))

    def start(self):
        """Bắt đầu poll loop trong background thread."""
        if self._thread and self._thread.is_alive():
            if self._is_running and not self._stop_event.is_set():
                return True
            self._set_status("stopping: phiên giám sát cũ chưa dừng hẳn")
            return False
        self._is_running = False
        if not _playwright_available:
            self._set_status("error: playwright chưa được cài đặt")
            return False

        self._stop_event.clear()
        self._is_first_poll = True   # Reset warm-up flag mỗi khi start lại
        self._poll_failures = 0
        self._last_poll_ok = None
        self._empty_warmups = 0
        self._last_event_ids.clear() # Reset fingerprint cache
        self._last_event_order.clear()
        self._pending_events.clear()
        self._pending_event_ids.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name="SCADAScraper"
        )
        self._thread.start()
        self._is_running = True
        return True

    def stop(self):
        """Dừng poll loop."""
        self._stop_event.set()
        self._set_status("stopping")

    def is_running(self) -> bool:
        return self._is_running and not self._stop_event.is_set()

    def get_status(self) -> str:
        return self._status

    def get_health(self) -> dict:
        """Tình trạng sức khỏe của scraper để UI hiển thị."""
        return {
            "last_ok": self._last_poll_ok,
            "rows": self._last_row_count,
            "consecutive_failures": self._poll_failures,
        }

    # ─── Internal ────────────────────────────────────────────────────────────

    def _set_status(self, status: str):
        self._status = status
        if self.on_status_change:
            try:
                self.on_status_change(status)
            except Exception:
                pass

    def _run_loop(self):
        """Vòng lặp chính: khởi động playwright, poll, auto-restart."""
        retry_wait = 10  # giây chờ trước khi restart

        while not self._stop_event.is_set():
            try:
                self._set_status("connecting")
                self._run_playwright_session()
            except Exception as e:
                self._consecutive_errors += 1
                err_msg = f"🔴 Lỗi kết nối ({self._consecutive_errors}): {str(e)[:80]}"
                print(f"[Scraper] {err_msg}")
                self._set_status(err_msg)

                if self._stop_event.is_set():
                    break

                # Exponential backoff (tối đa 5 phút)
                wait = min(retry_wait * self._consecutive_errors, 300)
                print(f"[Scraper] Sẽ khởi động lại sau {wait} giây...")
                self._stop_event.wait(timeout=wait)

        self._is_running = False
        self._set_status("stopped")

    def _run_playwright_session(self):
        """Một phiên Playwright đầy đủ: launch → login → poll loop."""
        # Tạo thư mục tạm ephemeral cho browser session
        self._browser_tmpdir = tempfile.mkdtemp(prefix="scada_browser_")
        print(f"[Scraper] Browser temp dir: {self._browser_tmpdir}")

        with sync_playwright() as pw:
            # Sử dụng launch_persistent_context để chỉ định user_data_dir (yêu cầu của Playwright mới)
            context = pw.chromium.launch_persistent_context(
                user_data_dir=self._browser_tmpdir,
                channel="msedge",
                headless=(self.config["login_mode"] == "auto"),
                ignore_default_args=["--enable-automation"],
                args=[
                    "--ignore-certificate-errors",
                    "--disable-web-security",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                ],
                ignore_https_errors=True,
                java_script_enabled=True,
                accept_downloads=False,
            )
            page = context.new_page()
            page.set_default_timeout(self.config["page_timeout"])

            try:
                # Đăng nhập
                self._login(page)
                self._consecutive_errors = 0
                self._set_status("🟢 Đã kết nối SolarWinds")

                # Tìm đường dẫn Events page
                events_url = self._find_events_page(page)

                # Poll loop
                while not self._stop_event.is_set():
                    self._poll_once(page, events_url)
                    self._stop_event.wait(timeout=self.config["poll_interval"])

            finally:
                # ── Dọn dẹp: đóng context & browser trước khi xóa temp dir ──
                try:
                    context.close()
                except Exception:
                    pass
                self._cleanup_browser_temp()

    def _poll_once(self, page: "Page", events_url: str) -> list[dict]:
        """
        Một lượt quét: đọc dữ liệu, báo lỗi lên status và tự phục hồi.

        Lỗi được ném tiếp ra ngoài (để _run_loop đóng phiên và đăng nhập lại) khi:
          - phiên hết hạn (SessionExpiredError), hoặc
          - đã lỗi _MAX_POLL_FAILURES lượt liên tiếp, hoặc
          - lần reload thử phục hồi cũng lỗi.
        """
        try:
            events = self._scrape_events(page, events_url)
        except Exception as e:
            self._poll_failures += 1
            self._set_status(f"🔴 Lỗi quét ({self._poll_failures}): {str(e)[:80]}")
            if isinstance(e, SessionExpiredError) or self._poll_failures >= _MAX_POLL_FAILURES:
                raise
            # Chưa tới ngưỡng: thử reload trang rồi quét tiếp ở lượt sau.
            page.reload(timeout=self.config["page_timeout"])
            return []

        was_failing = self._poll_failures > 0
        self._poll_failures = 0
        self._last_poll_ok = time.time()
        if was_failing:
            self._set_status("🟢 Đã kết nối SolarWinds")
        return self._handle_scrape_result(events)

    def _handle_scrape_result(self, events: list[dict]) -> list[dict]:
        """
        Xử lý kết quả một lượt quét: warm-up hoặc phát batch mới.

        Trả về batch đã phát (rỗng trong lúc warm-up).
        """
        if self._is_first_poll:
            if self._last_row_count > 0:
                # Trang đã có dữ liệu: lập chỉ mục event cũ rồi theo dõi event mới.
                indexed_events = self._deduplicate(events)
                count = len(indexed_events)
                self._is_first_poll = False
                self._empty_warmups = 0
                self._set_status(f"🟢 Đã kết nối SolarWinds — bỏ qua {count} event cũ, bắt đầu theo dõi")
                print(f"[Scraper] Warm-up: đã lập chỉ mục {count} event cũ, chỉ theo dõi event MỚI từ bây giờ.")
            else:
                # Trang chưa tải xong: KHÔNG kết thúc warm-up ở lượt trống đầu tiên,
                # nếu không toàn bộ event cũ sẽ bị coi là mới ở lượt sau.
                self._empty_warmups += 1
                if self._empty_warmups >= _MAX_EMPTY_WARMUPS:
                    self._is_first_poll = False
                    self._set_status("🟢 Đã kết nối SolarWinds — bảng sự kiện trống, bắt đầu theo dõi")
                    print(f"[Scraper] Warm-up: {self._empty_warmups} lượt quét trống liên tiếp — coi như trang trống.")
                else:
                    print(f"[Scraper] Warm-up: lượt quét trống {self._empty_warmups}/{_MAX_EMPTY_WARMUPS}, chờ trang tải xong.")
            return []

        self._enqueue_new_events(events)
        batch = self._take_pending_events(_MAX_NEW_EVENTS_PER_POLL)
        if batch and self.on_events:
            self.on_events(batch)
        if self._pending_events:
            print(f"[Scraper] Còn {len(self._pending_events)} event trong hàng đợi, sẽ phát ở lần quét tiếp theo.")
        return batch

    def _cleanup_browser_temp(self):
        """Xóa toàn bộ thư mục temp của browser session (cookies, cache, session)."""
        if self._browser_tmpdir and os.path.exists(self._browser_tmpdir):
            try:
                shutil.rmtree(self._browser_tmpdir, ignore_errors=True)
                print(f"[Scraper] 🧹 Đã xóa browser temp: {self._browser_tmpdir}")
            except Exception as e:
                print(f"[Scraper] Lỗi xóa temp dir: {e}")
            finally:
                self._browser_tmpdir = None

    def _login(self, page: "Page"):
        """Đăng nhập vào SolarWinds."""
        base_url = self.config["url"].rstrip("/")

        if self.config["login_mode"] == "manual":
            # Mở trang login, chờ người dùng tự đăng nhập
            try:
                page.goto(f"{base_url}/Orion/Login.aspx", wait_until="domcontentloaded", timeout=30000)
            except Exception:
                page.goto(base_url, wait_until="domcontentloaded")
                
            self._set_status("⏳ Chờ đăng nhập thủ công...")
            print("[Scraper] Manual mode: Vui lòng đăng nhập trong cửa sổ trình duyệt đã mở.")
            # Chờ tới khi URL thay đổi (đã login thành công, không còn /Login/)
            page.wait_for_function(
                "() => !window.location.href.toLowerCase().includes('login')",
                timeout=300_000  # 5 phút
            )
            return

        # Auto login
        login_url = None
        for path in _LOGIN_PATHS:
            try:
                resp = page.goto(f"{base_url}{path}", wait_until="domcontentloaded", timeout=15000)
                if resp and resp.status < 400:
                    login_url = f"{base_url}{path}"
                    break
            except Exception:
                continue

        if not login_url:
            # Thử trực tiếp root URL
            try:
                page.goto(base_url, wait_until="domcontentloaded", timeout=15000)
            except Exception:
                pass

        # Tìm và điền form
        for sel in _USERNAME_SELECTORS:
            try:
                if page.is_visible(sel, timeout=3000):
                    page.fill(sel, self.config["user"])
                    break
            except Exception:
                continue

        for sel in _PASSWORD_SELECTORS:
            try:
                if page.is_visible(sel, timeout=2000):
                    page.fill(sel, self.config["password"])
                    break
            except Exception:
                continue

        found_submit = False
        for sel in _SUBMIT_SELECTORS:
            try:
                if page.is_visible(sel, timeout=2000):
                    page.click(sel)
                    found_submit = True
                    break
            except Exception:
                continue
        
        if not found_submit:
            # Nếu không thấy nút login, có thể là đã vào luôn rồi (tùy config SolarWinds)
            pass

        # Chờ điều hướng sau login (có thể trang load chậm)
        try:
            page.wait_for_load_state("load", timeout=20000)
        except Exception:
            pass

        # Kiểm tra đăng nhập thành công: 
        # Nếu URL vẫn chứa /Login.aspx (chính xác) và nút Login vẫn hiển thị
        is_still_on_login = "/orion/login.aspx" in page.url.lower()
        
        # Thử kiểm tra xem nút Login còn đó không
        still_visible = False
        for sel in _SUBMIT_SELECTORS:
            try:
                if page.is_visible(sel, timeout=2000):
                    still_visible = True
                    break
            except Exception:
                continue

        if is_still_on_login and still_visible:
            # Chụp màn hình lỗi để debug (nếu cần)
            # page.screenshot(path="login_error.png")
            raise Exception("Đăng nhập thất bại. Kiểm tra credentials hoặc URL.")

    def _find_events_page(self, page: "Page") -> str:
        """Tìm URL trang Event Log."""
        base_url = self.config["url"].rstrip("/")
        for path in _EVENTS_PATHS:
            try:
                page.goto(f"{base_url}{path}", wait_until="domcontentloaded", timeout=10000)
                if page.title() and "404" not in page.title() and "not found" not in page.title().lower():
                    print(f"[Scraper] Tìm thấy Events page: {page.url}")
                    return page.url
            except Exception:
                continue
        # Mặc định
        return f"{base_url}{_EVENTS_PATHS[0]}"

    def _scrape_events(self, page: "Page", events_url: str) -> list[dict]:
        """
        Deep Scraper: Quét toàn bộ các Frame và Table để lấy sự cố.

        KHÔNG bọc try/except toàn thân: lỗi điều hướng và lỗi evaluate ở frame
        chính phải nổi lên cho _poll_once/_run_loop đóng phiên và đăng nhập lại.
        Nuốt lỗi ở đây khiến mỗi lượt quét trả [] trong khi cửa sổ trình duyệt đã
        chết mà trạng thái vẫn báo "🟢 Đã kết nối".
        """
        if page.url != events_url:
            page.goto(events_url, wait_until="domcontentloaded", timeout=15000)
        else:
            # Đang ở đúng trang thì phải TẢI LẠI: nếu chỉ đọc lại DOM cũ, sự kiện
            # mới và việc hết phiên sẽ không bao giờ được nhìn thấy.
            page.reload(wait_until="domcontentloaded", timeout=15000)

        # Điều hướng xong vẫn ở trang login ⇒ phiên đã hết hạn
        if "login" in page.url.lower():
            raise SessionExpiredError("Phiên SolarWinds đã hết hạn")

        # Hàm JS dùng chung để quét trong một Frame/Document
        js_script = """
                () => {
                    const results = [];
                    // Selector cực rộng để không bỏ sót bất kỳ bảng nào
                    const rows = document.querySelectorAll('tr, .sw-grid-row, .gv-row, .event-row');

                    rows.forEach(row => {
                        const cells = row.querySelectorAll('td');
                        if (cells.length < 2) return;

                        let timeTxt = "";
                        let msgTxt = "";
                        let nodeTxt = "";

                        cells.forEach(cell => {
                            const txt = (cell.innerText || "").trim();
                            if (!txt) return;

                            // Tìm thời gian (hỗ trợ dd/mm/yyyy h:mm CH/SA)
                            if (!timeTxt && /\\d{1,2}[/-]\\d{1,2}[/-]\\d{4}/.test(txt)) {
                                timeTxt = txt;
                                return;
                            }

                            if (txt.length > msgTxt.length) {
                                msgTxt = txt;
                                const link = cell.querySelector('a');
                                if (link && !nodeTxt) nodeTxt = link.innerText.trim();
                            }
                        });

                        if (timeTxt && msgTxt && msgTxt.length > 5) {
                            if (!nodeTxt) {
                                const parts = msgTxt.split(' - ');
                                nodeTxt = parts.length > 1 ? parts[0].trim() : "Unknown";
                            }
                            results.push({ time: timeTxt, node: nodeTxt, message: msgTxt });
                        }
                    });
                    return results;
                }
            """

        raw_events = []
        # 1. Quét Frame chính — lỗi ở đây phải ném ra ngoài
        main_events = page.evaluate(js_script)
        if main_events:
            raw_events.extend(main_events)

        # 2. Quét tất cả các Iframes (lỗi ở iframe con vẫn bỏ qua như cũ)
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            try:
                frame_events = frame.evaluate(js_script)
                if frame_events:
                    raw_events.extend(frame_events)
            except Exception:
                pass

        # Số hàng thô đọc được ở lượt này (warm-up dựa vào đây để biết trang đã tải xong)
        self._last_row_count = len(raw_events)

        # 3. Hậu xử lý & Filter
        import filters.event_filter as ef
        final_events = []
        seen = set()
        accepted_count = 0
        rejected_count = 0

        for ev in raw_events:
            t = ev.get("time", "")
            m = ev.get("message", "")
            n = ev.get("node", "")

            fp    = f"{t}|{n}|{m}"
            etype = ef.EventFilter.classify(m)

            if fp in seen:
                rejected_count += 1
            elif any(b.lower() in n.lower() for b in ef.EventFilter.node_blacklist):
                rejected_count += 1
            elif ef.EventFilter.node_whitelist and not any(w.lower() in n.lower() for w in ef.EventFilter.node_whitelist):
                rejected_count += 1
            elif any(k.lower() in m.lower() for k in ef.EventFilter.keyword_blacklist):
                rejected_count += 1
            elif not etype:
                rejected_count += 1
            else:
                seen.add(fp)
                ev["event_type"] = etype
                final_events.append(ev)
                accepted_count += 1

        # Log tóm tắt (không có nội dung nhạy cảm)
        print(f"[Scraper] Poll: {len(raw_events)} hàng | +{accepted_count} chấp nhận | -{rejected_count} lọc")
        return final_events

    def _deduplicate(self, events: list[dict]) -> list[dict]:
        """Lọc ra các event chưa thấy trong phiên làm việc này."""
        new_events = []
        for ev in events:
            fingerprint = self._event_fingerprint(ev)
            if fingerprint not in self._last_event_ids:
                self._remember_fingerprint(fingerprint)
                new_events.append(ev)

        return new_events

    @staticmethod
    def _event_fingerprint(event: dict) -> str:
        """Tạo khóa ổn định cho một dòng event SolarWinds."""
        return f"{event.get('time','')}|{event.get('node','')}|{event.get('message','')[:60]}"

    @staticmethod
    def _order_oldest_first(events: list[dict]) -> list[dict]:
        """
        Sắp xếp event theo thời gian cũ → mới.

        Trang SolarWinds mặc định xếp mới nhất lên đầu. Nếu không parse được thời
        gian của mọi sự kiện thì giữ nguyên thứ tự trang trả về (an toàn hơn là
        đoán bừa). Khi parse được hết: thấy phần tử đầu >= phần tử cuối thì coi
        như trang xếp mới trước và đảo lại, rồi sắp xếp ổn định tăng dần.
        """
        if not events:
            return list(events)

        times = [_parse_event_time(ev.get("time", "")) for ev in events]
        if any(t is None for t in times):
            return list(events)

        ordered_events = list(events)
        if times[0] >= times[-1]:
            ordered_events.reverse()
            times.reverse()

        paired = sorted(zip(times, ordered_events), key=lambda pair: pair[0])
        return [event for _, event in paired]

    def _remember_fingerprint(self, fingerprint: str):
        self._last_event_ids.add(fingerprint)
        self._last_event_order.append(fingerprint)
        while len(self._last_event_order) > _MAX_FINGERPRINTS:
            stale = self._last_event_order.popleft()
            self._last_event_ids.discard(stale)

    def _enqueue_new_events(self, events: list[dict]):
        """Đưa event mới vào hàng đợi để không mất khi một poll vượt giới hạn batch."""
        # Trang SolarWinds xếp mới nhất lên đầu, nhưng phải xử lý cũ trước mới sau
        # (Down rồi Up trong cùng lượt quét không được đảo ngược thứ tự).
        for event in self._order_oldest_first(events):
            fingerprint = self._event_fingerprint(event)
            if fingerprint in self._last_event_ids or fingerprint in self._pending_event_ids:
                continue
            self._pending_events.append((fingerprint, event))
            self._pending_event_ids.add(fingerprint)

        # Không raise ở đây: raise sẽ bay lên _run_playwright_session, đóng browser
        # context và buộc toàn phiên phải đăng nhập lại — nếu backlog cứ lặp lại,
        # scraper sẽ rơi vào crash-loop (mất kết nối liên tục) đúng vào lúc đang
        # dồn cảnh báo, tức là mất cảnh báo nặng hơn. Thay vào đó bỏ các event CŨ
        # NHẤT trong hàng đợi (đã chờ lâu nhất) để giữ chỗ cho cảnh báo mới hơn.
        dropped = 0
        while len(self._pending_events) > _MAX_PENDING_EVENTS:
            stale_fp, _ = self._pending_events.popleft()
            self._pending_event_ids.discard(stale_fp)
            dropped += 1
        if dropped:
            print(
                f"[Scraper] ⚠️ Hàng đợi vượt {_MAX_PENDING_EVENTS} event; "
                f"đã bỏ {dropped} event cũ nhất để tránh crash-loop mất cảnh báo mới."
            )

    def _take_pending_events(self, limit: int) -> list[dict]:
        """Lấy một batch khỏi hàng đợi và chỉ lúc này mới đánh dấu đã phát."""
        batch = []
        while self._pending_events and len(batch) < max(1, int(limit)):
            fingerprint, event = self._pending_events.popleft()
            self._pending_event_ids.discard(fingerprint)
            self._remember_fingerprint(fingerprint)
            batch.append(event)
        return batch
