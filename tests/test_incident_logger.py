import csv
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from storage.incident_logger import IncidentLogger, _parse_timestamp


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

    # ─── Việc 1: rotate_logs không được xoá dòng không parse được ────────────

    def test_new_logger_keeps_all_today_rows_and_unparseable_row(self):
        now = datetime.now()
        stamps = [
            now.strftime("%d/%m/%Y %H:%M:%S"),
            now.strftime("%d/%m/%Y %H:%M"),
            now.strftime("%d/%m/%Y %I:%M") + " SA",
            f"{now.month}/{now.day}/{now.year} {now.strftime('%I:%M')} AM",
            "khong-ro",
        ]
        for index, stamp in enumerate(stamps):
            self.assertTrue(
                self.logger.log_incident(
                    {"time": stamp, "node": f"CORE-{index}", "event_type": "NODE_DOWN"}
                )
            )

        reopened = IncidentLogger(self.logger.csv_path)
        rows = reopened.read_incidents(limit=1000)
        self.assertEqual(len(rows), len(stamps))
        self.assertEqual([r["timestamp"] for r in rows], stamps)

    def test_rotate_logs_removes_only_old_rows(self):
        old = (datetime.now() - timedelta(days=61)).strftime("%d/%m/%Y %H:%M")
        self.logger.log_incident(
            {"time": old, "node": "CORE-OLD", "event_type": "NODE_DOWN"}
        )
        self.logger.log_incident(
            {"time": "khong-ro", "node": "CORE-BAD", "event_type": "NODE_DOWN"}
        )

        self.logger.rotate_logs(days=60)

        remaining = self.logger.read_incidents(limit=1000)
        self.assertEqual([r["node"] for r in remaining], ["CORE-BAD"])

    # ─── Việc 3: không mất dòng khi ACK chạy song song với ghi ───────────────

    def test_concurrent_ack_all_does_not_lose_rows(self):
        stop = threading.Event()
        errors = []

        def ack_loop():
            try:
                while not stop.is_set():
                    self.logger.acknowledge_all_incidents()
            except Exception as exc:  # pragma: no cover - chỉ để báo lỗi luồng
                errors.append(exc)

        worker = threading.Thread(target=ack_loop, daemon=True)
        worker.start()
        try:
            for index in range(300):
                self.assertTrue(
                    self.logger.log_incident(
                        {
                            "time": f"30/07/2026 10:{index % 60:02d}:{index % 60:02d}",
                            "node": f"CORE-{index}",
                            "event_type": "NODE_DOWN",
                        }
                    )
                )
        finally:
            stop.set()
            worker.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertFalse(worker.is_alive())
        with open(self.logger.csv_path, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 300)

    # ─── Việc 2: "hôm nay" không được nhầm ngày/tháng ────────────────────────

    def test_today_stats_does_not_confuse_month_and_day(self):
        self.logger.log_incident(
            {"time": "11/10/2026 08:00:00", "node": "CORE-01", "event_type": "NODE_DOWN"}
        )

        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 10, 12, 0, 0, tzinfo=tz)

        with patch("storage.incident_logger.datetime", FixedDatetime):
            self.assertEqual(self.logger.get_stats_today()["total"], 0)
            self.assertTrue(self.logger.reset_today_stats())

        remaining = self.logger.read_incidents(limit=1000)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["timestamp"], "11/10/2026 08:00:00")

    # ─── Việc 1: _parse_timestamp ────────────────────────────────────────────

    def test_parse_timestamp_handles_vietnamese_meridiem_and_empty(self):
        self.assertEqual(_parse_timestamp("30/07/2026 3:05 CH"), datetime(2026, 7, 30, 15, 5))
        self.assertEqual(_parse_timestamp("30/07/2026 10:05 SA"), datetime(2026, 7, 30, 10, 5))
        self.assertIsNone(_parse_timestamp(""))


if __name__ == "__main__":
    unittest.main()
