"""Bộ lọc sự kiện: bỏ dòng Group, tách điểm đầu – điểm cuối của cổng.

Dữ liệu dùng NGUYÊN VĂN trang Events của SolarWinds thật (14/10/2026). Trên đó
trường `node` của event == cả câu `message`.
"""

import unittest

from filters.event_filter import (
    EventFilter,
    TYPE_INTERFACE,
    TYPE_INTERFACE_UP,
    TYPE_NODE,
    TYPE_UP,
    normalize_station_name,
)

# ── A–L: đúng các dòng trên trang Events của SolarWinds thật ─────────────────
A = "Node 110kV-DuLong-SW.spc-scada.com is Critical."
B = "Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak Up"
C = "110kV-DuLong-SW.spc-scada.com is responding again. Response time is 9 milliseconds."
D = "Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak Down"
E = "Node 110kV-DuLong-SW.spc-scada.com is Down."
F = ("Group Khanh Hoa is in a Warning state due to member status. "
     "2 members are Down, 11 members are in a Warning state.")
G = "110kV-DuLong-SW.spc-scada.com has stopped responding (Request Timed Out)"
H = ("Group Khanh Hoa is in a Critical state due to member status. "
     "1 member is Down, 11 members are in a Warning state, 1 member is in a Critical state.")
I = "BaTri-SW.spc-scada.com - GigabitEthernet1/0/5 · Camera Down"
J = ("Group MAPS-28bef470-e858-4a36-84d1-36c1c00b4265 is in a Warning state due to member status. "
     "1 member is Down, 10 members are in a Warning state, 1 member is in an Unreachable state.")
K = ("Group MAPS-d9ef4961-7c06-4153-bd0a-ad84d20e4415 is in a Critical state due to member status. "
     "9 members are in a Warning state, 1 member is in a Critical state, 1 member is in an Unreachable state.")
L = ("Group MAPS-fa12ef61-7c06-4153-bd0a-ad84d20e4415 is in a Warning state due to member status. "
     "1 member is Down, 10 members are in a Warning state.")

# Dòng 8, 10, 20 của trang Events thật 14/10/2026 (xem .delegate/task-18.md).
ROW8 = "Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak Down"
ROW10 = "ThotNot-SW.spc-scada.com - GigabitEthernet1/0/11 · ***Access port vlan 66*** Down"
ROW20 = "ThotNot-SW.spc-scada.com - GigabitEthernet1/0/11 · ***Access port vlan 66*** Up"

STATION_DULONG = "110kV-DuLong-SW.spc-scada.com"
STATION_BC = "Bc-SW1.spc-scada.com"
STATION_BATRI = "BaTri-SW.spc-scada.com"
STATION_THOTNOT = "ThotNot-SW.spc-scada.com"


def event_of(message: str, event_type=None) -> dict:
    """Event như `filter_events` trả về (SolarWinds thật: node == message)."""
    return {
        "time": "10/14/2026 5:50 AM",
        "node": message,
        "message": message,
        "event_type": event_type or EventFilter.classify(message),
    }


class EventFilterTests(unittest.TestCase):
    def test_node_down_with_name_is_node(self):
        self.assertEqual(EventFilter.classify("Node CORE-SW-01 is Down"), TYPE_NODE)
        self.assertEqual(EventFilter.classify("Node 172.31.1.5:8080 Down"), TYPE_NODE)

    def test_interface_down_stays_interface(self):
        self.assertEqual(EventFilter.classify("Interface Gi1/0/1 is Down"), TYPE_INTERFACE)
        self.assertEqual(
            EventFilter.classify("Interface GigabitEthernet0/1 on Node CORE-01 is Down"),
            TYPE_INTERFACE,
        )

    def test_unrelated_down_is_ignored(self):
        self.assertIsNone(EventFilter.classify("Service is Down"))

    def test_up_requires_explicit_recovery_phrase(self):
        self.assertIsNone(EventFilter.classify("Backup completed successfully"))
        self.assertIsNone(EventFilter.classify("Startup check completed"))
        self.assertEqual(EventFilter.classify("Node CORE-SW-01 is Up"), TYPE_UP)
        self.assertEqual(EventFilter.classify("Operational Status is Up"), TYPE_UP)


