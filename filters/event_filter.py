"""
filters/event_filter.py
=======================
Bộ lọc sự cố SolarWinds theo đúng tiêu chí Prompt SCADA:

BLACKLIST  : Dòng có "VLAN" hoặc "vlan" → BỎ QUA tuyệt đối
WHITELIST  : Phải có "Down" VÀ thuộc Interface hoặc Node Down
"""

import re
from datetime import datetime
from typing import Optional

# ─── Kiểu sự cố sau lọc ───────────────────────────────────────────────────────
TYPE_NODE       = "NODE_DOWN"
TYPE_INTERFACE  = "INTERFACE_DOWN"
TYPE_UP         = "NODE_UP"      # Sự cố đã phục hồi
TYPE_IGNORED    = None          # bị blacklist / không khớp

# ─── Patterns ─────────────────────────────────────────────────────────────────
# Đã gỡ bỏ BLACKLIST vlan theo yêu cầu của user để tránh sót sự cố

_INTERFACE_KEYWORDS = re.compile(
    r'GigabitEthernet|TenGigabitEthernet|FastEthernet|Access\s*port|Interface|Port|VLAN|Vlan|'
    # Juniper / short interface names seen in SolarWinds: ge-1/1/1.0, xe-0/0/0, et-...
    r'\b(?:ge|xe|et|fe|ae|reth)-\d+(?:/\d+)+(?:\.\d+)?\b|'
    r'\b(?:Gi|Te|Fa|Eth|Po)\d+(?:/\d+)*\b',
    re.IGNORECASE
)

_NODE_KEYWORDS = re.compile(
    r'Node\s+Down|node\s+is\s+down|trạm\s+mất\s+kết\s+nối|lost\s+connectivity|packet\s+loss|unreachable|down',
    re.IGNORECASE
)

_UP_KEYWORDS = re.compile(
    r'\bNode\b[^\r\n]{0,200}?\bis\s+Up\b|'
    r'\bis\s+Up\b|'
    r'\bOperational\s+Status\s+is\s+Up\b|'
    r'\bwas\s+recovered\b|'
    r'đã\s+hoạt\s+động\s+trở\s+lại|'
    # SolarWinds ghi dang "<node> - <interface> . <mo ta> Up" (KHONG co chu
    # "is"), vi du: "Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 . BC-SW-bak Up".
    # Bat truong hop message KET THUC bang "Up" de khong bo sot event phuc hoi.
    r'\bUp\s*$',
    re.IGNORECASE
)

_NEIGHBOR_EVENT = re.compile(
    r'\bthe\s+neighbor\b',
    re.IGNORECASE,
)

_INTERFACE_NAME_PATTERNS = [
    re.compile(r'\b(?:Interface|Port)\s+([A-Za-z]+[\w./:-]*)', re.IGNORECASE),
    re.compile(r'\b(GigabitEthernet[\w./-]+|TenGigabitEthernet[\w./-]+|FastEthernet[\w./-]+|Ethernet[\w./-]+|Port-channel[\w./-]+|(?:Eth|Gi|Te|Fa|Po)\d[\w./-]*|Vlan\s*\d+|(?:ge|xe|et|fe|ae|reth)-\d+(?:/\d+)+(?:\.\d+)?)\b', re.IGNORECASE),
]

_NODE_NAME_PATTERNS = [
    re.compile(r'\bon\s+Node\s+([^,;]+)', re.IGNORECASE),
    re.compile(r'\bNode\s+([^,;]+?)\s+is\s+(?:Down|Up)\b', re.IGNORECASE),
]

# SolarWinds inserts the node name between "Node" and "is Down", for example
# "Node CORE-SW-01 is Down".  Checking only the literal phrase "node is down"
# incorrectly classifies that event as a generic/interface Down event.
_NODE_DOWN_MESSAGE = re.compile(
    r"\bnode\b[^\r\n]{0,200}?\bis\s+down\b|\bnode\b[^\r\n]{0,200}?\bdown\b",
    re.IGNORECASE,
)

# SolarWinds ping-timeout wording, e.g. "CORE-SW-01 has stopped responding
# (Request Timed Out)".  This has no "down" keyword so it needs its own rule.
_NODE_TIMEOUT_MESSAGE = re.compile(
    r"has\s+stopped\s+responding\s*\(\s*Request\s+Timed\s+Out\s*\)",
    re.IGNORECASE,
)

# ─── Chuẩn hoá tên trạm để ghép cặp Down–Up ───────────────────────────────────
# Trên SolarWinds thật, thẻ <a> trong ô nội dung bọc CẢ câu thông báo nên trường
# `node` bằng `message` và mang theo trạng thái ở cuối câu. Mọi khoá ghép cặp
# Down–Up (ghim sự cố, cảnh báo còn tồn tại trên UI, còi/âm thanh, ACK trong log)
# phải dựng từ CÙNG hàm này; nếu không, câu Down và câu Up của cùng một đối tượng
# ra hai khoá khác nhau và event Up không gỡ được sự cố đang ghim.

