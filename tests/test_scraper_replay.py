"""Event CŨ hiện lại với phút lệch 1 KHÔNG được phát thành event MỚI.

Dữ liệu lấy từ log sự cố 13/10/2026: trang Events của SolarWinds đôi lúc in lại
một event đã có với phút lệch đi 1 (đồng hồ SolarWinds nhanh hơn máy khoảng 1 phút),
nên dấu vân tay `time|node|message[:60]` — vốn chứa nguyên chuỗi giờ — coi nó là mới.

Test đi qua đúng các hàm mà `_handle_scrape_result` dùng:
warm-up (`_deduplicate`) → `_enqueue_new_events` → `_take_pending_events`.
"""

import tempfile
import unittest
from collections import deque
from datetime import datetime, timedelta
from unittest import mock

from filters.event_filter import EventFilter
from scraper import solarwinds_scraper as sw
from scraper.solarwinds_scraper import SolarWindsScraper

# Không để test ghi vào logs/scraper_session.log thật của dự án.
sw.BASE_PATH = tempfile.mkdtemp(prefix="scraper_replay_test_")

THOILAI = "ThoiLai-SW.spc-scada.com"
CAIBE = "CaiBe-SW.spc-scada.com"
OTHER = "Other-SW.spc-scada.com"

REPLAY_LOG_PREFIX = "Bỏ qua event cũ hiện lại với giờ lệch:"
PAST_INSERT_LOG_PREFIX = "Bỏ qua event cũ chen vào quá khứ:"
FUTURE_MARKER_LOG_PREFIX = "Mốc giờ tương lai không dùng để xét bỏ event:"
PULLED_BACK_LOG_PREFIX = "Mốc giờ đáng tin đang ở tương lai, kéo về hiện tại:"

MYTHO = "MyTho-SW.spc-scada.com"


def iso(when: datetime) -> str:
    """Mốc giờ KHÔNG mơ hồ (ISO) — loại nhiễu ngày/tháng khỏi kịch bản."""
    return when.strftime("%Y-%m-%d %H:%M:%S")


def node_event(node: str, stamp: str, state: str = "Up") -> dict:
    """Một hàng event đúng dạng trang SolarWinds trả về sau khi qua filter.

    `event_type` lấy từ CHÍNH bộ lọc thật (`EventFilter.classify`), không phải chuỗi
    tự chế: quy tắc "chen vào quá khứ" chỉ áp cho loại PHỤC HỒI
    (`EventFilter.is_recovery_type`), nên test phải mang đúng tên loại thật
    (NODE_UP / NODE_DOWN).
    """
    message = f"Node {node} is {state}."
    return {
        "time": stamp,
        "node": node,
        "message": message,
        "event_type": EventFilter.classify(message),
    }


def interface_event(stamp: str, message: str) -> dict:
    """Hàng sự cố CỔNG: trên trang thật thẻ `<a>` bọc cả câu nên node == message."""
    return {
        "time": stamp,
        "node": message.rsplit(" ", 1)[0],
        "message": message,
        "event_type": EventFilter.classify(message),
    }


class ReplayHarness:
    """Chạy scraper thật qua đúng pipeline của `_handle_scrape_result`."""

    def __init__(self):
        self.emitted = []
        self.logged = []
        self.scraper = SolarWindsScraper(on_events=self.emitted.extend)
        real_log = self.scraper._session_log

        def spy(message):
            self.logged.append(message)
            real_log(message)

        self.scraper._session_log = spy

    def poll(self, rows: list) -> list:
        # `_handle_scrape_result` dựa vào _last_row_count để biết trang đã có dữ liệu.
        self.scraper._last_row_count = len(rows)
        return self.scraper._handle_scrape_result(list(rows))

    @property
    def replay_skips(self) -> list:
        return [m for m in self.logged if m.startswith(REPLAY_LOG_PREFIX)]

    @property
    def past_insertion_skips(self) -> list:
        return [m for m in self.logged if m.startswith(PAST_INSERT_LOG_PREFIX)]


