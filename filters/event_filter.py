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
TYPE_UP         = "NODE_UP"      # Sự cố đã phục hồi (loại phục hồi CHUNG)
TYPE_IGNORED    = None          # bị blacklist / không khớp

# Sự cố do Vision SDH phát ra (scraper/vision_monitor.py), không đến từ SolarWinds.
TYPE_SDH_DOWN   = "SDH_DOWN"
TYPE_SDH_STUCK  = "SDH_STUCK"

# Loại PHỤC HỒI RIÊNG của SDH. Vision phát event phục hồi với `event_type` chung
# NODE_UP (giữ nguyên để mọi mã cũ vẫn hiểu là "đã phục hồi"), nhưng tuyến SDH và
# màn hình ROI phải được ghi/đọc/hiện là SDH UP - SDH SCREEN UP ở mọi nơi: cột
# LOẠI của nhật ký, khung ghim, CSV/Excel, câu đọc và chuông. Hai hằng số này là
# giá trị ĐƯỢC GHI vào CSV cho hai trường hợp đó.
TYPE_SDH_UP        = "SDH_UP"
TYPE_SDH_SCREEN_UP = "SDH_SCREEN_UP"

# Loại CÂU ĐỌC cho phục hồi cổng (không ghi vào CSV: phục hồi cổng vẫn là NODE_UP).
TYPE_INTERFACE_UP  = "INTERFACE_UP"

# MẤT GIÁM SÁT: app không còn theo dõi được SolarWinds (phiên hết hạn, mất mạng,
# cửa sổ trình duyệt bị đóng, trang Events không đọc được hàng nào, vòng quét treo).
# Đây là sự cố của CHÍNH VIỆC GIÁM SÁT, không phải của một trạm mạng: mục tiêu là
# một "trạm" cố định tên "Giám sát SolarWinds". MONITOR_UP là PHỤC HỒI của nó.
TYPE_MONITOR_LOST  = "MONITOR_LOST"
TYPE_MONITOR_UP    = "MONITOR_UP"

# Mọi loại mang nghĩa "đã phục hồi".
RECOVERY_TYPES = (TYPE_UP, TYPE_SDH_UP, TYPE_SDH_SCREEN_UP, TYPE_MONITOR_UP)

# Tên "trạm" cố định của hai event mất giám sát / giám sát trở lại.
MONITOR_NODE_NAME = "Giám sát SolarWinds"

# Tên trạm do Vision SDH phát ra. Chỉ các tên này (hoặc câu "[Vision] ...") mới là SDH:
# trạm SolarWinds có chữ "SDH" trong tên vẫn là một node mạng bình thường.
_VISION_SDH_NODES = frozenset(name.casefold() for name in (
    "Tuyến Truyền Dẫn (SDH)",
    "Phần mềm SDH / ROI Vision",
    "Vision SDH Console",
))

# ─── Patterns ─────────────────────────────────────────────────────────────────
# Đã gỡ bỏ BLACKLIST vlan theo yêu cầu của user để tránh sót sự cố

# Tên cổng dùng CHUNG một đoạn regex cho mọi chỗ nhận diện cổng: bộ lọc, bộ tách
# tên cổng và bộ tách tên trạm. Trước đây mỗi chỗ có danh sách riêng, nên có câu
# vừa bị bộ lọc xếp NODE_DOWN (hú còi) vừa bị bộ tách tên coi là cổng — cảnh báo
# đó không event Up nào đóng được. Tên cổng LUÔN có SỐ ngay sau tiền tố: nếu
# không, tên trạm kiểu "A - Telecom" hay "A - Power" sẽ bị cắt còn "A" và hai trạm
# khác nhau ra cùng một khoá.
_IFACE_LONG_NAMES = (
    r"Ten-?GigabitEthernet|Twenty-?Five-?GigabitEthernet|Forty-?GigabitEthernet|"
    r"Hundred-?GigabitEthernet|M-GigabitEthernet|XGigabitEthernet|GigabitEthernet|"
    r"FastEthernet|Ethernet|Serial|Bridge-Aggregation|Route-Aggregation|Eth-Trunk|"
    r"Port-channel|Vlan-interface|Virtual-Template|Tunnel|Loopback|"
    r"(?:Ten|TwentyFive|Forty|Hundred)GigE|Vlan"
)
_IFACE_ABBREV_NAMES = r"Gi|Te|Fa|Eth|Po|Se|XGE|10GE|25GE|40GE|100GE"
# Juniper / short interface names seen in SolarWinds: ge-1/1/1.0, xe-0/0/0, et-...
_IFACE_JUNIPER_NAMES = r"ge|xe|et|fe|ae|reth"
# Tiền tố tên cổng phải đứng ĐẦU một từ: nếu không, tên trạm kiểu "Site1-SW",
# "Base2-SW", "BRIDGE-1" bị đọc ra cổng "te1", "se2", "ge-1" và sự cố Node Down của
# trạm đó bị xếp thành sự cố cổng (không hú còi).
_IFACE_START = r"(?<![A-Za-z0-9])"
_IFACE_TOKEN = (
    rf"{_IFACE_START}(?:{_IFACE_LONG_NAMES})\s*\d[\w./:-]*|"
    rf"{_IFACE_START}(?:{_IFACE_ABBREV_NAMES})\d[\w./:-]*|"
    rf"{_IFACE_START}(?:{_IFACE_JUNIPER_NAMES})-\d+(?:/\d+)+(?:\.\d+)?"
)
_IFACE_TOKEN_RE = re.compile(_IFACE_TOKEN, re.IGNORECASE)
# Câu có NHẮC TỚI cổng: tên cổng thật (có số) hoặc chỉ nói chung "Interface/Port".
_IFACE_MENTION = re.compile(rf"{_IFACE_TOKEN}|\bInterface\b|\bPort\b|\bVLAN\b", re.IGNORECASE)