_STATUS_SUFFIX   = re.compile(r"(?:\s+is)?\s+(?:up|down)$", re.IGNORECASE)
_NODE_PREFIX     = re.compile(r"^node\s+", re.IGNORECASE)
_ON_NODE_PART    = re.compile(r"\bon\s+node\s+(.+)$", re.IGNORECASE)
_TRAILING_PUNCT  = re.compile(r"[\s.!;,·]+$")
_STATION_SEPARATORS = (" - ", " – ", " — ")
# Tên cổng phải có SỐ ngay sau tiền tố: nếu không, tên trạm kiểu "A - Telecom" hay
# "A - Power" sẽ bị cắt còn "A" và hai trạm khác nhau ra cùng một khoá.
_IFACE_HEAD = re.compile(
    r"^(?:(?:Ten-?GigabitEthernet|M-GigabitEthernet|GigabitEthernet|FastEthernet|Ethernet|"
    r"Port-channel|Bridge-Aggregation|Vlan-interface|Eth|Gi|Te|Fa|Po|Vlan)\s*\d|"
    r"(?:ge|xe|et|fe|ae|reth)-\d)",
    re.IGNORECASE,
)


def _station_before_interface(text: str) -> str:
    """'<trạm> - <cổng> · <mô tả> Up|Down' → '<trạm>'; chuỗi rỗng nếu không khớp."""
    for separator in _STATION_SEPARATORS:
        start = 0
        while True:
            index = text.find(separator, start)
            if index <= 0:
                break
            rest = text[index + len(separator):].strip()
            if rest and _IFACE_HEAD.match(rest):
                return text[:index].strip()
            start = index + 1
    return ""


def _strip_status_suffix(text: str) -> str:
    """Bỏ hậu tố trạng thái ('is Up/Down' hoặc 'Up/Down') và dấu chấm ở cuối."""
    value = text
    previous = None
    while previous != value:
        previous = value
        value = _TRAILING_PUNCT.sub("", value).strip()
        value = _STATUS_SUFFIX.sub("", value).strip()
    return value


def normalize_station_name(text: str) -> str:
    """
    Tên trạm đã chuẩn hoá. Câu Down và câu Up của cùng một đối tượng cho ra CÙNG
    một chuỗi, nhờ đó khoá ghép cặp Down–Up khớp nhau:

        'TC1-DTP-SW1.spc-scada.com - GigabitEthernet1/0/17 · *TC1-DTP-SW2* Down'
                                                            → 'TC1-DTP-SW1.spc-scada.com'
        'Node CaiBe-SW.spc-scada.com is Down.' / '… is Up.'  → 'CaiBe-SW.spc-scada.com'
        'Interface Gi0/1 on Node CORE-01 is Down' / '… is Up'→ 'CORE-01'
        'CORE-01', 'Phần mềm SDH / ROI Vision', tuyến SDH    → giữ nguyên

    Chỉ dùng khi DỰNG KHOÁ / ĐỐI CHIẾU: dữ liệu thô vẫn giữ nguyên để log CSV cũ
    (node còn cả câu kèm chữ Up/Down) khớp được với event mới.
    """
    value = re.sub(r"\s+", " ", (text or "")).strip()
    if not value:
        return ""

    # 1. Dạng cổng: '<trạm> - <cổng> · <mô tả> Up|Down' → tên trạm là phần trước
    #    ' - <cổng>'; tên cổng vẫn được tách riêng ở extract_interface_name().
    station = _station_before_interface(value)
    if station:
        return station

    # 2. Bỏ hậu tố trạng thái TRƯỚC khi bỏ tiền tố/đuôi câu, để dạng cũ
    #    'Node 172.31.1.5:8080 Down' vẫn ra cùng kết quả với câu '… Up'.
    value = _strip_status_suffix(value)
    on_node = _ON_NODE_PART.search(value)
    if on_node:
        value = _strip_status_suffix(on_node.group(1).strip())
    value = _NODE_PREFIX.sub("", value).strip()
    return _strip_status_suffix(value)


# Địa chỉ IP và số port phải bỏ khỏi tên trạm trước khi dựng khoá (giữ đúng hành
# vi cũ của IncidentLogger._sanitize_node).
_KEY_RE_IP   = re.compile(r'\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b')
_KEY_RE_PORT = re.compile(r':\d{2,5}\b')


