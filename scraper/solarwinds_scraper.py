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
from datetime import datetime, timedelta
from typing import Optional, Callable

# Playwright sẽ được import lazy để tránh lỗi nếu chưa cài
_playwright_available = False
try:
    from playwright.sync_api import sync_playwright, Page, Browser, Playwright
    _playwright_available = True
except ImportError:
    pass

# Thư mục gốc để đặt logs/: bản đóng gói thì nằm cạnh file exe (cùng chỗ với nhật ký
# sự cố), để người vận hành lấy được scraper_session.log mà không phải vào _internal.
if getattr(sys, 'frozen', False):
    BASE_PATH = os.path.dirname(sys.executable)
else:
    BASE_PATH = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Số event tối đa emit ra UI trong 1 lần poll (tránh flood)
_MAX_NEW_EVENTS_PER_POLL = 20
_MAX_FINGERPRINTS = 5000
_MAX_PENDING_EVENTS = 10000

# ── Chống phát lại event CŨ khi SolarWinds in lệch phút ───────────────────────
# Trang Events đôi lúc in LẠI một event đã có với phút lệch đi 1 (đồng hồ
# SolarWinds lệch với máy). Dấu vân tay chứa nguyên chuỗi giờ nên bản in lại bị
# coi là mới ⇒ kêu chuông cho sự kiện đã xảy ra nhiều giờ trước. Chỉ coi là phát
# lại khi ĐỦ CẢ HAI điều kiện dưới đây — một mình tuổi của event KHÔNG đủ để bỏ.
_REPLAY_TIME_TOLERANCE_MINUTES = 2    # (a) giờ lệch không quá ngần này so với bản đã thấy
_REPLAY_STALE_MINUTES = 10            # (b) cũ hơn giờ MỚI NHẤT từng thấy ít nhất ngần này
# Cả hai quy tắc trên CHỈ áp cho câu PHỤC HỒI (`EventFilter.is_recovery_type`): bỏ oan
# một câu sự cố (Down) là mất tiếng cảnh báo, mà mốc giờ so sánh có thể sai.
# Hàng có giờ ở TƯƠNG LAI quá ngần này so với lượt quét (ngày/tháng mơ hồ hiểu ngược,
# hoặc đồng hồ thiết bị sai) KHÔNG được dùng làm mốc để xét bỏ event: mốc vọt lên tương
# lai thì mọi event THẬT sau đó bị coi là "cũ hiện lại" và bị bỏ trong im lặng.
_FUTURE_MARKER_TOLERANCE_MINUTES = 5
_MAX_FUTURE_MARKER_LOGS = 500         # trần số chuỗi giờ tương lai ghi log mỗi phiên
_FUTURE_MARKER_LOG_PREFIX = "Mốc giờ tương lai không dùng để xét bỏ event:"
_MARKER_PULLED_BACK_LOG_PREFIX = "Mốc giờ đáng tin đang ở tương lai, kéo về hiện tại:"
# Giới hạn bộ nhớ chỉ mục phụ (node + 60 ký tự đầu của câu → mốc giờ đã thấy),
# cùng kiểu với _MAX_FINGERPRINTS: quá hạn thì bỏ mốc cũ nhất.
_MAX_SEEN_EVENT_TIMES = _MAX_FINGERPRINTS
_MAX_TIMES_PER_EVENT_KEY = 8          # mỗi node+câu chỉ giữ vài mốc gần nhất

# ── Một node đang Down KHÔNG thể Down lại khi chưa có Up ──────────────────────
# Trang Events in LẠI cùng một sự cố NODE_DOWN với phút lệch 1 (làm tròn giây /
# trang tải lại); dấu vân tay có chứa giờ nên bản in lại thành "event mới" ⇒ nhật ký
# hai hàng, hai lần chuông, bộ đếm tăng hai. Quy tắc nghiệp vụ: hàng NODE_DOWN thứ
# hai của CÙNG node, MUỘN HƠN hàng trước không quá ngần này (so theo GIỜ TRÊN HÀNG
# sự kiện) mà giữa hai hàng KHÔNG có NODE_UP của node đó, là bản trùng của cùng sự cố
# ⇒ gộp, không báo. Quá ngần này mà vẫn chưa thấy Up ⇒ vẫn là sự cố MỚI (phòng câu Up
# bị mất — xem task-30/31/32). Có NODE_UP ở giữa ⇒ lần Down sau là rớt lại THẬT, luôn
# báo dù cách bao lâu.
_NODE_DOWN_DUPLICATE_WINDOW_MINUTES = 5
_NODE_DOWN_DUPLICATE_LOG_PREFIX = (
    "Gộp bản trùng NODE_DOWN của node đang Down (chưa có Up):"
)
# Bộ nhớ trạng thái "node đang Down" có cùng kiểu giới hạn với _MAX_FINGERPRINTS.
_MAX_NODE_DOWN_STATES = _MAX_FINGERPRINTS

# Số lượt quét trống liên tiếp tối đa trong lúc warm-up trước khi coi trang là trống thật
_MAX_EMPTY_WARMUPS = 3

# ── Ngưỡng lỗi tạm thời ──────────────────────────────────────────────────────
# Lỗi tạm thời (timeout, mạng, điều hướng hỏng) KHÔNG đóng trình duyệt: thử lại
# trên chính trang đó ở lượt sau. Chỉ khi lỗi kéo dài liên tục quá ngưỡng dưới
# đây mới dựng lại trình duyệt (theo phút, không theo số lượt — mạng OT chậm làm
# số lượt rất khác nhau giữa các máy).
_REBUILD_AFTER_FAILURE_SECONDS = 15 * 60
# Giãn thời gian giữa các lượt thử lại khi đang lỗi (giây), nhân đôi dần tới trần.
_RETRY_BACKOFF_BASE_SECONDS = 5
_RETRY_BACKOFF_MAX_SECONDS = 60
# Nhịp dò trạng thái trang login trong lúc chờ người dùng đăng nhập thủ công (giây).
_MANUAL_LOGIN_PROBE_SECONDS = 1.0
# Chờ trước khi MỞ LẠI trình duyệt sau khi một phiên kết thúc vì lỗi (giây).
_RELAUNCH_BACKOFF_BASE_SECONDS = 10
_RELAUNCH_BACKOFF_MAX_SECONDS = 300

# ── Log chẩn đoán phiên ──────────────────────────────────────────────────────
# Cùng quy ước thư mục logs/ như alerts/audio_alert.py (audio_diagnostic.log).
LOG_DIR_NAME = "logs"
SESSION_LOG_NAME = "scraper_session.log"
_LOG_MAX_BYTES = 1024 * 1024   # 1 MB → xoay vòng 1 file cũ (.1)

# ── Câu KHÔNG nhận diện được ─────────────────────────────────────────────────
# Hàng mà `EventFilter.classify` trả None hiện bị bỏ không dấu vết, nên không ai biết
# dạng câu sự cố nào đang bị sót. Ghi mỗi DẠNG câu MỘT lần mỗi phiên vào
# logs/unclassified_events.log (cùng thư mục và cùng kiểu xoay vòng 1 MB như log phiên).
UNCLASSIFIED_LOG_NAME = "unclassified_events.log"
_MAX_UNCLASSIFIED_PATTERNS = 2000     # trần số dạng câu ghi được trong một phiên
_DIGIT_RUN_RE = re.compile(r"\d+")    # khoá chống trùng: mọi cụm chữ số → "#"

# ── Trang đọc được 0 hàng mà trạng thái vẫn xanh ─────────────────────────────
# Sau warm-up, đã từng đọc được hàng mà 3 lượt quét THÀNH CÔNG liên tiếp đọc 0 hàng
# ⇒ trang có vấn đề (thu nhỏ cửa sổ, đóng tab, bảng đổi cấu trúc) chứ không phải
# "đã kết nối". Báo 🟠 một lần, không ném lỗi và không dựng lại trình duyệt.
_EMPTY_ROW_ALERT_ROUNDS = 3
_EMPTY_ROW_STATUS = "🟠 Không đọc được hàng nào từ trang Events — kiểm tra cửa sổ SolarWinds"

# ── Trạng thái giám sát CÓ CẤU TRÚC (giao diện đọc qua get_health) ────────────
# Chuỗi `_set_status` chỉ để hiển thị (có emoji, đổi câu chữ tuỳ chỗ) nên giao diện
# không thể suy ra "đang mất giám sát" từ đó. Các hằng dưới đây là hợp đồng dữ liệu
# cho `get_health()["state"]`; đổi giá trị ở đây là đổi hợp đồng với giao diện.
MONITOR_STOPPED       = "stopped"        # chưa chạy / đã dừng theo yêu cầu
MONITOR_STARTING      = "starting"       # đang mở trình duyệt, chưa tới bước đăng nhập
MONITOR_WAITING_LOGIN = "waiting_login"  # chờ đăng nhập (lần đầu, hoặc lại sau khi hết phiên)
MONITOR_CONNECTED     = "connected"      # lượt quét gần nhất thành công và đọc được trang
MONITOR_RETRYING      = "retrying"       # lượt quét / mở trang Events lỗi, đang thử lại
MONITOR_NO_ROWS       = "no_rows"        # quét thành công nhưng chuỗi "không đọc được hàng nào"
MONITOR_STATES = (
    MONITOR_STOPPED, MONITOR_STARTING, MONITOR_WAITING_LOGIN,
    MONITOR_CONNECTED, MONITOR_RETRYING, MONITOR_NO_ROWS,
)


class SessionExpiredError(Exception):
    """Phiên SolarWinds đã hết hạn (bị đá về trang login) — phải đăng nhập lại."""


class PageDeadError(Exception):
    """Trang/context/trình duyệt đã chết thật — chỉ khi đó mới được dựng lại."""


class BrowserRestartRequired(Exception):
    """Lỗi tạm thời kéo dài quá ngưỡng phút — dựng lại trình duyệt kèm lý do."""


class LoginFailedError(Exception):
    """Chưa đăng nhập được (auto sai credentials, form đổi...) — lỗi tạm thời."""


