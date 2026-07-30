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


if __name__ == "__main__":
    unittest.main()