class ReplayOldEventTests(unittest.TestCase):
    def test_replayed_old_event_with_one_minute_shift_is_not_emitted(self):
        """Chuỗi log sự cố 13/10/2026: 3 lần event cũ hiện lại, phút lệch 1."""
        h = ReplayHarness()

        # 07:10 — lần đầu, đúng: warm-up chỉ lập chỉ mục, KHÔNG phát.
        self.assertEqual(
            h.poll([node_event(THOILAI, "10/13/2026 7:11 AM"),
                    node_event(CAIBE, "10/13/2026 7:21 AM")]),
            [],
        )
        self.assertFalse(h.scraper._is_first_poll)

        # 08:34 — trang in lại event ThoiLai cũ với phút lệch 1 (7:12 thay vì 7:11).
        batch = h.poll([node_event(THOILAI, "10/13/2026 8:34 AM", "Down"),
                        node_event(THOILAI, "10/13/2026 7:12 AM")])
        self.assertEqual([ev["time"] for ev in batch], ["10/13/2026 8:34 AM"])

        # 09:18 — trang in lại event CaiBe cũ (7:20 thay vì 7:21).
        batch = h.poll([node_event(THOILAI, "10/13/2026 9:18 AM", "Down"),
                        node_event(CAIBE, "10/13/2026 7:20 AM")])
        self.assertEqual([ev["time"] for ev in batch], ["10/13/2026 9:18 AM"])

        # 12:41 — mở lại app, event 7:20 hiện lại lần nữa: dấu vân tay đã nhớ nên
        # bị chặn từ vòng lọc trùng, không sinh thêm dòng log nào.
        batch = h.poll([node_event(THOILAI, "10/13/2026 12:41 PM", "Down"),
                        node_event(CAIBE, "10/13/2026 7:20 AM")])
        self.assertEqual([ev["time"] for ev in batch], ["10/13/2026 12:41 PM"])

        self.assertEqual(
            h.replay_skips,
            [
                f"{REPLAY_LOG_PREFIX} 10/13/2026 7:12 AM "
                f"{node_event(THOILAI, '', 'Up')['message'][:60]}",
                f"{REPLAY_LOG_PREFIX} 10/13/2026 7:20 AM "
                f"{node_event(CAIBE, '', 'Up')['message'][:60]}",
            ],
        )
        # Không event cũ nào lọt vào batch phát ra UI.
        self.assertEqual(
            [ev["time"] for ev in h.emitted],
            ["10/13/2026 8:34 AM", "10/13/2026 9:18 AM", "10/13/2026 12:41 PM"],
        )
        self.assertEqual(len(h.scraper._pending_events), 0)

    def test_restart_warmup_indexes_replayed_row_so_it_is_never_emitted(self):
        """Mở lại app: warm-up lập chỉ mục cả hàng cũ đang nằm trên trang."""
        h = ReplayHarness()
        h.poll([node_event(THOILAI, "10/13/2026 7:11 AM"),
                node_event(THOILAI, "10/13/2026 7:12 AM"),
                node_event(CAIBE, "10/13/2026 7:20 AM"),
                node_event(CAIBE, "10/13/2026 7:21 AM")])

        self.assertEqual(h.emitted, [])
        self.assertEqual(h.poll([node_event(CAIBE, "10/13/2026 7:20 AM")]), [])


class RealEventNotLostTests(unittest.TestCase):
    def test_hot_events_are_never_skipped_as_replay(self):
        """Up 7:20 → Down 7:20 → Up 7:21 ở ba lượt quét: cả ba đều phải được phát."""
        h = ReplayHarness()
        h.poll([node_event(OTHER, "11/10/2026 7:19 AM")])   # warm-up, không phát

        first = h.poll([node_event(THOILAI, "11/10/2026 7:20 AM", "Up")])
        second = h.poll([node_event(THOILAI, "11/10/2026 7:20 AM", "Down")])
        third = h.poll([node_event(THOILAI, "11/10/2026 7:21 AM", "Up")])

        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(len(third), 1)          # trùng node+câu với lượt đầu, lệch 1 phút
        self.assertEqual(
            [ev["message"] for ev in h.emitted],
            [node_event(THOILAI, "", "Up")["message"],
             node_event(THOILAI, "", "Down")["message"],
             node_event(THOILAI, "", "Up")["message"]],
        )
        self.assertEqual(h.replay_skips, [])

    def test_old_event_without_a_seen_twin_is_still_emitted(self):
        """Event sinh ra lúc mất phiên (chưa từng thấy bản sinh đôi) vẫn phải phát.

        Đúng hình dạng thật của quãng mất kết nối: mọi event xảy ra trong lúc mất
        phiên cùng hiện ra ở MỘT lượt quét lại, nên chúng đều MỚI HƠN mốc cũ và
        không hàng nào bị quy tắc "chen vào quá khứ" bỏ oan.
        """
        h = ReplayHarness()
        h.poll([node_event(THOILAI, "12/10/2026 7:00 AM")])

        batch = h.poll([node_event(CAIBE, "12/10/2026 12:40 PM", "Down"),
                        node_event(CAIBE, "12/10/2026 12:00 PM", "Up")])

        self.assertEqual([ev["time"] for ev in batch],
                         ["12/10/2026 12:00 PM", "12/10/2026 12:40 PM"])
        self.assertEqual(h.replay_skips, [])
        self.assertEqual(h.past_insertion_skips, [])

    def test_unparsable_time_keeps_current_behaviour(self):
        """`_parse_event_time` trả None: giữ nguyên hành vi cũ (lọc trùng theo vân tay)."""
        h = ReplayHarness()
        h.poll([node_event(THOILAI, "11/10/2026 7:00 AM")])

        unknown = {"time": "không rõ", "node": THOILAI, "message": "Node ThoiLai is Up."}
        self.assertEqual(len(h.poll([unknown])), 1)
        self.assertEqual(h.poll([dict(unknown)]), [])   # lặp lại y hệt ⇒ vẫn bị chặn
        self.assertEqual(h.replay_skips, [])


