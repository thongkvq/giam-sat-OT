"""
filters/incident_tracker.py
===========================
Nhận ra DÒNG LẶP của cùng một sự cố.

Trên SolarWinds thật, MỘT sự cố trạm sinh ra nhiều dòng (câu mất kết nối
"… has stopped responding (Request Timed Out)" rồi nhiều câu "Node … is Down."),
nên giọng đọc từng báo "3 nodes down" cho một trạm. Bộ đếm này giữ lại mốc thời
gian của lần ĐÃ BÁO gần nhất cho mỗi (đối tượng, khoá mục tiêu) và nói rõ dòng nào
là dòng lặp.

Thuần Python, KHÔNG import tkinter: dùng được ở mọi tầng và test được không cần GUI.
"""

import time
from typing import Callable

from .event_filter import EventFilter, TYPE_MONITOR_LOST, TYPE_MONITOR_UP

# Số khoá tối đa được nhớ. Khi vượt ngưỡng, khoá CŨ NHẤT bị bỏ để bộ nhớ không phình
# to mãi khi ứng dụng chạy nhiều tháng.
_DEFAULT_MAX_KEYS = 512

# Trạng thái của một event: "down" (sự cố) hoặc "up" (đã phục hồi).
_STATE_DOWN = "down"
_STATE_UP = "up"


class IncidentTracker:
    """Nhận ra sự cố MỚI (hoặc phục hồi MỚI) so với các dòng LẶP của cùng sự cố.

    `observe(event) -> bool`
        True  = sự cố / phục hồi MỚI, cần báo âm thanh;
        False = dòng LẶP của cùng sự cố, đã báo rồi.

    Quy tắc: event có CÙNG khoá mục tiêu (`EventFilter.target_key`) và CÙNG trạng
    thái với lần ĐƯỢC BÁO gần nhất của khoá đó, trong vòng `repeat_window_seconds`
    kể từ lần được báo ⇒ False. Mốc thời gian KHÔNG bị làm mới bởi các dòng lặp,
    nên một sự cố lặp kéo dài vẫn được báo lại sau mỗi cửa sổ. Mọi trường hợp khác
    ⇒ True và ghi nhớ. Down → Up → Down luôn là ba lần True.

    `repeat_window_seconds` mặc định 20 giây — quyết định của người vận hành: hai
    dòng cùng trạng thái của cùng mục tiêu trong vòng 20 giây là DÒNG LẶP; quá
    20 giây thì báo LẠI (thà kêu thừa còn hơn bỏ sót sự cố).

    Event SDH (SDH_DOWN, SDH_STUCK, SDH_UP, SDH_SCREEN_UP, hoặc trạm Vision),
    event láng giềng và event MẤT GIÁM SÁT (MONITOR_LOST / MONITOR_UP):
    LUÔN True, không theo dõi.
    """

    def __init__(
        self,
        repeat_window_seconds: float = 20,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = _DEFAULT_MAX_KEYS,
    ):
        self.repeat_window_seconds = float(repeat_window_seconds)
        self._clock = clock
        self._max_keys = max(1, int(max_keys))
        # khoá → (trạng thái, thời điểm ĐƯỢC BÁO)
        self._reported: dict[tuple[str, str], tuple[str, float]] = {}

    # ─── Public API ──────────────────────────────────────────────────────────

    def observe(self, event: dict) -> bool:
        """True nếu event này cần báo âm thanh; False nếu là dòng lặp của sự cố đã báo."""
        # MẤT GIÁM SÁT / GIÁM SÁT TRỞ LẠI: LUÔN True, không tính dòng lặp. Nhịp nhắc
        # lại tiếng của đợt mất do bộ canh trong giao diện tự quyết định theo ĐỢT mất,
        # không theo khoá trạm — nếu đếm ở đây thì đợt mất thứ hai trong vòng 20 giây
        # sẽ bị coi là dòng lặp và MẤT TIẾNG.
        if (event or {}).get("event_type") in (TYPE_MONITOR_LOST, TYPE_MONITOR_UP):
            return True
        if EventFilter.is_sdh_event(event) or EventFilter.is_neighbor_event(
            (event or {}).get("message") or (event or {}).get("msg") or ""
        ):
            return True

        key = self._key_of(event)
        if not key[1]:
            # Không dựng được KHOÁ MỤC TIÊU (câu lạ, tên trạm rỗng): mọi event như
            # vậy dùng CHUNG một khoá rỗng, nên nếu ghi nhớ thì event thứ hai trong
            # cửa sổ bị coi là dòng lặp của event thứ nhất và MẤT TIẾNG. Không đủ
            # tin cậy để nhận ra dòng lặp ⇒ luôn báo, không ghi nhớ.
            return True

        state = _STATE_UP if EventFilter.is_recovery_type(
            (event or {}).get("event_type", "")
        ) else _STATE_DOWN

        now = self._clock()
        remembered = self._reported.get(key)
        if remembered is not None:
            last_state, last_time = remembered
            # Cùng trạng thái và còn trong cửa sổ ⇒ dòng LẶP. KHÔNG cập nhật mốc
            # thời gian: sự cố lặp kéo dài vẫn được báo lại sau đúng một cửa sổ.
            if last_state == state and (now - last_time) < self.repeat_window_seconds:
                return False

        self._reported[key] = (state, now)
        self._evict_oldest()
        return True

    def reset(self):
        """Quên toàn bộ mốc đã nhớ (dùng khi nạp lại log / đổi phiên trực)."""
        self._reported.clear()

    def __len__(self) -> int:
        return len(self._reported)

    # ─── Internal ────────────────────────────────────────────────────────────

    @staticmethod
    def _key_of(event: dict) -> tuple[str, str]:
        """(đối tượng, khoá mục tiêu): cổng thì theo tên cổng, trạm thì theo tên trạm."""
        meta = EventFilter.describe_target(event if isinstance(event, dict) else {})
        if meta.get("target_type") == "interface" and meta.get("interface"):
            identity = meta["interface"]
        else:
            identity = meta.get("node", "")
        return identity, EventFilter.target_key(meta)

    def _evict_oldest(self):
        """Bỏ khoá cũ nhất khi bộ nhớ vượt ngưỡng."""
        overflow = len(self._reported) - self._max_keys
        if overflow <= 0:
            return
        oldest = sorted(self._reported.items(), key=lambda item: item[1][1])[:overflow]
        for key, _value in oldest:
            self._reported.pop(key, None)