_INTERFACE_KEYWORDS = re.compile(
    rf"{_IFACE_TOKEN}|\b(?:{_IFACE_LONG_NAMES})\b|"
    r'Access\s*port|Interface|Port|VLAN|Vlan',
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
    # Tên cổng phải có SỐ: "Interface to node B is Down" không được đọc ra cổng
    # tên "to" (sẽ phá bất biến NODE_DOWN ⇒ không còn là cổng).
    re.compile(r'\b(?:Interface|Port)\s+([A-Za-z][\w./:-]*\d[\w./:-]*)', re.IGNORECASE),
    re.compile(rf'\b({_IFACE_TOKEN})', re.IGNORECASE),
]

_NODE_NAME_PATTERNS = [
    re.compile(r'\bon\s+Node\s+([^,;]+)', re.IGNORECASE),
    re.compile(r'\bNode\s+([^,;]+?)\s+is\s+(?:Down|Up)\b', re.IGNORECASE),
]

# Dòng TRẠNG THÁI THÀNH VIÊN của một Group trên SolarWinds, ví dụ:
#   "Group Khanh Hoa is in a Warning state due to member status. 2 members are Down, …"
#   "Group MAPS-1 is in a Critical state due to member status. … 1 member is in an Unreachable state."
# Đây KHÔNG phải sự cố của một trạm/cổng: chữ "Unreachable"/"Down" trong đó chỉ là
# trạng thái các thành viên, nếu đem đi phân loại sẽ hú còi Node Down sai (J, K) hoặc
# bị nhận nhầm tên cổng vì GUID của group giống tên cổng (L, "fa12…").
_GROUP_MEMBER_STATE = re.compile(
    r"^group\s+.*?(?:"
    r"\bdue\s+to\s+member\s+status\b|"
    r"\bis\s+in\s+an?\s+\w+\s+state\b|"
    r"\bmembers?\s+(?:is|are)\b"
    r")",
    re.IGNORECASE | re.DOTALL,
)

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

# Câu PHỤC HỒI tương ứng của SolarWinds cho "has stopped responding":
# "CORE-SW-01 is responding again. Response time is 3 milliseconds."
_NODE_RESPONDING_AGAIN = re.compile(r"\bis\s+responding\s+again\b", re.IGNORECASE)

# Câu của CHÍNH TRẠM: "Node <tên> is Down." / "Node <tên> is Up.". Tên trạm có thể
# trùng tiền tố tên cổng (Te1-SW, Tunnel5-SW), nên câu dạng này LUÔN là sự cố trạm.
_NODE_STATE_SENTENCE = re.compile(
    r"^node\s+.+?\s+is\s+(?P<state>down|up)\s*[.!]?$", re.IGNORECASE
)

# Câu ĐỔI TRẠNG THÁI của chính trạm: "Node <tên> is Up.". Theo quyết định của
# NGƯỜI VẬN HÀNH, câu này LUÔN được xử lý như một PHỤC HỒI của trạm (ghi log, lên
# nhật ký, gửi âm thanh NODE_UP) — có hay không có sự cố NODE_DOWN đang mở. Câu
# phục hồi mất kết nối tương ứng của SolarWinds là
# "… is responding again. Response time is … milliseconds.".
_NODE_UP_SENTENCE = re.compile(r"^node\s+.+?\s+is\s+up\s*[.!]?$", re.IGNORECASE)