def normalize_node_key(text: str) -> str:
    """KHOÁ tên trạm dùng để ghép cặp Down–Up: đã bỏ IP/port, đã chuẩn hoá và
    viết thường. Đây là hàm duy nhất mà ghim sự cố, cảnh báo đang tồn tại, bộ
    phát âm thanh và ACK trong log phải dùng chung."""
    sanitized = _KEY_RE_PORT.sub("", _KEY_RE_IP.sub("", text or ""))
    return normalize_station_name(sanitized).casefold()


# ─── Public API ───────────────────────────────────────────────────────────────

class EventFilter:
    """
    Lọc danh sách events từ SolarWinds.
    Trả về list các event đã được phân loại.
    """
    node_blacklist = set()     # Set các chuỗi trạm cần chặn
    node_whitelist = set()     # Set các chuỗi trạm ưu tiên
    keyword_blacklist = set()  # Set các từ khóa cần chặn trong nội dung tin nhắn

    @staticmethod
    def classify(message: str) -> Optional[str]:
        """
        Phân loại một message.
        Trả về: TYPE_NODE | TYPE_INTERFACE | TYPE_UP | None (bị lọc)
        """
        if not message:
            return None

        # 1. Kiểm tra UP (Phục hồi) — Ưu tiên nhận diện tin vui trước
        if _UP_KEYWORDS.search(message) and "down" not in message.lower():
            return TYPE_UP

        msg_lower = message.lower()
        has_down = bool(
            _NODE_DOWN_MESSAGE.search(message)
            or (_INTERFACE_KEYWORDS.search(message) and re.search(r"\bdown\b", message, re.IGNORECASE))
        )

        # 2. Bắt rộng các cảnh báo Down. Không lọc quá chặt ở đây vì user đã có
        #    bộ lọc riêng (whitelist/blacklist/keyword) để chặn sau; mục tiêu là
        #    tránh bỏ sót event quan trọng.
        if has_down:
            if _INTERFACE_KEYWORDS.search(message):
                return TYPE_INTERFACE
            return TYPE_NODE

        # 3. Node timeout / mất kết nối không nhất thiết có chữ "down".
        is_node_down = (
            bool(_NODE_TIMEOUT_MESSAGE.search(message))
            or any(k in msg_lower for k in ["lost connectivity", "unreachable", "stopped responding"])
        )
        if is_node_down:
            return TYPE_NODE

        return None

    @classmethod
    def voice_kind(cls, event: dict) -> str:
        """
        Loại câu đọc cho một event. Event sự cố: chính event_type. Event phục hồi
        (đều là NODE_UP): phân biệt node / cổng / tuyến SDH / màn hình SDH.
        """
        event_type = event.get("event_type", "") or ""
        if event_type != TYPE_UP:
            return event_type
        msg = (event.get("message") or event.get("msg") or "").strip()
        node = (event.get("node") or "").strip()
        if msg.startswith("[Vision]") or "SDH" in node.upper():
            return "SDH_SCREEN_UP" if "ROI" in (node + msg).upper() else "SDH_UP"
        if cls.extract_interface_name(msg) or _INTERFACE_KEYWORDS.search(msg):
            return "INTERFACE_UP"
        return "NODE_UP"

    @staticmethod
    def normalize_node_key(node: str) -> str:
        """Khoá tên trạm để ghép cặp Down–Up (xem `normalize_node_key` cấp module)."""
        return normalize_node_key(node)

    @staticmethod
    def is_neighbor_event(message: str) -> bool:
        return bool(message and _NEIGHBOR_EVENT.search(message))

    @staticmethod
    def extract_interface_name(message: str) -> str:
        if not message:
            return ""
        for pattern in _INTERFACE_NAME_PATTERNS:
            match = pattern.search(message)
            if match:
                return re.sub(r'\s+', ' ', match.group(1)).strip(" .,:;[]()")
        return ""

    @staticmethod
    def extract_node_name(message: str) -> str:
        if not message:
            return ""
        for pattern in _NODE_NAME_PATTERNS:
            match = pattern.search(message)
            if match:
                return re.sub(r'\s+', ' ', match.group(1)).strip(" .,:;[]()")
        return ""

    @classmethod
    def describe_target(cls, event: dict) -> dict:
        msg = (event.get("message") or event.get("msg") or "").strip()
        node = (event.get("node") or "").strip()
        # Sự cố nạp lại từ log CSV chỉ còn trường `node`. Trên SolarWinds thật
        # `node` chính là cả câu thông báo, nên phải tách tên cổng từ đó, nếu
        # không sự cố nạp lại sẽ không bao giờ được event Up thật gỡ.
        text = msg or node
        interface_name = cls.extract_interface_name(text)
        parsed_node = cls.extract_node_name(text)
        base_node = normalize_station_name(node or parsed_node)
        if interface_name:
            display_target = f"{base_node} / {interface_name}" if base_node else interface_name
            target_type = "interface"
        else:
            display_target = base_node or "-"
            target_type = "node"
        return {
            "node": base_node,
            "interface": interface_name,
            "display_target": display_target,
            "target_type": target_type,
            "is_neighbor": cls.is_neighbor_event(msg),
        }

    @classmethod
    def build_test_event(cls, scenario: str) -> dict:
        now = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        scenarios = {
            "neighbor": {
                "time": now,
                "node": "EVN-HCM-CORE-01",
                "message": "The neighbor 10.10.10.2 on Node EVN-HCM-CORE-01 changed state to Down",
                "event_type": TYPE_INTERFACE,
                "display_target": "Neighbor 10.10.10.2",
                "target_type": "neighbor",
            },
            "interface_down": {
                "time": now,
                "node": "EVN-HCM-CORE-01",
                "message": "Interface GigabitEthernet0/1 on Node EVN-HCM-CORE-01 is Down",
                "event_type": TYPE_INTERFACE,
            },
            "interface_up": {
                "time": now,
                "node": "EVN-HCM-CORE-01",
                "message": "Interface GigabitEthernet0/1 on Node EVN-HCM-CORE-01 is Up",
                "event_type": TYPE_UP,
            },
            "node_down": {
                "time": now,
                "node": "EVN-HCM-CORE-01",
                "message": "Node EVN-HCM-CORE-01 is Down",
                "event_type": TYPE_NODE,
            },
            "node_up": {
                "time": now,
                "node": "EVN-HCM-CORE-01",
                "message": "Node EVN-HCM-CORE-01 is Up",
                "event_type": TYPE_UP,
            },
            "sdh_down": {
                "time": now,
                "node": "Vision SDH Console",
                "roi": "ROI-03",
                "message": "Dangling/falling SDH line detected in ROI",
                "event_type": "SDH_DOWN",
            },
            "sdh_stuck": {
                "time": now,
                "node": "Vision SDH Console",
                "roi": "ROI-03",
                "message": "ROI image unchanged, possible SDH screen freeze",
                "event_type": "SDH_STUCK",
            },
        }
        return dict(scenarios.get(scenario, scenarios["node_down"]))

    @classmethod
    def filter_events(cls, raw_events: list[dict]) -> list[dict]:
        """
        Nhận list các dict raw có key: time, node, message, severity
        Trả về list đã lọc, thêm key 'event_type'.
        """
        result = []
        for ev in raw_events:
            # Nếu sự kiện đã được phân loại (ví dụ SDH_DOWN từ AI) thì bỏ qua filter trạm/từ khóa
            if ev.get("event_type"):
                result.append(ev)
                continue

            node_name = (ev.get("node") or "").strip().lower()

            # --- 1. Kiểm tra Blacklist (Ưu tiên cao nhất) ---
            is_blacklisted = any(b.lower() in node_name for b in cls.node_blacklist)
            if is_blacklisted:
                continue

            # --- 2. Kiểm tra Whitelist (Nếu có dữ liệu) ---
            if cls.node_whitelist:
                is_whitelisted = any(w.lower() in node_name for w in cls.node_whitelist)
                if not is_whitelisted:
                    continue

            # --- 3. Lọc theo nội dung tin nhắn ---
            msg = ev.get("message", "") or ""
            msg_lower = msg.lower()

            # --- 3.1 Chặn theo Từ khóa (Keyword Blacklist) ---
            if any(k.lower() in msg_lower for k in cls.keyword_blacklist):
                continue

            etype = cls.classify(msg)
            if etype is not None:
                filtered = dict(ev)
                filtered["event_type"] = etype
                result.append(filtered)
        return result

    @staticmethod
    def is_duplicate(event: dict, existing: list[dict], window_seconds: int = 120) -> bool:
        """
        Kiểm tra xem event này đã được ghi trong `window_seconds` giây gần nhất chưa,
        tránh cảnh báo trùng cho cùng một sự cố.
        """
        from datetime import datetime

        try:
            ev_time_str = event.get("time", "")
            # Thử parse thời gian
            ev_time = None
            for fmt in ("%m/%d/%Y %I:%M:%S %p", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
                try:
                    ev_time = datetime.strptime(ev_time_str[:20], fmt[:len(ev_time_str[:20])])
                    break
                except Exception:
                    continue

            for ex in existing:
                if ex.get("node") == event.get("node") and ex.get("event_type") == event.get("event_type"):
                    if ev_time is None:
                        return True  # Nếu không parse được, coi là trùng để an toàn
                    ex_time_str = ex.get("time", "")
                    ex_time = None
                    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
                        try:
                            ex_time = datetime.strptime(ex_time_str[:20], fmt[:len(ex_time_str[:20])])
                            break
                        except Exception:
                            continue
                    if ex_time and abs((ev_time - ex_time).total_seconds()) < window_seconds:
                        return True
        except Exception:
            pass
        return False