class PastInsertionTests(unittest.TestCase):
    """Hàng CHƯA TỪNG THẤY mà giờ cũ hơn mốc giờ của lượt TRƯỚC đủ xa là event cũ hiện lại.

    Chuỗi log sự cố 13/10/2026: phiên giám sát bắt đầu lại lúc 15:59 (lúc warm-up
    trang không còn dòng 7:21 AM), nên `_looks_like_stale_replay` không có "bản sinh
    đôi" để so và dòng `10/13/2026 7:20 AM … is Up.` lọt qua ⇒ kêu chuông cho sự kiện
    đã xảy ra từ 10 giờ trước.
    """

    def test_event_inserted_into_the_past_is_skipped_without_a_seen_twin(self):
        h = ReplayHarness()
        stale = node_event(CAIBE, "10/13/2026 7:20 AM")

        # 15:59 — warm-up: trang toàn dòng buổi chiều, mới nhất 3:59 PM.
        self.assertEqual(
            h.poll([node_event(OTHER, "10/13/2026 3:40 PM", "Down"),
                    node_event(CAIBE, "10/13/2026 3:59 PM")]),
            [],
        )
        # Lượt sau thêm dòng tới 5:48 PM: vẫn trong "hiện tại" ⇒ phát bình thường.
        batch = h.poll([node_event(CAIBE, "10/13/2026 5:48 PM")])
        self.assertEqual([ev["time"] for ev in batch], ["10/13/2026 5:48 PM"])

        # 17:48 — dòng 7:20 AM hiện lại (chưa từng thấy bản sinh đôi nào) ⇒ KHÔNG phát.
        self.assertEqual(h.poll([node_event(CAIBE, "10/13/2026 5:48 PM"), stale]), [])

        # Lượt sau nữa: dấu vân tay đã nhớ nên không sinh thêm dòng log nào.
        self.assertEqual(h.poll([stale]), [])

        self.assertEqual(
            h.past_insertion_skips,
            [f"{PAST_INSERT_LOG_PREFIX} 10/13/2026 7:20 AM {stale['message'][:60]}"],
        )
        self.assertEqual(h.replay_skips, [])
        self.assertEqual(
            [ev["time"] for ev in h.emitted],
            ["10/13/2026 5:48 PM"],
        )
        self.assertEqual(len(h.scraper._pending_events), 0)

    def test_events_after_an_outage_are_all_emitted_oldest_first(self):
        """Mốc cũ 2:14 AM: mọi event xảy ra TRONG quãng mất kết nối đều mới hơn ⇒ phát đủ."""
        h = ReplayHarness()
        h.poll([node_event(OTHER, "10/13/2026 2:14 AM", "Down")])   # warm-up, mốc cũ 2:14

        batch = h.poll([
            node_event(MYTHO, "10/13/2026 3:22 AM", "Down"),
            node_event(CAIBE, "10/13/2026 2:20 AM", "Down"),
            node_event(THOILAI, "10/13/2026 2:44 AM"),
            node_event(THOILAI, "10/13/2026 2:43 AM", "Down"),
        ])

        self.assertEqual(
            [ev["time"] for ev in batch],
            ["10/13/2026 2:20 AM", "10/13/2026 2:43 AM",
             "10/13/2026 2:44 AM", "10/13/2026 3:22 AM"],
        )
        self.assertEqual(h.past_insertion_skips, [])

    def test_event_just_below_the_staleness_threshold_is_emitted(self):
        """Cũ hơn mốc cũ dưới 10 phút (lệch đồng hồ, hai event sát nhau) ⇒ vẫn phát."""
        h = ReplayHarness()
        h.poll([node_event(OTHER, "10/13/2026 12:00 PM", "Down")])

        batch = h.poll([node_event(MYTHO, "10/13/2026 11:55 AM", "Down")])

        self.assertEqual([ev["time"] for ev in batch], ["10/13/2026 11:55 AM"])
        self.assertEqual(h.past_insertion_skips, [])

    def test_unparsable_time_is_emitted(self):
        """Không đọc được giờ ⇒ phát như cũ (không có gì để so với mốc cũ)."""
        h = ReplayHarness()
        h.poll([node_event(OTHER, "10/13/2026 12:00 PM", "Down")])

        batch = h.poll([{"time": "không rõ", "node": MYTHO,
                         "message": "Node MyTho-SW.spc-scada.com is Down."}])

        self.assertEqual(len(batch), 1)
        self.assertEqual(h.past_insertion_skips, [])

    def test_first_scan_after_empty_warmup_has_no_old_marker(self):
        """Warm-up trống ⇒ chưa có mốc cũ: event cũ đầu tiên vẫn phải được phát."""
        h = ReplayHarness()
        for _ in range(3):
            self.assertEqual(h.poll([]), [])
        self.assertFalse(h.scraper._is_first_poll)

        batch = h.poll([node_event(CAIBE, "10/13/2026 7:20 AM")])

        self.assertEqual(len(batch), 1)
        self.assertEqual(h.past_insertion_skips, [])


