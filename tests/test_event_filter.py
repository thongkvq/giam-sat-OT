import unittest

from filters.event_filter import EventFilter, TYPE_INTERFACE, TYPE_NODE, TYPE_UP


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


if __name__ == "__main__":
    unittest.main()