def _node_sentence_state(text: str) -> str:
    """'down' | 'up' khi câu nói về chính TRẠM (không phải cổng của trạm); '' nếu không."""
    value = re.sub(r"\s+", " ", text or "").strip()
    if not value or _parse_port_event(value):
        return ""
    if _NODE_RESPONDING_AGAIN.search(value):
        return "up"
    if _NODE_TIMEOUT_MESSAGE.search(value):
        return "down"
    match = _NODE_STATE_SENTENCE.match(value)
    return match.group("state").casefold() if match else ""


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
_NEIGHBOR_TAIL   = re.compile(r"\s+(?:went|came|changed\s+state(?:\s+to)?)$", re.IGNORECASE)
_STATION_SEPARATORS = (" - ", " – ", " — ")
_IFACE_HEAD = re.compile(rf"^(?:{_IFACE_TOKEN})", re.IGNORECASE)
# Trạng thái của dạng cổng nằm ở TỪ CUỐI CÂU: "... · <mô tả> Up|Down".
_PORT_STATE    = re.compile(r"\s+(?P<state>up|down)\s*[.!]?\s*$", re.IGNORECASE)
# Ngăn cách giữa TÊN CỔNG và phần "kết nối tới": " · " (SolarWinds thật) hoặc
# " . " (bản cũ). Câu BA PHẦN dùng " - " / " – " / " — " — xem _split_port_and_target.
_PORT_DESC_SEP = re.compile(r"\s+[·•]\s+|\s+\.\s+")
# Đuôi câu MẤT KẾT NỐI của SolarWinds: câu không kết thúc bằng "Down" nên hậu tố
# trạng thái không cắt được, phải cắt riêng để khoá ra đúng TÊN TRẠM.
_CONNECTIVITY_TAIL = re.compile(
    r"\s+(?:has\s+stopped\s+responding|is\s+responding\s+again|"
    r"lost\s+connectivity|is\s+unreachable|unreachable)\b.*$",
    re.IGNORECASE | re.DOTALL,
)


def _split_port_and_target(rest: str) -> tuple[str, str]:
    """'<cổng>[<dấu ngăn><kết nối tới>]' → ('<cổng>', '<kết nối tới>').

    Phần sau tên cổng là trường "kết nối tới trạm / dịch vụ khác" của SolarWinds.
    Nó được ngăn với tên cổng bằng " · " / " . " (dạng cũ) VÀ bằng " - " / " – " /
    " — " khi câu có BA PHẦN:

        ThoiLai-SW.spc-scada.com - GigabitEthernet1/0/11 - Gi1/0/11 Down
        TC1-VTU-SW.spc-scada.com - Port-channel3 - Po3 Down

    Tên cổng LUÔN là phần ĐẦU (đã khớp `_IFACE_HEAD` trước khi gọi hàm này), nên
    " - " đứng sau nó không bao giờ cắt vào tên trạm có dấu "-" bên trong
    (TC1-VTU-SW, 110kV-DuLong-SW). Không thấy dấu ngăn sau tên cổng thì giữ nguyên
    cả phần đó như cũ.
    """
    parts = _PORT_DESC_SEP.split(rest, 1)
    port = _TRAILING_PUNCT.sub("", parts[0]).strip()
    desc = parts[1] if len(parts) > 1 else ""
    match = _IFACE_TOKEN_RE.match(port)
    if not match:
        return port, desc
    remainder = port[match.end():]
    for separator in _STATION_SEPARATORS:
        if remainder.startswith(separator):
            port = match.group(0)
            target = remainder[len(separator):].strip()
            if not desc:
                desc = target
            break
    return port, desc


def _split_port_endpoints(text: str) -> tuple[str, str, str]:
    """'<trạm> - <cổng>[<dấu ngăn><kết nối tới>]' → ('<trạm>', '<cổng>', '<kết nối tới>'); ('', '', '') nếu không khớp."""
    for separator in _STATION_SEPARATORS:
        start = 0
        while True:
            index = text.find(separator, start)
            if index <= 0:
                break
            rest = text[index + len(separator):].strip()
            if rest and _IFACE_HEAD.match(rest):
                port, desc = _split_port_and_target(rest)
                return text[:index].strip(), port, desc
            start = index + 1
    return "", "", ""


def _split_station_interface(text: str) -> tuple[str, str]:
    """'<trạm> - <cổng>[<dấu ngăn><kết nối tới>]' → ('<trạm>', '<cổng>'); ('', '') nếu không khớp."""
    station, port, _desc = _split_port_endpoints(text)
    return station, port


def _station_before_interface(text: str) -> str:
    """'<trạm> - <cổng> · <mô tả> Up|Down' → '<trạm>'; chuỗi rỗng nếu không khớp."""
    return _split_station_interface(text)[0]


def _parse_port_event(text: str):
    """'<trạm> - <cổng>[<dấu ngăn><kết nối tới>] <Up|Down>' → (trạm, cổng, 'up'|'down') | None.

    Đây là dạng THÔNG BÁO CỔNG của SolarWinds: trạng thái là từ CUỐI câu, tên cổng
    là phần thứ hai (giữa ' - ' và dấu ngăn với phần "kết nối tới"). Nhận dạng theo
    CẤU TRÚC câu, không theo chữ trong phần "kết nối tới": nội dung kiểu
    "Node Down link Up" không được phép lái kết quả phân loại.
    """
    if not text:
        return None
    value = re.sub(r"\s+", " ", text).strip()
    state_match = _PORT_STATE.search(value)
    if not state_match:
        return None
    station, port, _desc = _split_port_endpoints(value[:state_match.start()].strip())
    if not station or not port:
        return None
    return station, port, state_match.group("state").casefold()