class SolarWindsRealDataTests(unittest.TestCase):
    """A–L: phân loại, câu đọc và mục tiêu (điểm đầu – điểm cuối)."""

    # ── 1. Dòng không phải sự cố ────────────────────────────────────────────
    def test_group_member_status_lines_are_not_incidents(self):
        for message in (F, H, J, K, L):
            self.assertIsNone(EventFilter.classify(message), message)
            self.assertEqual(
                EventFilter.filter_events([{"time": "x", "node": message, "message": message}]),
                [], message,
            )

    def test_group_variants_without_member_word_are_still_ignored(self):
        for message in (
            "Group Khanh Hoa is in a Down state due to member status.",
            "Group CORE-GRP is in an Unreachable state due to member status.",
            "Group MAPS-1 is in a Warning state.",
        ):
            self.assertIsNone(EventFilter.classify(message), message)

    def test_node_critical_line_is_not_an_incident(self):
        self.assertIsNone(EventFilter.classify(A))

    # ── 2. Các dòng còn lại giữ nguyên kết quả phân loại ────────────────────
    def test_classification_of_the_remaining_lines(self):
        cases = (
            (B, TYPE_UP), (C, TYPE_UP), (D, TYPE_INTERFACE),
            (E, TYPE_NODE), (G, TYPE_NODE), (I, TYPE_INTERFACE),
        )
        for message, expected in cases:
            self.assertEqual(EventFilter.classify(message), expected, message)

    def test_voice_kinds(self):
        cases = (
            (B, TYPE_INTERFACE_UP), (D, TYPE_INTERFACE), (I, TYPE_INTERFACE),
            (C, TYPE_UP), (E, TYPE_NODE), (G, TYPE_NODE),
        )
        for message, expected in cases:
            self.assertEqual(EventFilter.voice_kind(event_of(message)), expected, message)

    # ── 3. describe_target: đủ khoá mới ────────────────────────────────────
    def test_port_line_splits_station_and_endpoint(self):
        target = EventFilter.describe_target(event_of(D))
        self.assertEqual(target["target_type"], "interface")
        self.assertEqual(target["node"], STATION_BC)
        self.assertEqual(target["interface"], "GigabitEthernet1/0/21")
        self.assertEqual(target["endpoint_a"], STATION_BC)
        self.assertEqual(target["endpoint_b"], "BC-SW-bak")
        self.assertEqual(target["display_target"], f"{STATION_BC} [GigabitEthernet1/0/21] → BC-SW-bak")
        self.assertEqual(target["raw_line"], D)
        self.assertFalse(target["is_neighbor"])

    def test_port_line_of_a_camera_endpoint(self):
        target = EventFilter.describe_target(event_of(I))
        self.assertEqual(target["endpoint_a"], STATION_BATRI)
        self.assertEqual(target["endpoint_b"], "Camera")
        self.assertEqual(target["display_target"], f"{STATION_BATRI} [GigabitEthernet1/0/5] → Camera")
        self.assertEqual(target["interface"], "GigabitEthernet1/0/5")

    def test_up_and_down_of_the_same_port_give_the_same_display_target(self):
        self.assertEqual(
            EventFilter.describe_target(event_of(B))["display_target"],
            EventFilter.describe_target(event_of(D))["display_target"],
        )

    def test_node_lines_keep_the_plain_station_name(self):
        for message in (C, E, G):
            target = EventFilter.describe_target(event_of(message))
            self.assertEqual(target["target_type"], "node", message)
            self.assertEqual(target["display_target"], STATION_DULONG, message)
            self.assertEqual(target["endpoint_a"], STATION_DULONG, message)
            self.assertEqual(target["endpoint_b"], "", message)
            self.assertEqual(target["raw_line"], message, message)

    def test_port_line_without_description_shows_the_whole_line(self):
        for message in (
            "Interface Gi0/1 on Node CORE-01 is Down",
            "Interface GigabitEthernet0/1 on Node CORE-01 is Down",
            "The neighbor 10.10.10.2 on Node EVN-HCM-CORE-01 changed state to Down",
        ):
            target = EventFilter.describe_target(event_of(message))
            self.assertEqual(target["endpoint_b"], "", message)
            self.assertEqual(target["display_target"], message, message)

    def test_reloaded_incident_from_log_only_has_node(self):
        """Dòng CSV cũ chỉ còn `node` (chính là cả câu) vẫn theo đúng quy tắc."""
        arrow = EventFilter.describe_target({"node": D, "event_type": TYPE_INTERFACE})
        self.assertEqual(arrow["endpoint_a"], STATION_BC)
        self.assertEqual(arrow["endpoint_b"], "BC-SW-bak")
        self.assertEqual(arrow["display_target"], f"{STATION_BC} [GigabitEthernet1/0/21] → BC-SW-bak")

        plain = EventFilter.describe_target(
            {"node": "Interface Gi0/1 on Node CORE-01 is Down", "event_type": TYPE_INTERFACE}
        )
        self.assertEqual(plain["display_target"], "Interface Gi0/1 on Node CORE-01 is Down")

    def test_description_keeps_stars_and_punctuation_off(self):
        target = EventFilter.describe_target(
            event_of("TC1-DTP-SW1.spc-scada.com - GigabitEthernet1/0/17 · *TC1-DTP-SW2* Down")
        )
        self.assertEqual(target["endpoint_b"], "TC1-DTP-SW2")
        self.assertEqual(
            target["display_target"],
            "TC1-DTP-SW1.spc-scada.com [GigabitEthernet1/0/17] → TC1-DTP-SW2",
        )

    def test_raw_line_collapses_whitespace(self):
        target = EventFilter.describe_target({"node": "Node   CORE-01   is Down.  "})
        self.assertEqual(target["raw_line"], "Node CORE-01 is Down.")

    # ── 3b. Điểm cuối CHỈ khi mô tả là MỘT TÊN THIẾT BỊ ─────────────────────
    def test_port_line_8_keeps_the_arrow_to_the_device_name(self):
        target = EventFilter.describe_target(event_of(ROW8))
        self.assertEqual(target["display_target"], f"{STATION_BC} [GigabitEthernet1/0/21] → BC-SW-bak")
        self.assertEqual(target["endpoint_b"], "BC-SW-bak")

    def test_note_description_is_not_an_endpoint(self):
        """Ghi chú "***Access port vlan 66***" không phải tên thiết bị ⇒ không có điểm cuối."""
        target = EventFilter.describe_target(event_of(ROW10))
        self.assertEqual(target["node"], STATION_THOTNOT)
        self.assertEqual(target["interface"], "GigabitEthernet1/0/11")
        self.assertEqual(target["target_type"], "interface")
        self.assertEqual(target["endpoint_b"], "")
        self.assertEqual(target["display_target"], ROW10)      # nguyên dòng gốc, còn dấu `*`

    def test_note_description_up_and_down_share_a_target_key(self):
        self.assertEqual(
            EventFilter.target_key(event_of(ROW10)),
            EventFilter.target_key(event_of(ROW20)),
        )
        self.assertEqual(
            EventFilter.target_key(event_of(ROW10)),
            f"{STATION_THOTNOT.casefold()}|interface|gigabitethernet1/0/11",
        )

    def test_multi_word_description_is_not_an_endpoint(self):
        for message in (
            f"{STATION_BC} - GigabitEthernet1/0/21 · to node B Down",
            f"{STATION_BC} - GigabitEthernet1/0/21 · Node Down link Up",
        ):
            target = EventFilter.describe_target(event_of(message))
            self.assertEqual(target["endpoint_b"], "", message)
            self.assertEqual(target["display_target"], message, message)
            self.assertEqual(target["target_type"], "interface", message)

    def test_single_word_device_names_are_endpoints(self):
        for description in ("BC-SW-bak", "TC1-DTP-SW2", "Camera", "NODE-B", "uplink"):
            message = f"{STATION_BC} - GigabitEthernet1/0/21 · {description} Down"
            target = EventFilter.describe_target(event_of(message))
            self.assertEqual(target["endpoint_b"], description, message)
            self.assertEqual(
                target["display_target"],
                f"{STATION_BC} [GigabitEthernet1/0/21] → {description}",
                message,
            )

    # ── 4. Khoá mục tiêu dùng chung ─────────────────────────────────────────
    def test_down_and_up_of_the_same_port_share_a_target_key(self):
        self.assertEqual(EventFilter.target_key(event_of(D)), EventFilter.target_key(event_of(B)))
        self.assertEqual(
            EventFilter.target_key(event_of(D)),
            f"{STATION_BC.casefold()}|interface|gigabitethernet1/0/21",
        )

    def test_timeout_node_down_and_recovery_share_a_target_key(self):
        keys = {EventFilter.target_key(event_of(message)) for message in (G, E, E, C)}
        self.assertEqual(keys, {STATION_DULONG.casefold()})

    def test_target_key_accepts_event_or_meta(self):
        meta = EventFilter.describe_target(event_of(D))
        self.assertEqual(EventFilter.target_key(meta), EventFilter.target_key(event_of(D)))
        self.assertEqual(EventFilter.target_key({"node": D}), EventFilter.target_key(meta))

    def test_raw_port_event_with_a_display_target_still_has_the_interface_part(self):
        """Giao diện gắn `display_target` vào chính EVENT; khoá vẫn phải có `|interface|`."""
        event = event_of(D)
        event["display_target"] = D
        self.assertEqual(
            EventFilter.target_key(event),
            f"{STATION_BC.casefold()}|interface|gigabitethernet1/0/21",
        )
        # Event CÓ ĐỦ `interface` + `target_type` vẫn được coi là meta của describe_target.
        self.assertEqual(EventFilter.target_key(EventFilter.describe_target(event_of(D))),
                         EventFilter.target_key(event))

    def test_different_ports_of_one_station_have_different_keys(self):
        first = EventFilter.target_key(
            event_of("TC1-DTP-SW1.spc-scada.com - GigabitEthernet1/0/17 · uplink Down")
        )
        second = EventFilter.target_key(
            event_of("TC1-DTP-SW1.spc-scada.com - GigabitEthernet1/0/18 · uplink Down")
        )
        self.assertNotEqual(first, second)


