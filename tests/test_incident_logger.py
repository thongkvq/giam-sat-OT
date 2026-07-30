import tempfile
import unittest
from pathlib import Path

from storage.incident_logger import IncidentLogger


class IncidentLoggerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        csv_path = Path(self.temp_dir.name) / "logs" / "incidents.csv"
        self.logger = IncidentLogger(str(csv_path))

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_recovery_is_auto_acknowledged(self):
        self.logger.log_incident(
            {"time": "30/07/2026 10:00:00", "node": "CORE-01", "event_type": "NODE_UP"}
        )
        row = self.logger.read_incidents()[-1]
        self.assertEqual(row["acknowledged"], "Yes")
        self.assertEqual(row["ack_by"], "System/Recovery")

    def test_ack_all_updates_events_outside_ui_memory(self):
        for index in range(3):
            self.logger.log_incident(
                {
                    "time": f"30/07/2026 10:00:0{index}",
                    "node": f"CORE-{index}",
                    "event_type": "NODE_DOWN",
                }
            )
        self.assertEqual(self.logger.acknowledge_all_incidents(), 3)
        self.assertTrue(all(row["acknowledged"] == "Yes" for row in self.logger.read_incidents()))


if __name__ == "__main__":
    unittest.main()