class PastInsertionNeverDropsIncidentsTests(unittest.TestCase):
    """Quy tắc "chen vào quá khứ" CHỈ áp cho câu PHỤC HỒI.

    Mốc giờ của lượt trước có thể sai (một hàng lệch về tương lai); nếu quy tắc áp
    cho cả câu sự cố thì mọi câu Down thật sau đó bị bỏ trong im lặng — với người
    vận hành, thiếu tiếng cảnh báo là bỏ sót sự cố, nên khi không chắc thì PHÁT.
    Từ bản sửa này quy tắc sinh đôi lệch phút (`_looks_like_stale_replay`) cũng CHỈ
    áp cho câu PHỤC HỒI (xem `ReplayedDownRowIsNeverSkippedTests`).
    """

    def _marker_at_5_48_pm(self, h: ReplayHarness):
        """Warm-up 3:59 PM rồi lượt 5:48 PM ⇒ mốc của lượt TRƯỚC cho lượt kế là 5:48 PM."""
        h.poll([node_event(OTHER, "10/13/2026 3:40 PM", "Down"),
                node_event(CAIBE, "10/13/2026 3:59 PM")])
        batch = h.poll([node_event(CAIBE, "10/13/2026 5:48 PM")])
        self.assertEqual([ev["time"] for ev in batch], ["10/13/2026 5:48 PM"])

    def test_node_down_older_than_the_previous_marker_is_still_emitted(self):
        """1b — `10/13/2026 7:20 AM Node CaiBe-SW… is Down.` (NODE_DOWN) phải được phát."""
        h = ReplayHarness()
        self._marker_at_5_48_pm(h)

        node_down = node_event(CAIBE, "10/13/2026 7:20 AM", "Down")
        self.assertEqual(node_down["event_type"], "NODE_DOWN")

        batch = h.poll([node_event(CAIBE, "10/13/2026 5:48 PM"), node_down])

        self.assertEqual([ev["time"] for ev in batch], ["10/13/2026 7:20 AM"])
        self.assertEqual(h.past_insertion_skips, [])

    def test_interface_down_older_than_the_previous_marker_is_still_emitted(self):
        """1b — hàng sự cố CỔNG (INTERFACE_DOWN) cũ hơn mốc cũ cũng phải được phát."""
        h = ReplayHarness()
        self._marker_at_5_48_pm(h)

        port_down = interface_event("10/13/2026 7:21 AM",
                                    "A-SW - GigabitEthernet1/0/1 · B-SW Down")
        self.assertEqual(port_down["event_type"], "INTERFACE_DOWN")

        batch = h.poll([node_event(CAIBE, "10/13/2026 5:48 PM"), port_down])

        self.assertEqual([ev["time"] for ev in batch], ["10/13/2026 7:21 AM"])
        self.assertEqual(h.past_insertion_skips, [])

    def test_recovery_row_older_than_the_previous_marker_is_still_skipped(self):
        """1a — cùng mốc 5:48 PM: `10/13/2026 7:20 AM … is Up.` vẫn bị bỏ như cũ."""
        h = ReplayHarness()
        self._marker_at_5_48_pm(h)

        stale = node_event(CAIBE, "10/13/2026 7:20 AM")
        self.assertEqual(stale["event_type"], "NODE_UP")

        self.assertEqual(h.poll([node_event(CAIBE, "10/13/2026 5:48 PM"), stale]), [])

        self.assertEqual(
            h.past_insertion_skips,
            [f"{PAST_INSERT_LOG_PREFIX} 10/13/2026 7:20 AM {stale['message'][:60]}"],
        )

    def test_incident_row_without_a_known_type_is_emitted(self):
        """Không rõ loại (thiếu `event_type`) ⇒ PHÁT: bỏ nhầm sự cố là mất cảnh báo."""
        h = ReplayHarness()
        self._marker_at_5_48_pm(h)

        unknown_type = {"time": "10/13/2026 7:22 AM", "node": MYTHO,
                        "message": f"Node {MYTHO} is Down."}

        self.assertEqual(len(h.poll([dict(unknown_type)])), 1)
        self.assertEqual(h.past_insertion_skips, [])