class EndpointDirectionTests(unittest.TestCase):
    """Câu cổng thật của log máy trực: điểm cuối "to <tên>" và tên cổng viết tắt."""

    THAPCHAM = "ThapCham-SW2.spc-scada.com - GigabitEthernet1/0/19 · to ThapChamSW1 Down"
    SUOIVANG = "SuoiVang-SW - TenGigabitEthernet2/0/1 · Connect to Down"
    THOILAI_DOWN = "ThoiLai-SW.spc-scada.com - GigabitEthernet1/0/11 - Gi1/0/11 Down"
    THOILAI_UP = "ThoiLai-SW.spc-scada.com - GigabitEthernet1/0/11 - Gi1/0/11 Up"
    DULONG_MCC = "110kV-DuLong-SW.spc-scada.com - GigabitEthernet2/0/1 · MCC Down"
    TC1_STAR = "TC1-DTP-SW1.spc-scada.com - GigabitEthernet1/0/17 · *TC1-DTP-SW2* Down"

    def test_port_lines_stay_interface_incidents(self):
        cases = (
            (self.THAPCHAM, TYPE_INTERFACE), (self.SUOIVANG, TYPE_INTERFACE),
            (self.THOILAI_DOWN, TYPE_INTERFACE), (self.THOILAI_UP, TYPE_UP),
            (self.DULONG_MCC, TYPE_INTERFACE), (self.TC1_STAR, TYPE_INTERFACE),
        )
        for message, expected in cases:
            self.assertEqual(EventFilter.classify(message), expected, message)

    def test_direction_word_to_is_stripped_from_the_endpoint(self):
        target = EventFilter.describe_target(event_of(self.THAPCHAM))
        self.assertEqual(target["target_type"], "interface")
        self.assertEqual(target["node"], "ThapCham-SW2.spc-scada.com")
        self.assertEqual(target["interface"], "GigabitEthernet1/0/19")
        self.assertEqual(target["endpoint_b"], "ThapChamSW1")
        self.assertEqual(
            target["display_target"],
            "ThapCham-SW2.spc-scada.com [GigabitEthernet1/0/19] → ThapChamSW1",
        )

    def test_direction_word_without_a_name_is_not_an_endpoint(self):
        """'Connect to' chỉ là từ chỉ hướng, không có tên thiết bị ⇒ hiện nguyên dòng."""
        target = EventFilter.describe_target(event_of(self.SUOIVANG))
        self.assertEqual(target["target_type"], "interface")
        self.assertEqual(target["node"], "SuoiVang-SW")
        self.assertEqual(target["interface"], "TenGigabitEthernet2/0/1")
        self.assertEqual(target["endpoint_b"], "")
        self.assertEqual(target["display_target"], self.SUOIVANG)

    def test_abbreviated_port_name_is_not_an_endpoint(self):
        target = EventFilter.describe_target(event_of(self.THOILAI_DOWN))
        self.assertEqual(target["endpoint_b"], "")
        self.assertEqual(target["display_target"], self.THOILAI_DOWN)

        # Cùng quy tắc khi tên cổng viết tắt đứng sau dấu " · ".
        message = "ThoiLai-SW.spc-scada.com - GigabitEthernet1/0/11 · Gi1/0/11 Down"
        self.assertEqual(EventFilter.describe_target(event_of(message))["endpoint_b"], "")
        self.assertEqual(EventFilter.describe_target(event_of(message))["display_target"], message)

    def test_thoilai_down_and_up_share_the_target_key(self):
        self.assertEqual(
            EventFilter.target_key(event_of(self.THOILAI_DOWN)),
            EventFilter.target_key(event_of(self.THOILAI_UP)),
        )
        self.assertEqual(
            EventFilter.describe_target(event_of(self.THOILAI_UP))["display_target"],
            self.THOILAI_UP,
        )

    def test_mcc_is_the_endpoint_of_the_dulong_port(self):
        target = EventFilter.describe_target(event_of(self.DULONG_MCC))
        self.assertEqual(target["node"], STATION_DULONG)
        self.assertEqual(target["interface"], "GigabitEthernet2/0/1")
        self.assertEqual(target["endpoint_b"], "MCC")
        self.assertEqual(
            target["display_target"],
            f"{STATION_DULONG} [GigabitEthernet2/0/1] → MCC",
        )

    def test_star_wrapped_endpoint_stays_intact(self):
        target = EventFilter.describe_target(event_of(self.TC1_STAR))
        self.assertEqual(target["endpoint_b"], "TC1-DTP-SW2")
        self.assertEqual(target["interface"], "GigabitEthernet1/0/17")