# Điểm cuối (mô tả cổng) có thể còn dấu bao quanh và từ trạng thái ở cuối:
# '*TC1-DTP-SW2* Down' → 'TC1-DTP-SW2'.
_ENDPOINT_STATE = re.compile(r"(?:\s+is)?\s+(?:up|down)\s*[.!]?$", re.IGNORECASE)

# ĐIỂM CUỐI chỉ là TÊN THIẾT BỊ khi mô tả (sau khi đã bỏ từ trạng thái và dấu câu)
# là MỘT từ: "BC-SW-bak", "TC1-DTP-SW2", "Camera". Mô tả nhiều từ
# ("***Access port vlan 66***") chỉ là GHI CHÚ của người cấu hình, không phải tên
# thiết bị đầu kia ⇒ KHÔNG có điểm cuối, dòng hiển thị giữ nguyên câu gốc.
_ENDPOINT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# Tiền tố CHỈ HƯỚNG ở đầu mô tả: "to ThapChamSW1", "Connect to". Từ chỉ hướng tự nó
# không phải tên thiết bị, phải bỏ trước khi xét tên: "Connect to" ⇒ KHÔNG có điểm
# cuối; "to ThapChamSW1" ⇒ điểm cuối là "ThapChamSW1".
_ENDPOINT_DIRECTION = re.compile(
    r"^(?:connect(?:ed)?\s+to|link\s+to|uplink\s+to|to)(?:\s+|$)",
    re.IGNORECASE,
)


def _clean_endpoint(text: str) -> str:
    """Mô tả điểm cuối ĐÃ SẠCH: bỏ từ Up/Down ở cuối, dấu `*` bao quanh, dấu câu thừa,
    tiền tố chỉ hướng ở đầu ("to", "connect to", "connected to", "link to", "uplink to").

    Chỉ trả về tên thiết bị khi phần còn lại là MỘT từ hợp lệ (`_ENDPOINT_NAME`); mô
    tả nhiều từ ("Access port vlan 66") hoặc còn ký tự lạ là ghi chú ⇒ trả về ""
    (không có điểm cuối). Mô tả tự nó là một TÊN CỔNG ("Gi1/0/11") cũng không phải
    điểm cuối: đó chỉ là tên cổng viết tắt được ghi lại lần nữa.
    """
    value = re.sub(r"\s+", " ", text or "").strip()
    previous = None
    while previous != value:
        previous = value
        value = _ENDPOINT_STATE.sub("", value).strip()
        value = value.strip("*").strip(" .,:;·•*")
        value = _ENDPOINT_DIRECTION.sub("", value).strip()
    if not value or _IFACE_TOKEN_RE.fullmatch(value):
        return ""
    return value if _ENDPOINT_NAME.match(value) else ""


