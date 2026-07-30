import unittest
from unittest.mock import patch

from scraper.vision_monitor import TYPE_UP, VisionMonitor


class VisionRecoveryTests(unittest.TestCase):
    def test_sdh_clear_emits_recovery(self):
        emitted = []
        monitor = VisionMonitor(on_sdh_event=emitted.extend)
        monitor._is_currently_down = True

        monitor._process_detection([])
        monitor._process_detection([])
        monitor._process_detection([])

        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]["event_type"], TYPE_UP)

    def test_disabling_stuck_detection_resolves_stuck_alarm(self):
        emitted = []
        monitor = VisionMonitor(on_sdh_event=emitted.extend)
        monitor._is_stuck = True

        monitor.set_freeze_detection_enabled(False)

        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]["event_type"], TYPE_UP)

    def test_cluster_recovery_clears_only_missing_cluster(self):
        emitted = []
        monitor = VisionMonitor(on_sdh_event=emitted.extend, cluster_cooldown_seconds=180)

        with patch("scraper.vision_monitor.time.time", return_value=1000.0):
            monitor._process_detection([(100, 100), (300, 300)])
        self.assertEqual(set(monitor._cluster_cooldowns.keys()), {(100, 100), (300, 300)})

        with patch("scraper.vision_monitor.time.time", return_value=1005.0):
            monitor._process_detection([(305, 305)])

        self.assertNotIn((100, 100), monitor._cluster_cooldowns)
        self.assertIn((305, 305), monitor._cluster_cooldowns)

    def test_cluster_stays_suppressed_while_cooldown_active(self):
        emitted = []
        monitor = VisionMonitor(on_sdh_event=emitted.extend, cluster_cooldown_seconds=180)

        with patch("scraper.vision_monitor.time.time", return_value=1000.0):
            monitor._process_detection([(120, 120)])
        first_event_count = len(emitted)

        with patch("scraper.vision_monitor.time.time", return_value=1010.0):
            monitor._process_detection([(125, 125)])

        self.assertEqual(len(emitted), first_event_count)
        self.assertIn((125, 125), monitor._cluster_cooldowns)


if __name__ == "__main__":
    unittest.main()