class ThreePartPortSentenceTests(unittest.TestCase):
    """Câu cổng BA PHẦN thật: '<trạm> - <cổng> - <kết nối tới> Down|Up'.

    Phần thứ ba là trường "kết nối tới trạm / dịch vụ khác" của SolarWinds — CÙNG
    vai trò với phần mô tả sau " · ", nên " - " đứng SAU tên cổng cũng là dấu ngăn
    giữa tên cổng và phần "kết nối tới". Tên cổng chỉ là phần thứ hai.
    """

    THOILAI_DOWN = "ThoiLai-SW.spc-scada.com - GigabitEthernet1/0/11 - Gi1/0/11 Down"
    THOILAI_UP = "ThoiLai-SW.spc-scada.com - GigabitEthernet1/0/11 - Gi1/0/11 Up"
    DALAT_DOWN = "DaLat1-SW - GigabitEthernet1/1/3 - Gi1/1/3 Down"
    TC1_PO_DOWN = "TC1-VTU-SW.spc-scada.com - Port-channel3 - Po3 Down"
    TARGET_DOWN = "A-SW.spc-scada.com - GigabitEthernet1/0/2 - B-SW Down"
    TARGET_UP = "A-SW.spc-scada.com - GigabitEthernet1/0/2 - B-SW Up"

    def test_three_part_lines_are_port_events(self):
        for message, expected in (
            (self.THOILAI_DOWN, TYPE_INTERFACE), (self.THOILAI_UP, TYPE_UP),
            (self.DALAT_DOWN, TYPE_INTERFACE), (self.TC1_PO_DOWN, TYPE_INTERFACE),
            (self.TARGET_DOWN, TYPE_INTERFACE), (self.TARGET_UP, TYPE_UP),
        ):
            self.assertEqual(EventFilter.classify(message), expected, message)
            self.assertEqual(EventFilter.voice_kind(event_of(message)),
                             TYPE_INTERFACE_UP if expected == TYPE_UP else TYPE_INTERFACE, message)

    def test_interface_is_only_the_port_name(self):
        for message, station, port in (
            (self.THOILAI_DOWN, "ThoiLai-SW.spc-scada.com", "GigabitEthernet1/0/11"),
            (self.THOILAI_UP, "ThoiLai-SW.spc-scada.com", "GigabitEthernet1/0/11"),
            (self.DALAT_DOWN, "DaLat1-SW", "GigabitEthernet1/1/3"),
            (self.TC1_PO_DOWN, "TC1-VTU-SW.spc-scada.com", "Port-channel3"),
        ):
            target = EventFilter.describe_target(event_of(message))
            self.assertEqual(target["target_type"], "interface", message)
            self.assertEqual(target["interface"], port, message)
            self.assertEqual(EventFilter.extract_interface_name(message), port, message)
            self.assertEqual(target["node"], station, message)
            self.assertEqual(target["endpoint_a"], station, message)
            self.assertEqual(normalize_station_name(message), station, message)

    def test_a_port_name_as_the_third_part_is_not_an_endpoint(self):
        """Gi1/0/11, Gi1/1/3, Po3 chỉ là tên cổng viết tắt ⇒ không có điểm cuối."""
        for message in (self.THOILAI_DOWN, self.DALAT_DOWN, self.TC1_PO_DOWN):
            target = EventFilter.describe_target(event_of(message))
            self.assertEqual(target["endpoint_b"], "", message)
            self.assertEqual(target["display_target"], message, message)   # NGUYÊN DÒNG

    def test_a_station_name_as_the_third_part_becomes_the_endpoint(self):
        target = EventFilter.describe_target(event_of(self.TARGET_DOWN))
        self.assertEqual(target["interface"], "GigabitEthernet1/0/2")
        self.assertEqual(target["node"], "A-SW.spc-scada.com")
        self.assertEqual(target["endpoint_b"], "B-SW")
        self.assertEqual(
            target["display_target"],
            "A-SW.spc-scada.com [GigabitEthernet1/0/2] → B-SW",
        )

    def test_direction_word_in_the_third_part_is_stripped(self):
        message = "A-SW.spc-scada.com - GigabitEthernet1/0/2 - to B-SW Down"
        target = EventFilter.describe_target(event_of(message))
        self.assertEqual(target["interface"], "GigabitEthernet1/0/2")
        self.assertEqual(target["endpoint_b"], "B-SW")

    def test_en_dash_and_em_dash_also_separate_the_third_part(self):
        for separator in (" – ", " — "):
            message = f"A-SW.spc-scada.com - GigabitEthernet1/0/2{separator}B-SW Down"
            target = EventFilter.describe_target(event_of(message))
            self.assertEqual(target["interface"], "GigabitEthernet1/0/2", message)
            self.assertEqual(target["endpoint_b"], "B-SW", message)

    def test_down_and_up_of_the_same_port_share_the_target_key(self):
        for down, up in ((self.THOILAI_DOWN, self.THOILAI_UP), (self.TARGET_DOWN, self.TARGET_UP)):
            self.assertEqual(
                EventFilter.target_key(event_of(down)),
                EventFilter.target_key(event_of(up)),
                down,
            )
        self.assertEqual(
            EventFilter.target_key(event_of(self.THOILAI_DOWN)),
            "thoilai-sw.spc-scada.com|interface|gigabitethernet1/0/11",
        )

    def test_a_dash_inside_a_station_name_is_not_cut(self):
        for name in ("TC1-VTU-SW.spc-scada.com", "110kV-DuLong-SW.spc-scada.com"):
            message = f"{name} - GigabitEthernet1/0/4 - Gi1/0/4 Down"
            target = EventFilter.describe_target(event_of(message))
            self.assertEqual(target["node"], name, message)
            self.assertEqual(target["interface"], "GigabitEthernet1/0/4", message)
            self.assertEqual(target["endpoint_b"], "", message)