class ReplayedDownRowIsNeverSkippedTests(unittest.TestCase):
    """Quy tắc sinh đôi lệch phút CHỈ áp cho câu PHỤC HỒI (đổi kỳ vọng so với bản cũ).

    Bản cũ áp `_looks_like_stale_replay` cho MỌI loại: một câu NODE_DOWN in lại với
    phút lệch (đúng hình dạng hai lần rớt THẬT của cùng trạm, cách nhau vài chục giây)
    bị bỏ ⇒ mất tiếng cảnh báo. Người vận hành chốt: thấy Down là phải báo, thà kêu
    thừa còn hơn im.
    """

    def test_reprinted_down_row_with_a_seen_twin_is_still_emitted(self):
        h = ReplayHarness()

        # Warm-up: dòng Down 7:19 AM đã nằm trên trang ⇒ vào chỉ mục phụ (bản sinh đôi
        # cho dòng 7:20 AM in lại sau này). Mốc giờ mới nhất: 3:59 PM.
        self.assertEqual(
            h.poll([node_event(CAIBE, "10/13/2026 7:19 AM", "Down"),
                    node_event(OTHER, "10/13/2026 3:59 PM", "Down")]),
            [],
        )

        # 5:48 PM — dòng mới, nóng ⇒ phát bình thường (không phải bản in lại).
        self.assertEqual(
            [ev["time"] for ev in h.poll([node_event(CAIBE, "10/13/2026 5:48 PM", "Down")])],
            ["10/13/2026 5:48 PM"],
        )

        # 7:20 AM hiện lại: lệch 1 phút so với bản đã thấy VÀ cũ hơn mốc 5:48 PM rất xa
        # — đủ cả hai điều kiện của quy tắc sinh đôi, nhưng đây là câu SỰ CỐ nên vẫn phát.
        stale = node_event(CAIBE, "10/13/2026 7:20 AM", "Down")
        self.assertEqual(stale["event_type"], "NODE_DOWN")

        batch = h.poll([node_event(CAIBE, "10/13/2026 5:48 PM", "Down"), stale])

        self.assertEqual([ev["time"] for ev in batch], ["10/13/2026 7:20 AM"])
        self.assertEqual(h.replay_skips, [])
        self.assertEqual(h.past_insertion_skips, [])


