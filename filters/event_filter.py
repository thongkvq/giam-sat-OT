"""
filters/event_filter.py
=======================
Bộ lọc sự cố SolarWinds theo đúng tiêu chí Prompt SCADA:

BLACKLIST  : Dòng có "VLAN" hoặc "vlan" → BỎ QUA tuyệt đối
WHITELIST  : Phải có "Down" VÀ thuộc Interface hoặc Node Down
"""

import re
from typing import Optional

# ─── Kiểu sự cố sau lọc ───────────────────────────────────────────────────────
TYPE_NODE       = "NODE_DOWN"
TYPE_INTERFACE  = "INTERFACE_DOWN"
TYPE_UP         = "NODE_UP"      # Sự cố đã phục hồi
TYPE_IGNORED    = None          # bị blacklist / không khớp

# ─── Patterns ─────────────────────────────────────────────────────────────────
# Đã gỡ bỏ BLACKLIST vlan theo yêu cầu của user để tránh sót sự cố

_INTERFACE_KEYWORDS = re.compile(
    r'GigabitEthernet|TenGigabitEthernet|FastEthernet|Access\s*port|Interface|Port|VLAN|Vlan',
    re.IGNORECASE
)

_NODE_KEYWORDS = re.compile(
    r'Node\s+Down|node\s+is\s+down|trạm\s+mất\s+kết\s+nối|lost\s+connectivity|packet\s+loss|unreachable|down',
    re.IGNORECASE
)

_UP_KEYWORDS = re.compile(
    r'Node\s+is\s+Up|Operational\s+Status\s+is\s+Up|was\s+recovered|đã\s+hoạt\s+động\s+trở\s+lại|Up',
    re.IGNORECASE
)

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

        # 2. Kiểm tra sập trạm (NODE_DOWN) — Ưu tiên cao nhất cho sập toàn trạm
        # Mở rộng: chỉ cần có dấu hiệu sập thiết bị chính
        is_node_down = any(k in message.lower() for k in ["node down", "node is down", "connectivity", "unreachable"])
        if is_node_down:
            return TYPE_NODE

        # 3. Mặc định: Nếu có từ "down" (không phân biệt hoa thường) thì báo cáo hết là Interface
        # User sẽ dùng Blacklist để tự lọc sau.
        if "down" in message.lower():
            return TYPE_INTERFACE

        return None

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