class UserFilterKeepsRecoveryTests(unittest.TestCase):
    """Bộ lọc của người vận hành không được NUỐT câu phục hồi."""

    def setUp(self):
        self._saved = (
            EventFilter.node_blacklist, EventFilter.node_whitelist,
            EventFilter.keyword_blacklist,
        )

    def tearDown(self):
        (EventFilter.node_blacklist, EventFilter.node_whitelist,
         EventFilter.keyword_blacklist) = self._saved

    @staticmethod
    def _raw(*messages):
        return [
            {"time": f"10/14/2026 6:0{index} AM", "node": message, "message": message}
            for index, message in enumerate(messages)
        ]

    def test_whitelist_keeps_the_recovery_of_a_blocked_station(self):
        EventFilter.node_whitelist = {"Node"}
        kept = EventFilter.filter_events(self._raw(E, C, D))

        self.assertEqual([ev["message"] for ev in kept], [E, C])
        self.assertFalse(kept[0].get("filtered_out"))
        self.assertEqual(kept[0]["event_type"], TYPE_NODE)
        self.assertTrue(kept[1]["filtered_out"])
        self.assertEqual(kept[1]["event_type"], TYPE_UP)

    def test_keyword_blacklist_keeps_the_recovery_of_a_blocked_port(self):
        EventFilter.keyword_blacklist = {"BC-SW-bak"}
        kept = EventFilter.filter_events(self._raw(D, B))

        self.assertEqual([ev["message"] for ev in kept], [B])
        self.assertTrue(kept[0]["filtered_out"])
        self.assertEqual(kept[0]["event_type"], TYPE_UP)

    def test_station_blacklist_keeps_the_recovery(self):
        EventFilter.node_blacklist = {"Other"}
        kept = EventFilter.filter_events(self._raw(
            "Other-SW.spc-scada.com is responding again. Response time is 4 milliseconds.",
            "Other-SW.spc-scada.com has stopped responding (Request Timed Out)",
        ))

        self.assertEqual(len(kept), 1)
        self.assertTrue(kept[0]["filtered_out"])
        self.assertEqual(kept[0]["event_type"], TYPE_UP)

    def test_filtered_out_incident_lines_are_still_dropped(self):
        EventFilter.keyword_blacklist = {"Down"}
        self.assertEqual(EventFilter.filter_events(self._raw(E, D)), [])

    def test_event_with_a_type_goes_through_untouched(self):
        event = event_of(C)
        kept = EventFilter.filter_events([event])
        self.assertEqual(kept, [event])
        self.assertNotIn("filtered_out", kept[0])