def _port_endpoints(text: str) -> tuple[str, str, str]:
    """(trạm, cổng, ĐIỂM CUỐI) của dạng thông báo cổng; ('', '', '') nếu không khớp."""
    value = re.sub(r"\s+", " ", text or "").strip()
    if not value:
        return "", "", ""
    state_match = _PORT_STATE.search(value)
    body = value[:state_match.start()].strip() if state_match else value
    station, port, desc = _split_port_endpoints(body)
    if not station or not port:
        return "", "", ""
    return station, port, _clean_endpoint(desc)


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
        'CaiBe-SW.spc-scada.com has stopped responding (Request Timed Out)'
        'CaiBe-SW.spc-scada.com is responding again. Response time is 3 milliseconds.'
                                                             → 'CaiBe-SW.spc-scada.com'
        'Interface Gi0/1 on Node CORE-01 is Down' / '… is Up'→ 'CORE-01'
        'CORE-01', 'Phần mềm SDH / ROI Vision', tuyến SDH    → giữ nguyên

    Chỉ dùng khi DỰNG KHOÁ / ĐỐI CHIẾU: dữ liệu thô vẫn giữ nguyên để log CSV cũ
    (node còn cả câu kèm chữ Up/Down) khớp được với event mới.
    """
    value = re.sub(r"\s+", " ", (text or "")).strip()
    if not value:
        return ""

    # 1. Dạng cổng: '<trạm> - <cổng>[<dấu ngăn><kết nối tới>] Up|Down' → tên trạm là
    #    phần trước ' - <cổng>'; tên cổng vẫn được tách riêng ở extract_interface_name().
    station = _station_before_interface(value)
    if station:
        return station

    # 2. Câu MẤT KẾT NỐI: "… has stopped responding (Request Timed Out)",
    #    "… is responding again. Response time is N milliseconds.",
    #    "… lost connectivity", "… is unreachable". Cắt đuôi đó TRƯỚC khi bỏ hậu
    #    tố trạng thái, để khoá ra đúng TÊN TRẠM — trùng với khoá của
    #    "Node X is Down." và "Node X is Up." thì còi Node Down mới đóng được.
    value = _CONNECTIVITY_TAIL.sub("", value).strip()

    # 3. Bỏ hậu tố trạng thái TRƯỚC khi bỏ tiền tố/đuôi câu, để dạng cũ
    #    'Node 172.31.1.5:8080 Down' vẫn ra cùng kết quả với câu '… Up'.
    value = _strip_status_suffix(value)
    on_node = _ON_NODE_PART.search(value)
    if on_node:
        value = _strip_status_suffix(on_node.group(1).strip())
        # "The neighbor ... on Node X went down." / "... changed state to Down"
        value = _NEIGHBOR_TAIL.sub("", value).strip()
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

        BẤT BIẾN: không message nào được trả TYPE_NODE mà
        `describe_target()` lại đọc ra `target_type == "interface"` — nếu vi phạm
        thì còi Node Down hú lên nhưng event Up của cổng không đóng được (đúng lỗi
        người vận hành báo). Vì vậy mọi nhánh trả TYPE_NODE đều phải chắc chắn câu
        đó KHÔNG nhắc tới cổng.
        """
        if not message:
            return None

        # 0. Dòng TRẠNG THÁI THÀNH VIÊN của một Group ("Group … is in a Warning
        #    state due to member status …") KHÔNG phải sự cố: bỏ qua ngay đầu hàm,
        #    trước mọi nhánh khác. Nếu không, chữ "Unreachable" trong đó bị đọc
        #    thành sự cố trạm (hú còi Node Down sai) hoặc cả câu bị đọc thành sự cố
        #    cổng vì GUID của group giống tên cổng ("MAPS-fa12ef61-…").
        if _GROUP_MEMBER_STATE.match(message):
            return None

        # 1. Dạng CỔNG của SolarWinds: '<trạm> - <cổng> · <mô tả> <Up|Down>'.
        #    Trạng thái lấy từ TỪ CUỐI CÂU, không lấy từ chữ trong mô tả. Nhận
        #    theo cấu trúc nên đúng với mọi tên cổng, kể cả tên chưa từng gặp.
        port_event = _parse_port_event(message)
        if port_event is not None:
            return TYPE_INTERFACE if port_event[2] == "down" else TYPE_UP

        # 1b. Láng giềng định tuyến ("The neighbor ... on Node X went down."): sự cố
        #     mức CỔNG (3 tiếng cảnh báo), không phải Node Down. Trước đây câu này
        #     bị xếp NODE_DOWN vì có chữ "Node ... down": hú còi mà không câu phục
        #     hồi nào đóng được. Láng giềng lên lại thì bỏ qua, để không đóng nhầm
        #     cảnh báo Node Down thật của chính trạm đó.
        if _NEIGHBOR_EVENT.search(message):
            return TYPE_INTERFACE if re.search(r"\bdown\b", message, re.IGNORECASE) else None

        # 2. Câu của CHÍNH TRẠM ("Node X is Down/Up.", "X has stopped responding
        #    (Request Timed Out)", "X is responding again..."): luôn là sự cố /
        #    phục hồi của trạm, kể cả khi tên trạm trùng tiền tố tên cổng.
        node_state = _node_sentence_state(message)
        if node_state:
            return TYPE_NODE if node_state == "down" else TYPE_UP

        # 3. Kiểm tra UP (Phục hồi) — Ưu tiên nhận diện tin vui trước
        if _UP_KEYWORDS.search(message) and "down" not in message.lower():
            return TYPE_UP

        msg_lower = message.lower()
        has_down = bool(
            _NODE_DOWN_MESSAGE.search(message)
            or (_INTERFACE_KEYWORDS.search(message) and re.search(r"\bdown\b", message, re.IGNORECASE))
        )

        # 4. Bắt rộng các cảnh báo Down. Không lọc quá chặt ở đây vì user đã có
        #    bộ lọc riêng (whitelist/blacklist/keyword) để chặn sau; mục tiêu là
        #    tránh bỏ sót event quan trọng.
        if has_down:
            # Câu nói rõ "… node … down" mà KHÔNG có tên cổng thật ⇒ sự cố TRẠM,
            # kể cả khi tên trạm trùng tiền tố tên cổng (GiongTrom-SW, Posco-SW…).
            if _NODE_DOWN_MESSAGE.search(message) and not _IFACE_TOKEN_RE.search(message):
                return TYPE_NODE
            if _INTERFACE_KEYWORDS.search(message):
                return TYPE_INTERFACE
            return TYPE_NODE

        # 5. Trạm timeout / mất kết nối (câu của SolarWinds không có chữ "down").
        is_node_down = (
            bool(_NODE_TIMEOUT_MESSAGE.search(message))
            or any(k in msg_lower for k in ["lost connectivity", "unreachable", "stopped responding"])
        )
        if is_node_down:
            # Câu có nhắc cổng thì đây là sự cố CỔNG, không phải sự cố trạm: giữ
            # đúng bất biến ở đầu hàm.
            if _IFACE_MENTION.search(message):
                return TYPE_INTERFACE
            return TYPE_NODE

        return None

    @staticmethod
    def is_recovery_type(event_type: str) -> bool:
        """True với mọi loại mang nghĩa "đã phục hồi" (NODE_UP / SDH_UP / SDH_SCREEN_UP)."""
        return (event_type or "") in RECOVERY_TYPES

    @classmethod
    def recovery_kind(cls, event: dict) -> str:
        """
        Phục hồi CỦA CÁI GÌ: NODE_UP | INTERFACE_UP | SDH_UP | SDH_SCREEN_UP | MONITOR_UP.

        Event không phải phục hồi thì trả về nguyên event_type. Với phục hồi, phân
        biệt node / cổng / tuyến SDH / màn hình SDH từ loại đã ghi (SDH_UP,
        SDH_SCREEN_UP trong CSV) hoặc từ tên trạm + câu thông báo. Sự cố nạp lại từ
        log CSV chỉ có `node` (message rỗng) nên vẫn phải nhận ra đúng SDH.

        MONITOR_UP (giám sát SolarWinds trở lại) trả về NGUYÊN MONITOR_UP.
        """
        event_type = (event.get("event_type") or "").strip()
        if event_type in (TYPE_SDH_UP, TYPE_SDH_SCREEN_UP, TYPE_MONITOR_UP):
            return event_type
        if event_type != TYPE_UP:
            return event_type

        msg = (event.get("message") or event.get("msg") or "").strip()
        node = (event.get("node") or "").strip()
        # Bản ghi cũ chỉ còn `node` (đôi khi chính là cả câu thông báo).
        text = msg or node
        upper = f"{node} {msg}".upper()
        if msg.upper().startswith("[VISION]") or node.casefold() in _VISION_SDH_NODES:
            return TYPE_SDH_SCREEN_UP if "ROI" in upper else TYPE_SDH_UP
        if _node_sentence_state(text):
            return TYPE_UP
        if cls.extract_interface_name(text) or _INTERFACE_KEYWORDS.search(text):
            return TYPE_INTERFACE_UP
        return TYPE_UP

    @classmethod
    def voice_kind(cls, event: dict) -> str:
        """
        Loại câu đọc cho một event. Event sự cố: chính event_type. Event phục hồi:
        loại phục hồi riêng (NODE_UP / INTERFACE_UP / SDH_UP / SDH_SCREEN_UP).
        """
        return cls.recovery_kind(event)

    @staticmethod
    def normalize_node_key(node: str) -> str:
        """Khoá tên trạm để ghép cặp Down–Up (xem `normalize_node_key` cấp module)."""
        return normalize_node_key(node)

    @staticmethod
    def is_node_status_up_sentence(message: str) -> bool:
        """True với câu dạng "Node <tên> is Up." — câu ĐỔI TRẠNG THÁI của trạm.

        Chỉ nhận dạng CÂU; việc xử lý là quyết định của tầng trên: theo người vận
        hành, câu này LUÔN là một phục hồi của trạm (xem `ui_dashboard._process_events`).

        KHÔNG tính "… is responding again. Response time is … milliseconds." (câu phục
        hồi mất kết nối) và KHÔNG tính câu cổng
        ("<trạm> - <cổng> · <mô tả> Up").
        """
        value = re.sub(r"\s+", " ", message or "").strip()
        if not value or _parse_port_event(value) or _NODE_RESPONDING_AGAIN.search(value):
            return False
        return bool(_NODE_UP_SENTENCE.match(value))

    @staticmethod
    def is_neighbor_event(message: str) -> bool:
        return bool(message and _NEIGHBOR_EVENT.search(message))

    @staticmethod
    def extract_interface_name(message: str) -> str:
        if not message:
            return ""
        # Dạng cổng của SolarWinds: tên cổng là phần thứ hai của câu (giữa ' - ' và
        # dấu ngăn với phần "kết nối tới" / mô tả).
        port_event = _parse_port_event(message)
        if port_event is not None:
            return port_event[1]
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
        """Mục tiêu của một event: trạm, cổng, ĐIỂM ĐẦU – ĐIỂM CUỐI và câu hiển thị.

        Khoá `node`, `interface`, `target_type`, `is_neighbor` giữ NGUYÊN giá trị
        như trước (mọi khoá ghép cặp Down–Up dựng từ đó). Thêm:
          * `endpoint_a`  — tên trạm đầu;
          * `endpoint_b`  — trường "kết nối tới" của câu cổng: phần sau " · " (dạng
            thật) hoặc phần THỨ BA của câu ba phần
            ('ThoiLai-SW.spc-scada.com - GigabitEthernet1/0/11 - Gi1/0/11 Down'),
            khi phần đó là MỘT TÊN THIẾT BỊ (một từ không khoảng trắng, bắt đầu
            bằng chữ/số, chỉ gồm chữ, số, `-`, `_`, `.`: "BC-SW-bak", "TC1-DTP-SW2",
            "Camera"); đã bỏ từ Up/Down ở cuối, dấu `*` bao quanh, dấu câu thừa và
            tiền tố chỉ hướng ở đầu ("to ThapChamSW1" ⇒ "ThapChamSW1", "Connect to"
            ⇒ ""). Nhiều từ ("Access port vlan 66") là GHI CHÚ và phần chỉ là tên
            cổng viết tắt ("Gi1/0/11", "Po3") đều ⇒ "" (không có điểm cuối);
          * `raw_line`    — cả câu gốc đã gộp khoảng trắng;
          * `display_target` — sự cố CỔNG đủ trạm + cổng + điểm cuối thì hiện
            "<trạm> [<cổng>] → <điểm cuối>"; thiếu điểm cuối (câu cổng chỉ có ghi
            chú, câu láng giềng, dòng log chỉ còn tên trạm) thì hiện NGUYÊN DÒNG,
            không cắt.

        Riêng event MẤT GIÁM SÁT / GIÁM SÁT TRỞ LẠI (MONITOR_LOST / MONITOR_UP) LUÔN
        là mục tiêu loại TRẠM với tên CỐ ĐỊNH `"Giám sát SolarWinds"` — chúng thuộc
        về chính việc giám sát, không phải một thiết bị trên mạng.
        """
        msg = (event.get("message") or event.get("msg") or "").strip()
        node = (event.get("node") or "").strip()
        # MẤT GIÁM SÁT / GIÁM SÁT TRỞ LẠI: mục tiêu là "trạm" CỐ ĐỊNH của chính việc
        # giám sát, không phải một thiết bị trên mạng. Nhận theo `event_type` để câu
        # thông báo (chứa chữ "SolarWinds") không bao giờ bị đọc thành tên cổng/trạm.
        if (event.get("event_type") or "").strip() in (TYPE_MONITOR_LOST, TYPE_MONITOR_UP):
            return {
                "node": MONITOR_NODE_NAME,
                "interface": "",
                "display_target": MONITOR_NODE_NAME,
                "target_type": "node",
                "is_neighbor": False,
                "endpoint_a": MONITOR_NODE_NAME,
                "endpoint_b": "",
                "raw_line": re.sub(r"\s+", " ", msg or node).strip(),
            }
        # Sự cố nạp lại từ log CSV chỉ còn trường `node`. Trên SolarWinds thật
        # `node` chính là cả câu thông báo, nên phải tách tên cổng từ đó, nếu
        # không sự cố nạp lại sẽ không bao giờ được event Up thật gỡ.
        text = msg or node
        raw_line = re.sub(r"\s+", " ", text).strip()
        # Câu của chính trạm không bao giờ là cổng, dù tên trạm giống tên cổng.
        # Dòng ĐẠI DIỆN cho LOẠT láng giềng cũng là sự cố TRẠM: chuỗi nhật ký của nó
        # liệt kê tên nhiều trạm, không được đọc ra tên cổng từ chính chuỗi đó.
        node_sentence = _node_sentence_state(text)
        interface_name = (
            "" if (node_sentence or event.get("is_neighbor_burst"))
            else cls.extract_interface_name(text)
        )
        parsed_node = cls.extract_node_name(text)
        base_node = normalize_station_name(node or parsed_node)
        is_neighbor = cls.is_neighbor_event(msg)
        _station, _port, endpoint_b = _port_endpoints(text)
        if not base_node:
            base_node = normalize_station_name(_station)
        endpoint_a = base_node
        if interface_name or is_neighbor:
            # Sự cố mức CỔNG / láng giềng: chỉ hiện dạng mũi tên khi biết ĐỦ
            # trạm, cổng và điểm cuối; còn lại giữ nguyên cả dòng cho người trực.
            if base_node and interface_name and endpoint_b:
                display_target = f"{base_node} [{interface_name}] → {endpoint_b}"
            else:
                display_target = raw_line or interface_name or base_node or "-"
            target_type = "interface" if interface_name else "node"
        else:
            display_target = base_node or "-"
            target_type = "node"
        return {
            "node": base_node,
            "interface": interface_name,
            "display_target": display_target,
            "target_type": target_type,
            "is_neighbor": is_neighbor,
            "endpoint_a": endpoint_a,
            "endpoint_b": endpoint_b,
            "raw_line": raw_line,
        }

    @classmethod
    def target_key(cls, event_or_meta: dict) -> str:
        """KHOÁ MỤC TIÊU dùng chung cho khung ghim, cảnh báo đang tồn tại và bộ đếm
        sự cố lặp: khoá TRẠM, cộng `|interface|<cổng>` khi sự cố thuộc một cổng.

        Nhận cả event thô lẫn dict `describe_target()` trả về, nhờ đó mọi tầng dựng
        khoá từ CÙNG một hàm (câu Down và câu Up của cùng đối tượng luôn ra một khoá).
        """
        meta = event_or_meta if isinstance(event_or_meta, dict) else {}
        # CHỈ coi là kết quả `describe_target()` khi dict có ĐỦ hai khoá `interface`
        # và `target_type`. Giao diện còn gắn riêng `display_target` vào chính EVENT
        # (xem `_render_row`), nên nếu chỉ nhìn khoá đó thì một event cổng thô bị
        # đọc thành meta và mất phần `|interface|<cổng>`.
        if not ("interface" in meta and "target_type" in meta):
            meta = cls.describe_target(meta)
        node_key = normalize_node_key(meta.get("node", "") or "")
        interface = (meta.get("interface") or "").casefold()
        if meta.get("target_type") == "interface" and interface:
            return f"{node_key}|interface|{interface}"
        return node_key

    @classmethod
    def is_sdh_event(cls, event: dict) -> bool:
        """True với event của tuyến SDH / màn hình ROI (Vision) — không ghép cặp theo khoá trạm."""
        if not isinstance(event, dict):
            return False
        if (event.get("event_type") or "").strip() in (
            TYPE_SDH_DOWN, TYPE_SDH_STUCK, TYPE_SDH_UP, TYPE_SDH_SCREEN_UP,
        ):
            return True
        msg = (event.get("message") or event.get("msg") or "").strip()
        node = (event.get("node") or "").strip()
        return msg.upper().startswith("[VISION]") or node.casefold() in _VISION_SDH_NODES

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
    def with_recovery_type(cls, event: dict) -> dict:
        """
        Gắn đúng loại PHỤC HỒI RIÊNG cho một event đã có sẵn `event_type`.

        Vision phát phục hồi SDH với loại chung NODE_UP; nếu để nguyên thì mọi tầng
        phía sau (cột LOẠI của nhật ký, khung ghim, CSV/Excel, câu đọc, chuông và cả
        thao tác xóa/ACK đối chiếu file log) đều thấy "node up". Đổi ngay tại cửa vào
        hệ thống để cả chuỗi dùng CHUNG một loại: SDH_UP (tuyến) / SDH_SCREEN_UP
        (màn hình ROI). Event không thuộc hai trường hợp đó trả về NGUYÊN (không copy).
        """
        if event.get("event_type") != TYPE_UP:
            return event
        kind = cls.recovery_kind(event)
        if kind not in (TYPE_SDH_UP, TYPE_SDH_SCREEN_UP):
            return event
        upgraded = dict(event)
        upgraded["event_type"] = kind
        return upgraded

    @classmethod
    def filter_events(cls, raw_events: list[dict]) -> list[dict]:
        """
        Nhận list các dict raw có key: time, node, message, severity
        Trả về list đã lọc, thêm key 'event_type'.

        Bộ lọc trạm/từ khoá của NGƯỜI VẬN HÀNH không được NUỐT câu PHỤC HỒI: event
        phục hồi bị các danh sách đó loại vẫn được trả về kèm `filtered_out = True`,
        để tầng giao diện còn đóng được sự cố đang mở của đúng mục tiêu đó. Event
        SỰ CỐ bị loại vẫn bỏ hẳn như cũ.
        """
        result = []
        for ev in raw_events:
            # Sự kiện đã được phân loại (ví dụ SDH_DOWN từ Vision) thì bỏ qua filter
            # trạm/từ khóa, nhưng vẫn chuẩn hoá loại PHỤC HỒI SDH.
            if ev.get("event_type"):
                result.append(cls.with_recovery_type(ev))
                continue

            node_name = (ev.get("node") or "").strip().lower()
            msg = ev.get("message", "") or ""
            msg_lower = msg.lower()

            # --- 1. Blacklist (Ưu tiên cao nhất) / 2. Whitelist / 3. Từ khoá ---
            is_blacklisted = any(b.lower() in node_name for b in cls.node_blacklist)
            is_whitelisted = (
                any(w.lower() in node_name for w in cls.node_whitelist)
                if cls.node_whitelist else True
            )
            has_blocked_keyword = any(k.lower() in msg_lower for k in cls.keyword_blacklist)

            etype = cls.classify(msg)
            if is_blacklisted or not is_whitelisted or has_blocked_keyword:
                # Câu PHỤC HỒI bị loại: giữ lại và ĐÁNH DẤU để giao diện đóng sự cố
                # đang mở (không log/nhật ký/âm thanh nếu không có gì để đóng).
                if cls.is_recovery_type(etype):
                    filtered = dict(ev)
                    filtered["event_type"] = etype
                    filtered["filtered_out"] = True
                    result.append(cls.with_recovery_type(filtered))
                continue

            if etype is not None:
                filtered = dict(ev)
                filtered["event_type"] = etype
                result.append(cls.with_recovery_type(filtered))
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