# Dấu hiệu Playwright báo target/trình duyệt đã chết thật (khác timeout/mạng chậm).
_DEAD_TARGET_MARKERS = (
    "target page, context or browser has been closed",
    "target closed",
    "browser has been closed",
    "page has been closed",
    "context or browser has been closed",
    "has been closed",
    "connection closed",
    "browser closed",
    "page crashed",
    "target crashed",
)

# URL kèm query string trong thông báo lỗi (Playwright chèn URL vào message) — phải cắt bỏ
# trước khi ghi log: log không được chứa query string.
_URL_WITH_QUERY_RE = re.compile(r"(?P<url>[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s\"'<>)]*)\?[^\s\"'<>)]*")


# Các định dạng thời gian SolarWinds Orion có thể trả về.
# KHÔNG thử tuần tự rồi lấy cái khớp đầu tiên: chuỗi như "10/12/2026 5:55 AM" hiểu
# được theo CẢ HAI thứ tự ngày/tháng, mà thử %d/%m trước thì "10/12/2026" thành
# 10 tháng 12, còn "10/14/2026" (ngày in kiểu Mỹ trên trang thật) lại thành 14
# tháng 10 — thứ tự cũ→mới sai quanh ngày 12→13 và mốc "mới nhất" bị kẹt ở tương
# lai. Vì vậy mọi định dạng hiểu được đều được thử, rồi chọn cách hiểu GẦN giờ hiện
# tại của máy nhất (`_parse_event_time`); chỉ một cách hiểu hợp lệ thì dùng cách đó.
_DAY_FIRST_DATE_FORMATS = ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y")
_MONTH_FIRST_DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y")
_ISO_DATE_FORMATS = ("%Y-%m-%d",)
_DATE_FORMATS = _DAY_FIRST_DATE_FORMATS + _MONTH_FIRST_DATE_FORMATS + _ISO_DATE_FORMATS
_TIME_FORMATS = ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p")
_EVENT_TIME_FORMATS = tuple(f"{date} {clock}" for date in _DATE_FORMATS for clock in _TIME_FORMATS)

# Ngày ở đầu chuỗi ô thời gian: JS trong `_scrape_events` nhận diện ô giờ bằng cùng
# hình dạng này (ô phải ngắn và BẮT ĐẦU bằng ngày), không phải ô nào chứa ngày.
# Giờ hiện tại của máy, cập nhật mỗi lượt quét: mọi lần đọc giờ trong CÙNG một lượt
# phải phân vân theo cùng một mốc, nếu không thứ tự cũ→mới có thể đảo giữa chừng.
_REFERENCE_NOW: Optional[datetime] = None
# (chuỗi gốc → (kết quả, mọi cách hiểu đã thử, mốc giờ lúc phân vân)): chuỗi mơ hồ
# phải được phân vân lại khi mốc giờ đổi, chuỗi rõ ràng thì dùng lại kết quả.
_PARSED_TIME_CACHE = {}
_MAX_PARSED_EVENT_TIMES = _MAX_FINGERPRINTS


def _normalize_message(text) -> str:
    """Gộp mọi khoảng trắng/xuống dòng trong câu thông báo thành một dấu cách.

    Câu lấy từ DOM có thể còn xuống dòng và khoảng trắng thừa; không gộp thì dấu
    vân tay đổi theo cách trang xuống dòng, còn câu thì bị cắt chỗ khác nhau.
    """
    return " ".join(str(text or "").split())


def _current_reference_now() -> datetime:
    """Mốc giờ hiện tại để phân vân ngày/tháng: giờ máy, hoặc mốc do test tiêm vào."""
    return _REFERENCE_NOW if _REFERENCE_NOW is not None else datetime.now()


def _set_reference_now(now: Optional[datetime] = None) -> datetime:
    """Chốt mốc giờ hiện tại cho lượt quét này (test có thể tiêm `now`)."""
    global _REFERENCE_NOW
    _REFERENCE_NOW = now if now is not None else datetime.now()
    return _REFERENCE_NOW


def _clear_time_reference(now: Optional[datetime] = None):
    """Bỏ mốc giờ của phiên trước (mốc cũ lệch nhiều thì không còn đáng tin)."""
    global _REFERENCE_NOW
    if now is None or _REFERENCE_NOW is None:
        _REFERENCE_NOW = None
    elif abs((now - _REFERENCE_NOW).total_seconds()) > 60:
        _REFERENCE_NOW = None


def _event_time_formats(value: str):
    """Các định dạng có thể khớp chuỗi: cố đúng hình dạng chuỗi trước cho rẻ."""
    date_part = value.split(" ", 1)[0]
    for date_format in _DATE_FORMATS:
        try:
            datetime.strptime(date_part, date_format)
        except ValueError:
            continue
        if " " not in value:
            yield date_format
            continue
        for clock_format in _TIME_FORMATS:
            yield f"{date_format} {clock_format}"


def _parse_with_format(value: str, time_format: str) -> Optional[datetime]:
    try:
        return datetime.strptime(value, time_format)
    except ValueError:
        return None


def _resolve_ambiguity(parsed: list, reference: datetime):
    """Chọn cách hiểu GẦN mốc giờ hiện tại nhất; chỉ một cách hiểu thì dùng cách đó.

    `parsed` xếp theo `_DATE_FORMATS`: ngày/tháng trước, tháng/ngày sau, ISO cuối.
    ISO đã là một cách hiểu duy nhất nên gặp ISO là dừng; nếu không, cách hiểu
    ngày/tháng (khớp được) luôn được xét trước cách hiểu tháng/ngày.
    """
    best_when, best_format = parsed[0]
    if best_format.split(" ", 1)[0] in _ISO_DATE_FORMATS:
        return parsed[0]
    for when, time_format in parsed[1:]:
        if time_format.split(" ", 1)[0] in _ISO_DATE_FORMATS:
            break
        if abs(when - reference) < abs(best_when - reference):
            best_when, best_format = when, time_format
    return best_when, best_format


def _is_unambiguous_format(parsed: list) -> bool:
    """True khi chuỗi chỉ hiểu được theo MỘT thứ tự ngày/tháng.

    Mọi định dạng khớp được của cùng một chuỗi chỉ khác nhau ở thứ tự ngày/tháng
    (một thứ tự không khớp thì đã không nằm trong `parsed`), nên chỉ cần đếm.
    """
    return len({time_format.split(" ", 1)[0] for _, time_format in parsed}) <= 1