class VoiceKindTests(unittest.TestCase):
    def kind(self, event_type, node, message):
        return EventFilter.voice_kind({"event_type": event_type, "node": node, "message": message})

    def test_down_events_keep_their_type(self):
        self.assertEqual(self.kind(TYPE_NODE, "CORE-01", "Node CORE-01 is Down"), TYPE_NODE)
        self.assertEqual(self.kind("SDH_DOWN", "Tuyến Truyền Dẫn (SDH)", "[Vision] Phát hiện 1 tuyến đứt"), "SDH_DOWN")

    def test_recovery_says_what_recovered(self):
        self.assertEqual(self.kind(TYPE_UP, "CORE-01", "Node CORE-01 is Up"), "NODE_UP")
        self.assertEqual(
            self.kind(TYPE_UP, "CORE-01", "Interface GigabitEthernet0/1 on Node CORE-01 is Up"), "INTERFACE_UP")
        self.assertEqual(self.kind(TYPE_UP, "SW-9", "ge-1/1/1.0 on Node SW-9 is Up"), "INTERFACE_UP")
        self.assertEqual(
            self.kind(TYPE_UP, "Tuyến Truyền Dẫn (SDH)", "[Vision] Tuyến SDH đã trở lại bình thường"), "SDH_UP")
        self.assertEqual(
            self.kind(TYPE_UP, "Phần mềm SDH / ROI Vision", "[Vision] ROI đã thay đổi trở lại"), "SDH_SCREEN_UP")