class FutureMarkerTests(unittest.TestCase):
    """Hàng có giờ ở TƯƠNG LAI không được dùng làm mốc để xét bỏ event.

    Một hàng ngày/tháng mơ hồ bị hiểu ngược (hoặc đồng hồ thiết bị sai) đẩy mốc lên
    tương lai; mốc đó khiến mọi câu Down/Up THẬT sau đó bị coi là "cũ hiện lại".
    Hàng như vậy bị bỏ khỏi phần tính mốc ĐÁNG TIN, còn `_latest_event_time` (con số
    "mới nhất đọc được", dùng để chẩn đoán) vẫn ghi lại đúng như trang in.
    """

    def test_row_in_the_future_does_not_become_the_decision_marker(self):
        h = ReplayHarness()
        now = datetime.now()
        ahead = iso(now + timedelta(hours=3))

        h.poll([node_event(OTHER, ahead)])     # warm-up: hàng có giờ vô lý
        h.poll([node_event(OTHER, ahead)])     # trang in lại y hệt ở lượt sau

        marker = h.scraper._latest_trusted_event_time
        self.assertTrue(
            marker is None or marker <= now + timedelta(minutes=5),
            f"mốc dùng để xét bỏ event bị đẩy lên tương lai: {marker}",
        )
        # Chuỗi giờ vô lý chỉ sinh ĐÚNG MỘT dòng log dù hàng hiện lại nhiều lượt.
        skips = [m for m in h.logged if m.startswith(FUTURE_MARKER_LOG_PREFIX)]
        self.assertEqual(len(skips), 1, skips)
        self.assertIn(ahead, skips[0])

    def test_recovery_row_is_still_emitted_when_the_marker_is_in_the_future(self):
        """Mốc tương lai do phiên TRƯỚC để lại bị kéo về now ⇒ câu phục hồi thật vẫn phát."""
        h = ReplayHarness()
        now = datetime.now()
        h.scraper._latest_event_time = now + timedelta(hours=5)
        h.scraper._latest_trusted_event_time = now + timedelta(hours=5)

        h.poll([node_event(OTHER, iso(now - timedelta(minutes=15)), "Down")])

        pulled_back = [m for m in h.logged if m.startswith(PULLED_BACK_LOG_PREFIX)]
        self.assertEqual(len(pulled_back), 1, pulled_back)

        up_stamp = iso(now + timedelta(seconds=30))
        batch = h.poll([node_event(CAIBE, up_stamp)])

        self.assertEqual([ev["time"] for ev in batch], [up_stamp])
        self.assertEqual(h.past_insertion_skips, [])
        marker = h.scraper._latest_trusted_event_time
        self.assertLessEqual(marker, now + timedelta(minutes=5))


class SecondaryIndexLifecycleTests(unittest.TestCase):
    def test_secondary_index_is_bounded_like_fingerprints(self):
        h = ReplayHarness()
        rows = [node_event(f"NODE-{i}", "11/10/2026 7:00 AM", "Up") for i in range(5)]

        with mock.patch.object(sw, "_MAX_SEEN_EVENT_TIMES", 3):
            h.poll(rows)                               # warm-up lập chỉ mục phụ

        self.assertLessEqual(len(h.scraper._event_time_order), 3)
        self.assertLessEqual(len(h.scraper._seen_event_times), 3)
        self.assertNotIn(
            SolarWindsScraper._event_time_key(rows[0]),
            h.scraper._seen_event_times,
        )
        self.assertIn(
            SolarWindsScraper._event_time_key(rows[-1]),
            h.scraper._seen_event_times,
        )

    def test_start_clears_secondary_index_like_fingerprints(self):
        scraper = SolarWindsScraper()
        key = SolarWindsScraper._event_time_key(node_event(THOILAI, "11/10/2026 7:00 AM"))
        scraper._seen_event_times[key] = deque([datetime(2026, 11, 10, 7, 0)])
        scraper._event_time_order.append((key, datetime(2026, 11, 10, 7, 0)))
        scraper._latest_event_time = datetime(2026, 11, 10, 7, 0)
        scraper._latest_trusted_event_time = datetime(2026, 11, 10, 7, 0)
        scraper._last_event_ids = {"11/10/2026 7:00 AM|NODE-1|Node NODE-1 is Up."}
        scraper._run_loop = lambda: None               # không mở phiên Playwright thật

        with mock.patch.object(sw, "_playwright_available", True):
            self.assertTrue(scraper.start())

        self.assertEqual(scraper._last_event_ids, set())
        self.assertEqual(scraper._seen_event_times, {})
        self.assertEqual(len(scraper._event_time_order), 0)
        self.assertIsNone(scraper._latest_event_time)
        self.assertIsNone(scraper._latest_trusted_event_time)


if __name__ == "__main__":
    unittest.main()