def _parse_event_time(text, now: Optional[datetime] = None) -> Optional[datetime]:
    """Đổi chuỗi thời gian của SolarWinds thành datetime, None nếu không hiểu.

    `now` (mặc định: giờ hiện tại của máy) là mốc để phân vân khi chuỗi hiểu được
    theo cả ngày/tháng lẫn tháng/ngày — chọn cách hiểu gần mốc đó nhất. Chuỗi như
    "13/10/2026 07:11" chỉ có một cách hiểu nên luôn ra 13 tháng 10.
    """
    if not text:
        return None
    value = str(text).strip()
    if not value:
        return None
    # SolarWinds dùng hậu tố tiếng Việt: SA = AM, CH = PM
    value = re.sub(r"\bSA\b", "AM", value, flags=re.IGNORECASE)
    value = re.sub(r"\bCH\b", "PM", value, flags=re.IGNORECASE)

    reference = now if now is not None else _current_reference_now()
    cached = _PARSED_TIME_CACHE.get(value)
    if cached is not None:
        cached_when, cached_parsed, cached_reference = cached
        # Chuỗi chỉ hiểu được một cách thì cách hiểu không phụ thuộc mốc giờ.
        if cached_reference == reference or _is_unambiguous_format(cached_parsed):
            return cached_when

    parsed = []
    for time_format in _event_time_formats(value):
        when = _parse_with_format(value, time_format)
        if when is not None:
            parsed.append((when, time_format))
    if not parsed:
        return None
    when, _ = _resolve_ambiguity(parsed, reference)

    # Nhớ lại cách phân vân: chuỗi rõ ràng dùng lại kết quả, chuỗi mơ hồ chỉ dùng
    # lại khi mốc giờ chưa đổi (nếu không, cách hiểu phải được xét lại theo mốc mới).
    if len(_PARSED_TIME_CACHE) > _MAX_PARSED_EVENT_TIMES:
        _PARSED_TIME_CACHE.clear()
    _PARSED_TIME_CACHE[value] = (when, parsed, reference)
    return when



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
        self._seen_event_times: dict = {}  # node|message[:60] → các mốc giờ đã thấy
        self._event_time_order = deque()   # (khóa, mốc giờ) theo thứ tự thêm — giới hạn bộ nhớ
        self._latest_event_time: Optional[datetime] = None  # giờ MỚI NHẤT ĐỌC ĐƯỢC trên trang
        # Mốc giờ ĐÁNG TIN để xét bỏ event (hai quy tắc chống phát lại đọc mốc này):
        # KHÔNG nhận hàng ở tương lai quá `_FUTURE_MARKER_TOLERANCE_MINUTES`, và mốc cũ
        # ở tương lai thì bị kéo về hiện tại. `_latest_event_time` ở trên chỉ là con số
        # "mới nhất đọc được" (kể cả hàng có giờ vô lý) để chẩn đoán.
        self._latest_trusted_event_time: Optional[datetime] = None
        # Mốc giờ ĐÁNG TIN tính tới HẾT lượt quét TRƯỚC: dùng để nhận ra hàng mới xuất
        # hiện với giờ cũ hơn hẳn mốc đó (event cũ chen vào quá khứ).
        self._prev_latest_event_time: Optional[datetime] = None
        # Chuỗi giờ tương lai đã ghi log (mỗi chuỗi một lần/phiên — chống spam log).
        self._future_marker_logged: set = set()
        self._future_marker_log_order = deque()
        # node (đã chuẩn hoá) → giờ TRÊN HÀNG của NODE_DOWN gần nhất còn "đang Down"
        # (chưa có NODE_UP). Dùng để gộp bản in lại NODE_DOWN lệch phút — xem
        # `_NODE_DOWN_DUPLICATE_WINDOW_MINUTES`.
        self._node_down_since: dict = {}
        self._consecutive_errors = 0
        self._is_first_poll = True   # Lần poll đầu chỉ warm-up, không emit events
        self._browser_tmpdir: Optional[str] = None   # Ephemeral browser temp dir
        self._poll_failures = 0      # Số lượt quét lỗi liên tiếp
        self._last_poll_ok: Optional[float] = None   # epoch giây của lượt quét thành công gần nhất
        self._last_row_count = 0     # Số hàng thô đọc được ở lượt quét gần nhất
        self._empty_warmups = 0      # Số lượt warm-up trả 0 hàng liên tiếp
        self._first_failure_at: Optional[float] = None  # epoch giây lỗi đầu tiên của chuỗi lỗi hiện tại
        self._manual_login_probe_s = _MANUAL_LOGIN_PROBE_SECONDS  # nhịp dò trang login (test ghi đè)

        # ── Log chẩn đoán phiên — cùng quy ước thư mục logs/ như audio_alert.py ──
        self._log_dir  = os.path.join(BASE_PATH, LOG_DIR_NAME)
        self._log_file = os.path.join(self._log_dir, SESSION_LOG_NAME)
        self._log_lock = threading.Lock()
        self._unclassified_file = os.path.join(self._log_dir, UNCLASSIFIED_LOG_NAME)
        self._unclassified_lock = threading.Lock()
        self._unclassified_patterns: set = set()   # dạng câu đã ghi (mỗi dạng một lần/phiên)

        # Trang có vấn đề mà trạng thái vẫn xanh: đếm lượt quét THÀNH CÔNG đọc 0 hàng.
        self._saw_rows = False           # đã từng đọc được ít nhất một hàng chưa
        self._empty_row_rounds = 0       # số lượt thành công liên tiếp đọc 0 hàng
        self._empty_row_alerted = False  # đã báo 🟠 cho chuỗi 0 hàng hiện tại chưa

        # ── Trạng thái giám sát có cấu trúc — giao diện đọc qua get_health() ──
        # Đồng hồ tiêm được để test (mốc thời gian epoch giây của LẦN ĐỔI trạng thái).
        self._clock: Callable[[], float] = time.time
        self._monitor_lock = threading.Lock()
        self._monitor_state = MONITOR_STOPPED
        self._monitor_state_since: float = float(self._clock())
        self._monitor_reason = "chưa chạy"
        # True khi đang chờ đăng nhập vì HẾT PHIÊN (không phải lần đăng nhập đầu).
        self._session_expired = False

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
        self._first_failure_at = None
        self._last_poll_ok = None
        self._empty_warmups = 0
        self._last_event_ids.clear() # Reset fingerprint cache
        self._last_event_order.clear()
        # Chỉ mục phụ chống phát lại có CÙNG vòng đời phiên với _last_event_ids:
        # chỉ xoá ở đây (start), KHÔNG xoá khi đăng nhập lại hay dựng lại trình duyệt.
        self._seen_event_times.clear()
        self._event_time_order.clear()
        self._latest_event_time = None
        self._latest_trusted_event_time = None
        self._prev_latest_event_time = None
        self._future_marker_logged.clear()
        self._future_marker_log_order.clear()
        # Trạng thái "node đang Down" có cùng vòng đời PHIÊN với chỉ mục phụ: mở
        # phiên mới thì node phải được xét lại từ đầu (warm-up sẽ nạp lại từ trang).
        self._node_down_since.clear()
        _clear_time_reference()           # mốc giờ của phiên trước không dùng lại
        self._pending_events.clear()
        self._pending_event_ids.clear()
        # Trần 2000 dạng câu không nhận diện được là trần CỦA PHIÊN: mở phiên mới thì
        # mọi dạng câu gặp lại phải được ghi lại từ đầu.
        self._unclassified_patterns.clear()
        self._saw_rows = False
        self._empty_row_rounds = 0
        self._empty_row_alerted = False
        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name="SCADAScraper"
        )
        self._thread.start()
        self._is_running = True
        # Đã qua bước kiểm tra và chuẩn bị: từ đây là "đang mở trình duyệt".
        self._set_monitor_state(MONITOR_STARTING, "đang mở trình duyệt")
        self._session_log(
            f"Bắt đầu phiên giám sát — login_mode={self.config.get('login_mode')}, "
            f"url={self._safe_url(self.config.get('url', ''))}"
        )
        return True

    def stop(self):
        """Dừng poll loop."""
        self._session_log("Yêu cầu dừng — sẽ đóng trình duyệt và xoá profile tạm")
        self._stop_event.set()
        self._set_status("stopping")
        self._set_monitor_state(MONITOR_STOPPED, "dừng theo yêu cầu")

    def is_running(self) -> bool:
        return self._is_running and not self._stop_event.is_set()

    def get_status(self) -> str:
        return self._status

    def get_health(self) -> dict:
        """Tình trạng sức khỏe của scraper để UI hiển thị.

        Chỉ ĐỌC (an toàn khi gọi từ luồng giao diện):
          - ``state``: một trong ``MONITOR_STATES`` — trạng thái giám sát có cấu trúc,
            không phải chuỗi hiển thị (``get_status()`` vẫn là chuỗi có emoji);
          - ``state_since``: epoch giây của LẦN ĐỔI trạng thái gần nhất (hai lượt lỗi
            liên tiếp giữ nguyên mốc này — chỉ đổi khi STATE đổi);
          - ``reason``: lý do ngắn đã qua ``_safe_text`` (không query string/mật khẩu);
          - ``session_expired``: True khi đang ``waiting_login`` vì HẾT PHIÊN.
        Các khoá cũ (``last_ok``, ``rows``, ``consecutive_failures``) giữ nguyên.
        """
        with self._monitor_lock:
            return {
                "last_ok": self._last_poll_ok,
                "rows": self._last_row_count,
                "consecutive_failures": self._poll_failures,
                "state": self._monitor_state,
                "state_since": self._monitor_state_since,
                "reason": self._monitor_reason,
                "session_expired": self._session_expired,
            }

    # ─── Internal ────────────────────────────────────────────────────────────

    def _set_status(self, status: str):
        self._status = status
        if self.on_status_change:
            try:
                self.on_status_change(status)
            except Exception:
                pass

    def _set_monitor_state(self, state: str, reason: str = "",
                           session_expired: bool = False):
        """Ghi trạng thái giám sát có cấu trúc (giao diện đọc qua `get_health`).

        `state_since` chỉ đổi khi STATE đổi: lượt lỗi thứ hai liên tiếp vẫn là
        "retrying" nên mốc thời gian giữ nguyên (giao diện không tưởng là vừa mới
        chuyển trạng thái). `reason` thì cập nhật mỗi lần để biết lượt lỗi mới nhất.
        Mọi lý do đều qua `_safe_text` (cắt query string) trước khi lưu.
        """
        now = float(self._clock())
        short_reason = self._safe_text(reason) if reason else ""
        with self._monitor_lock:
            if state != self._monitor_state:
                self._monitor_state = state
                self._monitor_state_since = now
            if short_reason:
                self._monitor_reason = short_reason
            self._session_expired = bool(session_expired)

    # ─── Log chẩn đoán phiên ─────────────────────────────────────────────────

    @staticmethod
    def _safe_url(url) -> str:
        """URL đã bỏ query string và fragment — không ghi query vào log."""
        text = str(url or "")
        return text.split("#", 1)[0].split("?", 1)[0]

    @staticmethod
    def _safe_text(text, limit: int = 120) -> str:
        """Thông báo lỗi đã cắt query string của mọi URL nhúng trong đó."""
        cleaned = _URL_WITH_QUERY_RE.sub(lambda m: m.group("url"), str(text or ""))
        return " ".join(cleaned.split())[:limit]  # gộp về một dòng (Playwright kèm "Call log:")

    def _rotate_session_log(self):
        """File log > 1 MB thì đổi tên thành scraper_session.log.1 (ghi đè bản cũ)."""
        try:
            if os.path.exists(self._log_file) and os.path.getsize(self._log_file) > _LOG_MAX_BYTES:
                backup = self._log_file + ".1"
                if os.path.exists(backup):
                    os.remove(backup)
                os.rename(self._log_file, backup)
        except Exception:
            pass

    def _session_log(self, message: str):
        """Ghi một dòng sự kiện phiên (có thời gian) vào logs/scraper_session.log.

        KHÔNG ghi mật khẩu, cookie hay query string — caller phải dùng _safe_url.
        """
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            print(f"[Scraper] {message}")
        except Exception:
            pass  # console không in được tiếng Việt (cp1252): không được làm hỏng phiên
        try:
            with self._log_lock:
                os.makedirs(self._log_dir, exist_ok=True)
                self._rotate_session_log()
                with open(self._log_file, "a", encoding="utf-8") as f:
                    f.write(f"[{stamp}] {message}\n")
        except Exception:
            pass

    # ─── Câu KHÔNG nhận diện được (dạng câu đang bị sót) ─────────────────────

    def _rotate_unclassified_log(self):
        """File > 1 MB thì đổi tên thành unclassified_events.log.1 (quy ước như log phiên)."""
        try:
            if (os.path.exists(self._unclassified_file)
                    and os.path.getsize(self._unclassified_file) > _LOG_MAX_BYTES):
                backup = self._unclassified_file + ".1"
                if os.path.exists(backup):
                    os.remove(backup)
                os.rename(self._unclassified_file, backup)
        except Exception:
            pass

    @staticmethod
    def _unclassified_pattern(message: str) -> str:
        """Khoá chống trùng của một DẠNG câu: mọi cụm chữ số đổi thành '#'.

        Nhờ vậy "… 9 milliseconds" và "… 12 milliseconds" (hay "2 members" và
        "3 members") là CÙNG một dạng câu, không sinh thêm dòng.
        """
        return _DIGIT_RUN_RE.sub("#", message)

    def _log_unclassified_event(self, event: dict):
        """Ghi câu KHÔNG nhận diện được — mỗi DẠNG câu một lần mỗi phiên.

        Không có dòng này thì không ai biết dạng câu sự cố nào đang bị bỏ sót. Mọi
        lỗi ghi file đều bị nuốt: ghi log chẩn đoán KHÔNG được làm hỏng lượt quét.
        """
        try:
            message = _normalize_message(event.get("message", ""))
            if not message:
                return
            pattern = self._unclassified_pattern(message)
            with self._unclassified_lock:
                if pattern in self._unclassified_patterns:
                    return
                if len(self._unclassified_patterns) >= _MAX_UNCLASSIFIED_PATTERNS:
                    return
                stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                os.makedirs(self._log_dir, exist_ok=True)
                self._rotate_unclassified_log()
                with open(self._unclassified_file, "a", encoding="utf-8") as f:
                    f.write(f"[{stamp}] {_normalize_message(event.get('time', ''))} | {message}\n")
                # Chỉ nhớ dạng câu SAU khi ghi được: lỗi ghi file thoáng qua thì lượt
                # sau còn cơ hội ghi lại dạng câu đó.
                self._unclassified_patterns.add(pattern)
        except Exception:
            pass

    # ─── Trang đọc được 0 hàng mà trạng thái vẫn xanh ────────────────────────

    def _track_row_read_health(self):
        """Báo khi trang không đọc được hàng nào nữa dù lượt quét KHÔNG lỗi.

        Cửa sổ SolarWinds bị thu nhỏ, tab bị đóng hay bảng Events đổi cấu trúc ⇒
        `_scrape_events` trả 0 hàng mà không ném lỗi, nên nếu chỉ nhìn trạng thái 🟢
        thì người vận hành tưởng vẫn đang giám sát. Sau warm-up, đã từng đọc được
        hàng mà `_EMPTY_ROW_ALERT_ROUNDS` lượt quét THÀNH CÔNG liên tiếp đọc 0 hàng ⇒
        `_EMPTY_ROW_STATUS` + một dòng log; đọc lại được hàng ⇒ trả về 🟢 + một dòng
        log. Mỗi chuỗi chỉ báo MỘT lần, không ném lỗi, không dựng lại trình duyệt.
        """
        if self._last_row_count > 0:
            self._saw_rows = True
        if self._is_first_poll:
            return   # còn warm-up: trang chưa tải xong là chuyện bình thường
        if self._last_row_count > 0:
            self._empty_row_rounds = 0
            if self._empty_row_alerted:
                self._empty_row_alerted = False
                self._set_status("🟢 Đã kết nối SolarWinds")
                self._session_log("Đọc lại được hàng từ trang Events — tiếp tục theo dõi")
            return
        if not self._saw_rows:
            return   # chưa từng đọc được hàng: trang vốn trống, không phải sự cố mới
        self._empty_row_rounds += 1
        if self._empty_row_rounds >= _EMPTY_ROW_ALERT_ROUNDS and not self._empty_row_alerted:
            self._empty_row_alerted = True
            self._set_status(_EMPTY_ROW_STATUS)
            self._session_log(
                "Không đọc được hàng nào từ trang Events — kiểm tra cửa sổ SolarWinds "
                f"({self._empty_row_rounds} lượt quét thành công liên tiếp)"
            )

    # ─── Phát hiện lỗi / hết phiên ───────────────────────────────────────────

    @staticmethod
    def _looks_like_dead_target(exc) -> bool:
        """True khi Playwright báo trang/context/trình duyệt đã chết thật."""
        message = str(exc).lower()
        return any(marker in message for marker in _DEAD_TARGET_MARKERS)

    @staticmethod
    def _page_is_dead(page) -> bool:
        """True khi đối tượng page đã bị đóng (chỉ khi đó mới dựng lại trình duyệt)."""
        is_closed = getattr(page, "is_closed", None)
        if not callable(is_closed):
            return False
        try:
            return bool(is_closed())
        except Exception:
            return True

    @staticmethod
    def _url_path(url) -> str:
        """Phần path của URL, đã bỏ query string/fragment và hạ chữ thường."""
        text = str(url or "").split("#", 1)[0].split("?", 1)[0]
        return text.rstrip("/").lower()

    @classmethod
    def _url_is_login_path(cls, url) -> bool:
        """True khi path của URL KẾT THÚC bằng /login.aspx (đúng trang login Orion).

        Không dùng phép 'login' in url: URL kiểu
        `.../Events.aspx?ReturnUrl=%2fOrion%2fLogin.aspx` không phải trang login.
        """
        return cls._url_path(url).endswith("/login.aspx")

    def _is_login_page(self, page) -> bool:
        """True khi đang thực sự ở trang đăng nhập Orion.

        Nhận biết bằng path kết thúc `Login.aspx`, hoặc bằng form đăng nhập
        (ô password) trong DOM. Không nhầm với URL chỉ chứa chữ 'login' ở query
        string hay ở tên node.
        """
        if self._url_is_login_path(getattr(page, "url", "")):
            return True
        try:
            return bool(page.evaluate("() => !!document.querySelector(\"input[type='password']\")"))
        except Exception:
            # Không đọc được DOM (trang đang chuyển/đã chết): coi như không phải trang login,
            # lượt quét sau sẽ tự phát hiện lỗi và xử lý theo đúng loại lỗi.
            return False

    # ─── Ngưỡng lỗi tạm thời ─────────────────────────────────────────────────

    def _record_failure(self, exc, phase: str = "quét"):
        """Ghi nhận một lỗi tạm thời: đếm, ghi log (loại + thông báo), báo status đang thử lại."""
        self._poll_failures += 1
        if self._first_failure_at is None:
            self._first_failure_at = time.time()
        detail = f"{type(exc).__name__}: {self._safe_text(exc)}"
        self._session_log(f"Lượt {phase} lỗi ({self._poll_failures} liên tiếp) — {detail}")
        self._set_status(
            f"🔴 Lỗi {phase} ({self._poll_failures}) — đang thử lại trên trang hiện tại: {detail[:80]}"
        )

    def _rebuild_window_elapsed(self) -> bool:
        """True khi chuỗi lỗi liên tục đã kéo dài quá ngưỡng phút ⇒ mới dựng lại trình duyệt."""
        if self._first_failure_at is None:
            return False
        return (time.time() - self._first_failure_at) >= _REBUILD_AFTER_FAILURE_SECONDS

    def _failure_backoff_seconds(self) -> int:
        """Giãn thời gian thử lại: 5s, 10s, 20s... tối đa 60s."""
        exponent = max(0, min(self._poll_failures - 1, 6))
        return min(_RETRY_BACKOFF_BASE_SECONDS * (2 ** exponent), _RETRY_BACKOFF_MAX_SECONDS)

    def _next_poll_delay(self) -> float:
        """Thời gian chờ tới lượt quét kế tiếp: nhịp thường, hoặc backoff khi đang lỗi."""
        if self._poll_failures:
            return float(self._failure_backoff_seconds())
        return float(self.config["poll_interval"])

    def _clear_failure_streak(self):
        """Lượt thành công: xoá chuỗi lỗi và mốc thời gian lỗi đầu tiên."""
        self._poll_failures = 0
        self._first_failure_at = None

    def _run_loop(self):
        """Vòng lặp chính: mở phiên trình duyệt, chỉ dựng lại khi thật sự cần."""
        while not self._stop_event.is_set():
            try:
                self._set_status("connecting")
                # Lần đầu của phiên = đang mở trình duyệt; sau một lỗi = đang dựng lại.
                self._set_monitor_state(
                    MONITOR_STARTING if self._consecutive_errors == 0 else MONITOR_RETRYING,
                    "đang mở trình duyệt" if self._consecutive_errors == 0
                    else f"dựng lại trình duyệt (lần {self._consecutive_errors})",
                )
                self._run_playwright_session()
                # Phiên kết thúc bình thường (stop_event) ⇒ thoát.
                if self._stop_event.is_set():
                    break
            except (PageDeadError, BrowserRestartRequired) as e:
                self._consecutive_errors += 1
                reason = f"{type(e).__name__}: {self._safe_text(e)}"
                self._session_log(f"Dựng lại trình duyệt — lý do: {reason}")
                self._set_status(f"🟠 Dựng lại trình duyệt để kết nối lại ({reason[:80]})")
                self._set_monitor_state(MONITOR_RETRYING, f"dựng lại trình duyệt — {reason}")
            except Exception as e:
                self._consecutive_errors += 1
                err_msg = f"🔴 Lỗi kết nối ({self._consecutive_errors}): {self._safe_text(e, 80)}"
                self._session_log(f"Lỗi mở phiên trình duyệt — {type(e).__name__}: {self._safe_text(e)}")
                self._set_status(err_msg)
                self._set_monitor_state(
                    MONITOR_RETRYING,
                    f"lỗi mở phiên trình duyệt ({self._consecutive_errors}): "
                    f"{type(e).__name__}: {self._safe_text(e)}",
                )

            if self._stop_event.is_set():
                break

            # Exponential backoff (tối đa 5 phút)
            wait = min(_RELAUNCH_BACKOFF_BASE_SECONDS * self._consecutive_errors,
                       _RELAUNCH_BACKOFF_MAX_SECONDS)
            self._session_log(f"Sẽ mở lại trình duyệt sau {wait} giây...")
            self._stop_event.wait(timeout=wait)

        self._is_running = False
        self._set_status("stopped")
        self._set_monitor_state(MONITOR_STOPPED, "vòng giám sát đã kết thúc")

    def _run_playwright_session(self):
        """Một phiên Playwright đầy đủ: launch → login → poll loop.

        Đăng nhập lại khi hết phiên diễn ra TRONG chính context này (xem
        `_run_session_loop`): không đóng/mở lại trình duyệt, không xoá profile.
        """
        # Tạo thư mục tạm ephemeral cho browser session
        self._browser_tmpdir = tempfile.mkdtemp(prefix="scada_browser_")
        self._clear_failure_streak()
        try:
            with sync_playwright() as pw:
                self._session_log(
                    f"Mở trình duyệt ({'ẩn' if self.config['login_mode'] == 'auto' else 'hiện'}, "
                    f"login_mode={self.config['login_mode']}, profile tạm)"
                )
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
                    self._run_session_loop(page)
                finally:
                    # ── Dọn dẹp: đóng context & browser trước khi xóa temp dir ──
                    try:
                        context.close()
                    except Exception:
                        pass
        finally:
            # Phiên thật sự kết thúc (dừng app hoặc lỗi hạ tầng): xoá profile tạm.
            self._cleanup_browser_temp()

    def _run_session_loop(self, page: "Page"):
        """Vòng đời trong MỘT context: đăng nhập → quét → đăng nhập lại khi hết phiên.

        Chỉ ném ra ngoài khi trang/context đã chết (PageDeadError) hoặc lỗi tạm thời
        kéo dài quá ngưỡng phút (BrowserRestartRequired) — tức là khi buộc phải dựng
        lại trình duyệt. Hết phiên thì đăng nhập lại ngay trong context này.
        """
        re_login = False
        while not self._stop_event.is_set():
            # ── Đăng nhập (lần đầu, hoặc ngay sau khi hết phiên) ──
            try:
                logged_in = self._login(page, re_login=re_login)
            except PageDeadError:
                raise
            except Exception as e:
                if self._looks_like_dead_target(e):
                    raise PageDeadError(f"Trình duyệt/trang đã đóng khi đăng nhập: {e}") from e
                self._record_failure(e, phase="đăng nhập")
                # Chưa vào được ⇒ vẫn đang ở bước chờ đăng nhập (kể cả auto-login
                # đang thử lại), KHÔNG phải lỗi lượt quét.
                self._set_monitor_state(
                    MONITOR_WAITING_LOGIN,
                    f"lỗi đăng nhập ({self._poll_failures} liên tiếp): {type(e).__name__}",
                    session_expired=re_login,
                )
                if self._rebuild_window_elapsed():
                    raise BrowserRestartRequired(
                        f"Lỗi đăng nhập liên tục quá {_REBUILD_AFTER_FAILURE_SECONDS // 60} phút"
                    )
                self._stop_event.wait(timeout=self._next_poll_delay())
                continue

            if not logged_in:
                return  # _stop_event đã bật trong lúc chờ người dùng đăng nhập

            self._consecutive_errors = 0
            self._clear_failure_streak()
            self._set_status("🟢 Đã kết nối SolarWinds")
            self._session_log("Đăng nhập xong" + (" (đăng nhập lại trong phiên cũ)" if re_login else ""))
            re_login = False

            try:
                events_url = self._find_events_page(page)
                self._poll_until_session_lost(page, events_url)
                return  # chỉ tới đây khi _stop_event đã bật
            except SessionExpiredError:
                if self._page_is_dead(page):
                    raise PageDeadError("Trang đã đóng trong khi phiên SolarWinds hết hạn")
                self._session_log(
                    f"Phát hiện hết phiên SolarWinds — URL: {self._safe_url(getattr(page, 'url', ''))}"
                )
                self._set_status("🟠 Phiên SolarWinds hết hạn — chờ đăng nhập lại")
                self._set_monitor_state(
                    MONITOR_WAITING_LOGIN,
                    "phiên SolarWinds hết hạn — chờ đăng nhập lại",
                    session_expired=True,
                )
                re_login = True
                continue

    def _poll_until_session_lost(self, page: "Page", events_url: str):
        """Quét liên tục trên trang hiện tại; chỉ thoát khi hết phiên hoặc phải dựng lại."""
        while not self._stop_event.is_set():
            self._poll_once(page, events_url)
            self._stop_event.wait(timeout=self._next_poll_delay())

    def _poll_once(self, page: "Page", events_url: str) -> list[dict]:
        """
        Một lượt quét: đọc dữ liệu, báo lỗi lên status và tự phục hồi.

        Lỗi tạm thời (timeout, mạng, điều hướng hỏng, evaluate ở frame chính lỗi)
        KHÔNG ném ra ngoài và KHÔNG đóng trình duyệt: ghi nhận, báo status "đang
        thử lại", rồi để lượt quét sau thử lại trên chính trang đó (có giãn thời gian).

        Chỉ ném ra ngoài khi:
          - phiên hết hạn thật (SessionExpiredError) ⇒ đăng nhập lại trong context này;
          - trang/context/trình duyệt đã chết (PageDeadError) ⇒ dựng lại trình duyệt;
          - lỗi tạm thời kéo dài quá _REBUILD_AFTER_FAILURE_SECONDS ⇒ dựng lại trình duyệt.
        """
        try:
            events = self._scrape_events(page, events_url)
        except SessionExpiredError:
            raise
        except Exception as e:
            if self._looks_like_dead_target(e) or self._page_is_dead(page):
                raise PageDeadError(f"Trang/trình duyệt đã đóng: {e}") from e
            self._record_failure(e, phase="quét")
            self._set_monitor_state(
                MONITOR_RETRYING,
                f"lỗi quét ({self._poll_failures} liên tiếp): {type(e).__name__}: {self._safe_text(e)}",
            )
            if self._rebuild_window_elapsed():
                raise BrowserRestartRequired(
                    f"Lỗi quét liên tục quá {_REBUILD_AFTER_FAILURE_SECONDS // 60} phút "
                    f"({self._poll_failures} lượt) — lần lỗi cuối: {type(e).__name__}"
                ) from e
            return []

        was_failing = self._poll_failures > 0
        failed_rounds = self._poll_failures
        self._clear_failure_streak()
        self._last_poll_ok = time.time()
        if was_failing:
            # Log hiện chỉ có dòng lỗi: không có dòng này thì không biết lúc nào hết lỗi.
            self._session_log(f"Quét lại bình thường sau {failed_rounds} lượt lỗi")
            self._set_status("🟢 Đã kết nối SolarWinds")
        # Lượt quét THÀNH CÔNG nhưng đọc 0 hàng: báo khi trang không còn đọc được nữa.
        self._track_row_read_health()
        # Trạng thái cấu trúc đi theo đúng kết luận của _track_row_read_health:
        # đang trong chuỗi 0 hàng (đã báo 🟠) ⇒ "no_rows", còn lại ⇒ "connected".
        if self._empty_row_alerted:
            self._set_monitor_state(
                MONITOR_NO_ROWS,
                "không đọc được hàng nào "
                f"({self._empty_row_rounds} lượt quét thành công liên tiếp)",
            )
        else:
            self._set_monitor_state(
                MONITOR_CONNECTED, f"lượt quét thành công — {self._last_row_count} hàng"
            )
        return self._handle_scrape_result(events)

    def _handle_scrape_result(self, events: list[dict]) -> list[dict]:
        """
        Xử lý kết quả một lượt quét: warm-up hoặc phát batch mới.

        Trả về batch đã phát (rỗng trong lúc warm-up).
        """
        # Giờ MỚI NHẤT của cả lượt quét phải biết TRƯỚC khi xét từng event: một
        # event chỉ bị coi là "cũ hiện lại" khi nó đã cũ hơn mốc này đủ xa.
        self._note_latest_event_time(events)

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
                self._session_log("Đóng phiên trình duyệt — đã xoá profile tạm")
            except Exception as e:
                print(f"[Scraper] Lỗi xóa temp dir: {e}")
            finally:
                self._browser_tmpdir = None

    def _nav_timeout(self) -> int:
        """Timeout điều hướng lấy theo config (mạng OT chậm cần 30 s, không phải 15 s)."""
        try:
            value = int(self.config.get("page_timeout") or 30000)
        except (TypeError, ValueError):
            value = 30000
        return max(5000, value)

    def _open_login_page(self, page: "Page", base_url: str):
        """Mở trang đăng nhập Orion trong context hiện tại."""
        try:
            page.goto(f"{base_url}{_LOGIN_PATHS[0]}", wait_until="domcontentloaded",
                      timeout=self._nav_timeout())
        except Exception as e:
            if self._looks_like_dead_target(e):
                raise PageDeadError(f"Không mở được trang login, trình duyệt đã đóng: {e}") from e
            # Đường dẫn login không đúng ⇒ thử root URL (SolarWinds tự chuyển về login)
            page.goto(base_url, wait_until="domcontentloaded", timeout=self._nav_timeout())

    def _login(self, page: "Page", re_login: bool = False) -> bool:
        """Đăng nhập vào SolarWinds TRONG context đang mở.

        Trả về True khi đã vào được (không còn ở trang login), False khi bị dừng
        giữa lúc chờ người dùng đăng nhập thủ công.
        """
        base_url = self.config["url"].rstrip("/")
        if self.config.get("login_mode") == "manual":
            return self._manual_login(page, base_url, re_login)
        return self._auto_login(page, base_url, re_login)

    def _manual_login(self, page: "Page", base_url: str, re_login: bool) -> bool:
        """Manual mode: đứng ở trang login chờ người dùng, KHÔNG tự đóng/mở lại."""
        if not self._is_login_page(page):
            self._open_login_page(page, base_url)

        if re_login:
            self._set_status("🟠 Phiên SolarWinds hết hạn — chờ đăng nhập lại")
            self._set_monitor_state(
                MONITOR_WAITING_LOGIN,
                "phiên SolarWinds hết hạn — chờ đăng nhập lại",
                session_expired=True,
            )
            self._session_log("Chờ người dùng đăng nhập lại trong cửa sổ đang mở (không mở cửa sổ mới)")
            try:
                page.bring_to_front()
            except Exception:
                pass
        else:
            self._set_status("⏳ Chờ đăng nhập thủ công...")
            self._set_monitor_state(
                MONITOR_WAITING_LOGIN, "chờ đăng nhập thủ công", session_expired=False
            )
            self._session_log("Manual mode: chờ người dùng đăng nhập trong cửa sổ vừa mở")
        print("[Scraper] Manual mode: Vui lòng đăng nhập trong cửa sổ trình duyệt đã mở.")
        return self._wait_for_manual_login(page)

    def _wait_for_manual_login(self, page: "Page") -> bool:
        """Vòng chờ đăng nhập thủ công: dừng được bằng _stop_event, chờ bao lâu cũng được."""
        probe_ms = max(1, int(self._manual_login_probe_s * 1000))
        while not self._stop_event.is_set():
            if self._page_is_dead(page):
                raise PageDeadError("Cửa sổ trình duyệt đã đóng khi đang chờ đăng nhập")
            if not self._is_login_page(page):
                return True
            # Phải chờ bằng lệnh của Playwright: API sync chỉ cập nhật page.url và trạng
            # thái đóng cửa sổ khi có lệnh chạy; chờ bằng _stop_event thì URL đứng yên mãi.
            try:
                page.wait_for_timeout(probe_ms)
            except Exception as e:
                if self._looks_like_dead_target(e) or self._page_is_dead(page):
                    raise PageDeadError(
                        f"Cửa sổ trình duyệt đã đóng khi đang chờ đăng nhập: {e}"
                    ) from e
                self._stop_event.wait(timeout=self._manual_login_probe_s)
        return False

    def _auto_login(self, page: "Page", base_url: str, re_login: bool) -> bool:
        """Auto mode: điền lại tài khoản trong context đang mở (không mở trình duyệt mới)."""
        if not self._is_login_page(page):
            self._open_login_page(page, base_url)

        self._set_status("🟠 Phiên SolarWinds hết hạn — đang đăng nhập lại" if re_login
                         else "⏳ Đang đăng nhập SolarWinds...")
        self._set_monitor_state(
            MONITOR_WAITING_LOGIN,
            "phiên SolarWinds hết hạn — đang đăng nhập lại" if re_login
            else "đang đăng nhập tự động",
            session_expired=re_login,
        )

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

        for sel in _SUBMIT_SELECTORS:
            try:
                if page.is_visible(sel, timeout=2000):
                    page.click(sel)
                    break
            except Exception:
                continue

        # Chờ điều hướng sau login (có thể trang load chậm)
        try:
            page.wait_for_load_state("load", timeout=20000)
        except Exception:
            pass

        if self._is_login_page(page):
            # Sai credentials / form đổi: lỗi TẠM THỜI — thử lại ở lượt sau trong
            # chính context này, không dựng lại trình duyệt.
            raise LoginFailedError("Đăng nhập thất bại. Kiểm tra credentials hoặc URL.")
        return True

    def _find_events_page(self, page: "Page") -> str:
        """Tìm URL trang Event Log."""
        base_url = self.config["url"].rstrip("/")
        for path in _EVENTS_PATHS:
            try:
                page.goto(f"{base_url}{path}", wait_until="domcontentloaded",
                          timeout=self._nav_timeout())
            except Exception as e:
                if self._looks_like_dead_target(e):
                    raise PageDeadError(f"Không mở được trang Events, trình duyệt đã đóng: {e}") from e
                # Lỗi tạm thời: thử đường dẫn kế tiếp, cùng phiên trình duyệt.
                self._session_log(
                    f"Không mở được {path} — {type(e).__name__}: {self._safe_text(e, 100)} (thử đường dẫn khác)"
                )
                self._set_monitor_state(
                    MONITOR_RETRYING,
                    f"lỗi mở trang Events ({type(e).__name__}: {self._safe_text(e)}) — thử đường dẫn khác",
                )
                continue

            if self._is_login_page(page):
                raise SessionExpiredError("Phiên SolarWinds đã hết hạn khi mở trang Events")
            try:
                title = page.title() or ""
            except Exception:
                title = ""
            if "404" not in title and "not found" not in title.lower():
                self._session_log(f"Đang dùng trang Events: {self._safe_url(getattr(page, 'url', ''))}")
                return page.url
        # Mặc định
        return f"{base_url}{_EVENTS_PATHS[0]}"

    def _scrape_events(self, page: "Page", events_url: str) -> list[dict]:
        """
        Deep Scraper: Quét toàn bộ các Frame và Table để lấy sự cố.

        KHÔNG bọc try/except toàn thân: lỗi điều hướng và lỗi evaluate ở frame
        chính phải nổi lên cho _poll_once xử lý (lỗi tạm thời ⇒ thử lại lượt sau
        trên chính trang này; trang chết ⇒ dựng lại trình duyệt). Nuốt lỗi ở đây
        khiến mỗi lượt quét trả [] trong khi cửa sổ trình duyệt đã chết mà trạng
        thái vẫn báo "🟢 Đã kết nối".
        """
        timeout = self._nav_timeout()
        if page.url != events_url:
            page.goto(events_url, wait_until="domcontentloaded", timeout=timeout)
        else:
            # Đang ở đúng trang thì phải TẢI LẠI: nếu chỉ đọc lại DOM cũ, sự kiện
            # mới và việc hết phiên sẽ không bao giờ được nhìn thấy.
            page.reload(wait_until="domcontentloaded", timeout=timeout)

        # Điều hướng xong vẫn ở ĐÚNG trang login Orion ⇒ phiên đã hết hạn.
        # Dùng path kết thúc Login.aspx hoặc form đăng nhập, KHÔNG dò chữ "login"
        # trong cả URL (sẽ nhầm với ReturnUrl=... và tên node như login-sw).
        if self._is_login_page(page):
            raise SessionExpiredError("Phiên SolarWinds đã hết hạn")

        # Hàm JS dùng chung để quét trong một Frame/Document.
        # LƯU Ý khi sửa: selector rộng 'tr' trả CẢ hàng bao ngoài của bảng lồng nhau;
        # đọc ô của hàng đó sẽ gom ô của mọi hàng con (ô chứa cả bảng bị nhận làm
        # "giờ", câu dài nhất trên trang bị nhận làm thông báo) và sinh ra event rác
        # đổi dấu vân tay mỗi lần trang đổi. Vì vậy: chỉ lấy hàng LÁ, chỉ lấy ô con
        # TRỰC TIẾP, và ô giờ phải NGẮN + BẮT ĐẦU bằng ngày.
        # PHẢI là chuỗi raw (r"""): JS cần đúng \s, \d một lần, không phải \\s.
        js_script = r"""
                () => {
                    const results = [];
                    // Ngày ở ĐẦU ô giờ: "10/14/2026 5:55 AM" (dấu ngăn "/" hoặc "-").
                    const DATE_HEAD = /^\d{1,2}[/-]\d{1,2}[/-]\d{4}/;
                    const MAX_TIME_CELL_CHARS = 30;
                    const flatten = (text) => (text || "").replace(/\s+/g, " ").trim();
                    // Selector rộng để không bỏ sót bảng nào; hàng lồng nhau bị loại ở dưới.
                    const rows = document.querySelectorAll('tr, .sw-grid-row, .gv-row, .event-row');

                    rows.forEach(row => {
                        // Hàng còn chứa hàng khác bên trong là hàng BAO NGOÀI của bảng
                        // lồng nhau: bỏ qua, chỉ đọc hàng lá.
                        if (row.getElementsByTagName('tr').length > 0) return;

                        // Chỉ ô con TRỰC TIẾP của hàng này (không gom ô của hàng con).
                        const cells = [];
                        for (const child of row.children) {
                            if (child.tagName && child.tagName.toLowerCase() === 'td') cells.push(child);
                        }
                        if (cells.length < 2) return;

                        let timeTxt = "";
                        let msgTxt = "";
                        let nodeTxt = "";

                        cells.forEach(cell => {
                            const txt = flatten(cell.innerText);
                            if (!txt) return;

                            // Ô GIỜ: phải ngắn và BẮT ĐẦU bằng ngày — ô chứa cả bảng
                            // con (chữ gộp của mọi hàng) không được nhận làm giờ.
                            if (!timeTxt && txt.length <= MAX_TIME_CELL_CHARS && DATE_HEAD.test(txt)) {
                                timeTxt = txt;
                                return;
                            }

                            if (txt.length > msgTxt.length) {
                                msgTxt = txt;
                                // Giữ nguyên cách lấy node: chữ của thẻ <a> đầu tiên
                                // trong ô thông báo (trên trang thật <a> bọc cả câu).
                                const link = cell.querySelector('a');
                                if (link && !nodeTxt) nodeTxt = flatten(link.innerText);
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
        accepted_count = 0
        rejected_count = 0
        kept_recovery_count = 0

        # Trang xếp MỚI NHẤT lên đầu, nên đếm số lần xuất hiện của các hàng GIỐNG HỆT
        # nhau từ hàng CŨ NHẤT (cuối trang) lên: hàng cũ nhất = 1. Hai dòng giống hệt
        # nhau trong cùng một phút là HAI event thật (cổng chập chờn) — không được gộp.
        occurrence_of_row = {}
        counted = {}
        for raw_event in reversed(raw_events):
            key = (_normalize_message(raw_event.get("time", "")),
                   _normalize_message(raw_event.get("message", "")))
            if not all(key):
                continue
            counted[key] = counted.get(key, 0) + 1
            occurrence_of_row[id(raw_event)] = counted[key]

        for raw_event in raw_events:
            # Gộp khoảng trắng/xuống dòng của câu và của node ngay từ đây: dấu vân tay
            # và câu hiển thị phải ổn định dù trang xuống dòng kiểu gì.
            ev = {
                "time": _normalize_message(raw_event.get("time", "")),
                "node": _normalize_message(raw_event.get("node", "")),
                "message": _normalize_message(raw_event.get("message", "")),
            }
            ev["occurrence"] = occurrence_of_row.get(id(raw_event), 1)

            etype = ef.EventFilter.classify(ev["message"])
            node = ev["node"]

            if any(b.lower() in node.lower() for b in ef.EventFilter.node_blacklist):
                filtered_by_user = True
            elif ef.EventFilter.node_whitelist and not any(w.lower() in node.lower() for w in ef.EventFilter.node_whitelist):
                filtered_by_user = True
            elif any(k.lower() in ev["message"].lower() for k in ef.EventFilter.keyword_blacklist):
                filtered_by_user = True
            else:
                filtered_by_user = False

            if filtered_by_user and ef.EventFilter.is_recovery_type(etype):
                # Bộ lọc của người vận hành KHÔNG được nuốt câu PHỤC HỒI: bỏ nó đi thì
                # sự cố đang mở không bao giờ được đóng (13/10/2026: NODE_DOWN của
                # 110kV-DuLong-SW mở từ 02:43 không đóng tới 05:50). Giữ lại kèm
                # `filtered_out` — tầng giao diện CHỈ dùng nhóm này để ĐÓNG sự cố,
                # không hú còi cho nó.
                ev["event_type"] = etype
                ev["filtered_out"] = True
                final_events.append(ev)
                kept_recovery_count += 1
            elif filtered_by_user:
                # Sự cố (Down / cổng) bị lọc: bỏ như cũ.
                rejected_count += 1
            elif not etype:
                # Không nhận diện được: ghi lại DẠNG câu (mỗi dạng một lần/phiên) để
                # biết dạng sự cố nào đang bị bỏ sót. Hàng bị bộ lọc của người vận
                # hành loại đã rẽ nhánh ở trên nên không tới đây.
                rejected_count += 1
                self._log_unclassified_event(ev)
            else:
                ev["event_type"] = etype
                final_events.append(ev)
                accepted_count += 1

        # Log tóm tắt (không có nội dung nhạy cảm)
        print(f"[Scraper] Poll: {len(raw_events)} hàng | +{accepted_count} chấp nhận | "
              f"-{rejected_count} lọc | {kept_recovery_count} phục hồi bị lọc giữ lại")
        return final_events

    def _deduplicate(self, events: list[dict]) -> list[dict]:
        """Lọc ra các event chưa thấy trong phiên làm việc này."""
        new_events = []
        for ev in events:
            fingerprint = self._event_fingerprint(ev)
            if fingerprint not in self._last_event_ids:
                self._remember_fingerprint(fingerprint)
                self._remember_event_time(ev)   # lập chỉ mục phụ ngay từ warm-up
                new_events.append(ev)

        # Nạp trạng thái "node đang Down" từ chính các hàng vừa lập chỉ mục. Cần thiết
        # để bản in lại NODE_DOWN ngay sau khi mở app vẫn bị gộp: warm-up không phát
        # gì, nhưng nó cho biết node nào ĐANG Down trên trang.
        # HAI lượt (Down trước, Up sau) để kết quả không phụ thuộc thứ tự trang khi
        # một hàng không đọc được giờ (lúc đó `_order_oldest_first` giữ nguyên thứ tự
        # trang): mốc Down = mốc MUỘN NHẤT, câu Up chỉ mở khoá khi nó không cũ hơn mốc.
        for ev in new_events:
            self._is_duplicate_node_down(ev)
        for ev in new_events:
            self._note_node_recovery(ev)

        return new_events

    # ─── Chống phát lại event cũ (lệch phút) ─────────────────────────────────

    @staticmethod
    def _event_message(event: dict) -> str:
        """Câu thông báo đã gộp khoảng trắng (dùng NGUYÊN câu, không cắt 60 ký tự)."""
        return _normalize_message(event.get("message", ""))

    @classmethod
    def _event_time_key(cls, event: dict) -> str:
        """Khóa chỉ mục phụ: node + NGUYÊN câu (KHÔNG chứa giờ, KHÔNG cắt ký tự).

        Cắt câu ở 60 ký tự làm câu cổng dài hơn 60 ký tự chỉ khác từ cuối Up/Down bị
        coi là cùng một event.
        """
        return f"{event.get('node','')}|{cls._event_message(event)}"

    def _note_future_marker_time(self, stamp, when: datetime):
        """Ghi log MỘT lần cho mỗi chuỗi giờ tương lai bị loại khỏi mốc đáng tin.

        Trang in lại cùng hàng ở mọi lượt quét nên không chặn theo chuỗi giờ thì log
        phiên bị spam tới mức không đọc được các dòng khác.
        """
        key = str(stamp)
        if key in self._future_marker_logged:
            return
        self._future_marker_logged.add(key)
        self._future_marker_log_order.append(key)
        while len(self._future_marker_log_order) > _MAX_FUTURE_MARKER_LOGS:
            self._future_marker_logged.discard(self._future_marker_log_order.popleft())
        self._session_log(
            f"{_FUTURE_MARKER_LOG_PREFIX} {key} (hiểu thành "
            f"{when.strftime('%Y-%m-%d %H:%M:%S')}) — không dùng làm mốc, "
            f"event vẫn được xét bình thường"
        )

    def _note_latest_event_time(self, events: list[dict], now: Optional[datetime] = None):
        """Cập nhật mốc giờ của lượt quét từ mọi hàng của lượt quét.

        Chốt luôn mốc giờ hiện tại cho cả lượt quét (`now` để test tiêm vào): mọi lần
        đọc giờ trong cùng một lượt phải phân vân ngày/tháng theo cùng một mốc.

        HAI giá trị, HAI việc:
        - `_latest_event_time`: giờ MỚI NHẤT ĐỌC ĐƯỢC trên trang (chỉ tăng, kể cả hàng
          có giờ vô lý) — con số để chẩn đoán.
        - `_latest_trusted_event_time`: mốc ĐÁNG TIN để quyết định bỏ event. Hàng có giờ
          ở TƯƠNG LAI quá `_FUTURE_MARKER_TOLERANCE_MINUTES` so với `now` KHÔNG được
          nhận vào mốc này (nó vẫn được xử lý bình thường, chỉ bị bỏ khỏi phần tính mốc)
          và được ghi log MỘT lần cho mỗi chuỗi giờ. Lý do: một hàng ngày/tháng mơ hồ bị
          hiểu ngược (hoặc đồng hồ thiết bị sai) đẩy mốc lên tương lai thì mọi câu Down
          thật sau đó bị coi là "cũ hiện lại" và bị bỏ trong im lặng — mất tiếng cảnh
          báo. Mốc đáng tin còn lại từ phiên trước mà đang ở tương lai cũng bị kéo về `now`.

        Trước khi cập nhật, giữ lại mốc ĐÁNG TIN của HẾT lượt TRƯỚC
        (`_prev_latest_event_time`) — `_looks_like_past_insertion` so với mốc đó, KHÔNG
        so với mốc của lượt này: event xảy ra trong quãng mất kết nối đều mới hơn mốc cũ
        nên vẫn được phát đủ, còn so với mốc của lượt này thì chính các event đó bị bỏ oan.
        """
        _set_reference_now(now)
        reference_now = _current_reference_now()
        tolerance = timedelta(minutes=_FUTURE_MARKER_TOLERANCE_MINUTES)

        # Mốc của phiên trước có thể đang ở tương lai (một hàng ngày/tháng mơ hồ):
        # kéo về now, nếu không nó nuốt mọi event thật của phiên này.
        trusted = self._latest_trusted_event_time
        if trusted is not None and trusted - reference_now > tolerance:
            self._session_log(
                f"{_MARKER_PULLED_BACK_LOG_PREFIX} "
                f"{trusted.strftime('%Y-%m-%d %H:%M:%S')} → "
                f"{reference_now.strftime('%Y-%m-%d %H:%M:%S')}"
            )
            trusted = reference_now
            self._latest_trusted_event_time = trusted

        self._prev_latest_event_time = trusted
        for event in events:
            when = _parse_event_time(event.get("time", ""))
            if when is None:
                continue
            if self._latest_event_time is None or when > self._latest_event_time:
                self._latest_event_time = when
            if when - reference_now > tolerance:
                self._note_future_marker_time(event.get("time", ""), when)
                continue
            if trusted is None or when > trusted:
                trusted = when
        self._latest_trusted_event_time = trusted

    def _remember_event_time(self, event: dict):
        """Lập chỉ mục phụ: node + nguyên câu → mốc giờ đã thấy."""
        when = _parse_event_time(event.get("time", ""))
        if when is None:
            return
        key = self._event_time_key(event)
        marks = self._seen_event_times.get(key)
        if marks is None:
            marks = deque()
            self._seen_event_times[key] = marks
        marks.append(when)
        while len(marks) > _MAX_TIMES_PER_EVENT_KEY:
            marks.popleft()

        self._event_time_order.append((key, when))
        while len(self._event_time_order) > _MAX_SEEN_EVENT_TIMES:
            stale_key, stale_time = self._event_time_order.popleft()
            stale_marks = self._seen_event_times.get(stale_key)
            if stale_marks is None:
                continue
            try:
                stale_marks.remove(stale_time)
            except ValueError:
                pass  # mốc đã bị cắt theo _MAX_TIMES_PER_EVENT_KEY
            if not stale_marks:
                self._seen_event_times.pop(stale_key, None)

    # ─── Một node đang Down không thể Down lại khi chưa có Up ────────────────

    @staticmethod
    def _node_state_key(event: dict) -> str:
        """Khoá trạng thái "node đang Down": tên trạm đã chuẩn hoá."""
        import filters.event_filter as ef
        return ef.EventFilter.normalize_node_key(event.get("node", "") or "")

    def _note_node_recovery(self, event: dict):
        """Mở khoá "node đang Down" khi chính NODE của trạm đó báo phục hồi.

        CHỈ `NODE_UP` của trạm (câu "is Up." / "is responding again"): câu Up của một
        CỔNG cũng mang `event_type` NODE_UP nên phải phân biệt bằng `recovery_kind`.
        Câu Up cũ hơn mốc Down đang nhớ (bản in lại) không mở khoá — nếu không, một
        câu Up cũ hiện lại sẽ làm lần Down in lại kế tiếp bị coi là sự cố mới.
        """
        import filters.event_filter as ef
        if (event.get("event_type") or "").strip() != ef.TYPE_UP:
            return
        if ef.EventFilter.recovery_kind(event) != ef.TYPE_UP:
            return
        key = self._node_state_key(event)
        if not key:
            return
        previous = self._node_down_since.get(key)
        if previous is None:
            return
        when = _parse_event_time(event.get("time", ""))
        if when is None or when >= previous:
            self._node_down_since.pop(key, None)

    def _is_duplicate_node_down(self, event: dict) -> bool:
        """True khi hàng NODE_DOWN là bản TRÙNG của sự cố "node đang Down".

        Đủ cả ba: đúng loại sự cố TRẠM (NODE_DOWN), MUỘN HƠN mốc NODE_DOWN gần nhất
        của cùng node không quá `_NODE_DOWN_DUPLICATE_WINDOW_MINUTES`, và giữa hai
        hàng KHÔNG có NODE_UP của node đó (mốc chỉ bị xoá bởi `_note_node_recovery`).

        Không áp cho INTERFACE_DOWN: chưa có bằng chứng cổng bị nhân đôi kiểu này
        (log/fixture thật), và Down của MỘT CỔNG không nói gì về trạng thái node.
        Không đọc được giờ, tên node rỗng, hàng CŨ HƠN hoặc BẰNG ĐÚNG mốc (giờ trùng —
        hàng in lại lúc này do `occurrence` xử lý) ⇒ False: khi không chắc thì PHÁT.

        Gọi trên hàng đã nhận là event mới (theo thứ tự cũ → mới) nên mốc luôn được
        cập nhật đúng thứ tự thời gian. Hàng bị gộp KHÔNG làm mới mốc: quá 5 phút kể
        từ lần Down ĐÃ BÁO mà chưa có Up thì lần sau vẫn là sự cố MỚI.
        """
        import filters.event_filter as ef
        if (event.get("event_type") or "").strip() != ef.TYPE_NODE:
            return False
        when = _parse_event_time(event.get("time", ""))
        if when is None:
            return False
        key = self._node_state_key(event)
        if not key:
            return False
        previous = self._node_down_since.get(key)
        window = timedelta(minutes=_NODE_DOWN_DUPLICATE_WINDOW_MINUTES)
        if previous is not None and timedelta(0) < (when - previous) <= window:
            return True
        if previous is None or when > previous:
            self._node_down_since[key] = when
            self._evict_node_down_states()
        return False

    def _evict_node_down_states(self):
        """Bỏ node cũ nhất khi bộ nhớ trạng thái vượt ngưỡng (như `_remember_fingerprint`)."""
        overflow = len(self._node_down_since) - _MAX_NODE_DOWN_STATES
        if overflow <= 0:
            return
        oldest = sorted(self._node_down_since.items(), key=lambda item: item[1])[:overflow]
        for key, _when in oldest:
            self._node_down_since.pop(key, None)

    def _looks_like_stale_replay(self, event: dict) -> bool:
        """True khi hàng PHỤC HỒI là bản in LẠI của một event đã thấy, chỉ lệch phút.

        Đủ CẢ HAI: đã thấy bản sinh đôi cùng node + cùng câu với giờ lệch không quá
        `_REPLAY_TIME_TOLERANCE_MINUTES`, VÀ giờ của nó cũ hơn mốc giờ MỚI NHẤT ĐÁNG TIN
        của lượt quét ít nhất `_REPLAY_STALE_MINUTES`.

        CHỈ áp cho loại PHỤC HỒI (`EventFilter.is_recovery_type`), giống
        `_looks_like_past_insertion`: câu sự cố (NODE_DOWN, INTERFACE_DOWN, SDH_*… và mọi
        loại không phải phục hồi) KHÔNG BAO GIỜ bị bỏ ở đây. Hai lần rớt THẬT của cùng
        một trạm/cổng có thể trùng node + trùng câu và chỉ cách nhau vài chục giây, nên
        bỏ chúng là MẤT TIẾNG CẢNH BÁO; người vận hành chốt: khi không chắc thì PHÁT.

        Hàng đang "nóng" (nằm trong ngưỡng cũ) luôn được phát; hàng không đọc được giờ,
        không rõ loại, hoặc chưa từng thấy bản sinh đôi nào, cũng được phát như cũ.
        """
        import filters.event_filter as ef
        if not ef.EventFilter.is_recovery_type(event.get("event_type")):
            return False
        when = _parse_event_time(event.get("time", ""))
        if when is None:
            return False
        newest = self._latest_trusted_event_time
        if newest is None or (newest - when) < timedelta(minutes=_REPLAY_STALE_MINUTES):
            return False
        marks = self._seen_event_times.get(self._event_time_key(event))
        if not marks:
            return False
        tolerance = timedelta(minutes=_REPLAY_TIME_TOLERANCE_MINUTES)
        return any(abs(mark - when) <= tolerance for mark in marks)

    def _looks_like_past_insertion(self, event: dict) -> bool:
        """True khi hàng PHỤC HỒI chưa từng thấy có giờ CŨ hơn mốc của lượt TRƯỚC đủ xa.

        Trang Events xếp theo giờ nên event thật mới luôn nằm quanh mốc giờ mới nhất;
        một hàng PHỤC HỒI mới xuất hiện với giờ cũ hơn hẳn mốc cũ là event CŨ hiện lại
        (trang in lại sau khi mất phiên), DÙ CHƯA TỪNG thấy "bản sinh đôi" nào — đúng
        ca 13/10/2026: phiên bắt đầu lại lúc 15:59 khi trang không còn dòng 7:21 AM nên
        `_looks_like_stale_replay` không có gì để so và dòng 7:20 AM lọt qua, kêu
        chuông cho sự kiện đã xảy ra từ 10 giờ trước.

        CHỈ áp cho loại PHỤC HỒI (`EventFilter.is_recovery_type`): bỏ oan một câu sự cố
        (NODE_DOWN, INTERFACE_DOWN…) là MẤT TIẾNG CẢNH BÁO, mà mốc giờ của lượt trước có
        thể sai (một hàng lệch về tương lai) — khi đó quy tắc này sẽ nuốt mọi câu Down
        thật sau đó trong im lặng. Người vận hành chốt: khi không chắc thì PHÁT.

        Không có mốc cũ (lượt đầu sau warm-up trống), không đọc được giờ, loại không
        phải phục hồi, hoặc chỉ cũ hơn dưới `_REPLAY_STALE_MINUTES` (lệch đồng hồ, hai
        event sát nhau) ⇒ False.
        """
        import filters.event_filter as ef
        if not ef.EventFilter.is_recovery_type(event.get("event_type")):
            return False
        when = _parse_event_time(event.get("time", ""))
        if when is None:
            return False
        previous = self._prev_latest_event_time
        if previous is None:
            return False
        return (previous - when) >= timedelta(minutes=_REPLAY_STALE_MINUTES)

    @classmethod
    def _event_fingerprint(cls, event: dict) -> str:
        """Tạo khóa ổn định cho một dòng event SolarWinds.

        Dùng NGUYÊN câu thông báo (đã gộp khoảng trắng), không cắt ở 60 ký tự: câu
        cổng dài hơn 60 ký tự chỉ khác từ cuối Up/Down sẽ bị coi là cùng một event.
        Hàng thứ hai trở đi của các hàng GIỐNG HỆT nhau được cộng thêm số lần xuất
        hiện; hàng thứ nhất giữ nguyên dấu vân tay cũ để event đã thấy không phát lại.
        """
        occurrence = event.get("occurrence", 1)
        suffix = ""
        try:
            if int(occurrence) > 1:
                suffix = f"#{int(occurrence)}"
        except (TypeError, ValueError):
            suffix = ""
        return (f"{event.get('time','')}|{event.get('node','')}|"
                f"{cls._event_message(event)}{suffix}")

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

        # Mốc giờ để phân vân ngày/tháng của lượt quét này: chốt trước khi so sánh
        # để thứ tự cũ→mới không đảo giữa chừng vì đồng hồ chạy.
        _set_reference_now()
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
            # NODE_UP của trạm mở khoá "node đang Down". Xét TRƯỚC mọi quyết định bỏ
            # event: một câu Up THẬT bị quy tắc cũ hiện lại bỏ qua thì vẫn phải mở
            # khoá, nếu không lần Down tiếp theo trong 5 phút bị gộp oan và MẤT TIẾNG.
            self._note_node_recovery(event)
            fingerprint = self._event_fingerprint(event)
            if fingerprint in self._last_event_ids or fingerprint in self._pending_event_ids:
                continue
            if self._is_duplicate_node_down(event):
                # Nhớ luôn dấu vân tay: lượt sau hàng này bị chặn từ vòng lọc trùng nên
                # chỉ có ĐÚNG MỘT dòng log, không nhân bản chẩn đoán mỗi lượt quét.
                self._remember_fingerprint(fingerprint)
                self._session_log(
                    f"{_NODE_DOWN_DUPLICATE_LOG_PREFIX} {event.get('time','')} "
                    f"{event.get('node','')} — node đang Down, chưa có Up trong "
                    f"{_NODE_DOWN_DUPLICATE_WINDOW_MINUTES} phút "
                    f"{str(event.get('message',''))[:60]}"
                )
                continue
            if self._looks_like_stale_replay(event):
                # Nhớ luôn dấu vân tay: lượt sau event này bị chặn từ vòng lọc trùng,
                # không xét lại và không kêu chuông cho sự kiện đã xảy ra từ lâu.
                self._remember_fingerprint(fingerprint)
                self._session_log(
                    f"Bỏ qua event cũ hiện lại với giờ lệch: {event.get('time','')} "
                    f"{str(event.get('message',''))[:60]}"
                )
                continue
            if self._looks_like_past_insertion(event):
                # Cũng nhớ dấu vân tay: lượt sau hàng này bị chặn từ vòng lọc trùng nên
                # chỉ có ĐÚNG MỘT dòng log, không kêu chuông cho sự kiện đã xảy ra lâu.
                self._remember_fingerprint(fingerprint)
                self._session_log(
                    f"Bỏ qua event cũ chen vào quá khứ: {event.get('time','')} "
                    f"{str(event.get('message',''))[:60]}"
                )
                continue
            # Đã nhận là event mới ⇒ nhớ mốc giờ để nhận ra bản in lại lệch phút sau này.
            self._remember_event_time(event)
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