class NodeStatusUpSentenceTests(unittest.TestCase):
    """"Node <tên> is Up." là câu ĐỔI TRẠNG THÁI, không phải câu phục hồi mất kết nối."""

    def test_change_of_state_sentences(self):
        self.assertTrue(EventFilter.is_node_status_up_sentence("Node ThotNot-SW.spc-scada.com is Up."))
        self.assertTrue(EventFilter.is_node_status_up_sentence("Node CORE-SW-01 is Up"))

    def test_responding_again_is_the_real_node_up(self):
        self.assertFalse(EventFilter.is_node_status_up_sentence(C))
        self.assertFalse(EventFilter.is_node_status_up_sentence(f"Node {STATION_DULONG} is responding again."))

    def test_other_lines_are_not_node_up_sentences(self):
        for message in (E, ROW8, ROW20, A, "", "Node CORE-SW-01 is Down."):
            self.assertFalse(EventFilter.is_node_status_up_sentence(message), message)


# ── 13 câu CỔNG thật (không kèm ngày giờ nào) ────────────────────────────────
# (phần câu KHÔNG có từ trạng thái, dòng hiển thị mong đợi; None = NGUYÊN DÒNG)
PORT_SENTENCES = (
    ("Bc-SW1.spc-scada.com - GigabitEthernet1/0/21 · BC-SW-bak",
     "Bc-SW1.spc-scada.com [GigabitEthernet1/0/21] → BC-SW-bak"),
    ("TTDKX_TNH-SW.spc-scada.com - GigabitEthernet1/0/13 · RC_HVGB_TNH",
     "TTDKX_TNH-SW.spc-scada.com [GigabitEthernet1/0/13] → RC_HVGB_TNH"),
    ("TTDKX_TNH-SW.spc-scada.com - GigabitEthernet1/0/14 · RC_HVGB_TNH",
     "TTDKX_TNH-SW.spc-scada.com [GigabitEthernet1/0/14] → RC_HVGB_TNH"),
    ("LongDat-SW.spc-scada.com - GigabitEthernet1/0/1 · ***Access port vlan 216***", None),
    ("AnPhu-SW.spc-scada.com - GigabitEthernet1/0/28 · TinhBien_SW",
     "AnPhu-SW.spc-scada.com [GigabitEthernet1/0/28] → TinhBien_SW"),
    ("Triton_SW.spc-scada.com - GigabitEthernet1/0/27 · ***Connect to ***", None),
    ("DaiNgai-SW.spc-scada.com - GigabitEthernet1/0/3 · RTU-BCC",
     "DaiNgai-SW.spc-scada.com [GigabitEthernet1/0/3] → RTU-BCC"),
    ("DaiNgai-SW.spc-scada.com - GigabitEthernet1/0/23 · RTU-A2",
     "DaiNgai-SW.spc-scada.com [GigabitEthernet1/0/23] → RTU-A2"),
    ("CuLaoDung-SW.spc-scada.com - GigabitEthernet1/0/25 · DaiNgai-SW",
     "CuLaoDung-SW.spc-scada.com [GigabitEthernet1/0/25] → DaiNgai-SW"),
    ("TC2-STG-SW1.spc-scada.com - GigabitEthernet1/0/26 · To DaiNgai-SW",
     "TC2-STG-SW1.spc-scada.com [GigabitEthernet1/0/26] → DaiNgai-SW"),
    ("DMT_ThuanMinh2-SW.spc-scada.com - GigabitEthernet0/1 · ***RTU_MCC***",
     "DMT_ThuanMinh2-SW.spc-scada.com [GigabitEthernet0/1] → RTU_MCC"),
    ("BinhDai-SW.spc-scada.com - GigabitEthernet1/0/7 · *Camera*",
     "BinhDai-SW.spc-scada.com [GigabitEthernet1/0/7] → Camera"),
    ("AnChau-SW.spc-scada.com - GigabitEthernet1/0/5 · A2",
     "AnChau-SW.spc-scada.com [GigabitEthernet1/0/5] → A2"),
)


class PortSentenceTests(unittest.TestCase):
    """13 câu cổng THẬT: đều là INTERFACE_DOWN, câu "… Up" cùng khoá, đúng dòng hiển thị."""

    def test_every_sentence_is_an_interface_down(self):
        for sentence, _expected in PORT_SENTENCES:
            self.assertEqual(EventFilter.classify(f"{sentence} Down"), TYPE_INTERFACE, sentence)

    def test_the_matching_up_sentence_shares_the_target_key(self):
        for sentence, _expected in PORT_SENTENCES:
            down = event_of(f"{sentence} Down", TYPE_INTERFACE)
            up = event_of(f"{sentence} Up", TYPE_UP)
            self.assertEqual(EventFilter.classify(f"{sentence} Up"), TYPE_UP, sentence)
            self.assertEqual(EventFilter.target_key(down), EventFilter.target_key(up), sentence)

    def test_display_target_of_every_sentence(self):
        for sentence, expected in PORT_SENTENCES:
            line = f"{sentence} Down"
            self.assertEqual(
                EventFilter.describe_target(event_of(line, TYPE_INTERFACE))["display_target"],
                expected if expected is not None else line,
                sentence,
            )


class UnreachableIsNodeDownTests(unittest.TestCase):
    """Quyết định của người vận hành (14/10/2026): câu Unreachable của trạm là NODE DOWN."""

    def test_node_unreachable_sentence_is_node_down(self):
        from filters.event_filter import EventFilter, TYPE_NODE
        message = "Node X-SW.spc-scada.com is Unreachable."
        self.assertEqual(EventFilter.classify(message), TYPE_NODE)
        target = EventFilter.describe_target({"node": message, "message": message, "event_type": TYPE_NODE})
        self.assertEqual((target["target_type"], target["display_target"]), ("node", "X-SW.spc-scada.com"))

    def test_group_line_mentioning_unreachable_is_still_ignored(self):
        from filters.event_filter import EventFilter
        message = ("Group MAPS-28bef470-e858-4a36-84d1-36c1c00b4265 is in a Critical state due to member status. "
                   "1 member is Down, 9 members are in a Warning state, 1 member is in a Unreachable state.")
        self.assertIsNone(EventFilter.classify(message))


if __name__ == "__main__":
    unittest.main()
