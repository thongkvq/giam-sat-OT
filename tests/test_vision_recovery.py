import unittest
from unittest.mock import patch

from scraper import vision_monitor as vm
from scraper.vision_monitor import TYPE_SDH_STUCK, TYPE_UP, VisionMonitor

try:
    import cv2
    import numpy as np
    _HAVE_CV2 = True
except ImportError:      # pragma: no cover - máy không có thư viện
    _HAVE_CV2 = False

# Một tuyến trong chế độ OpenCV: (cx, cy, x1, y1, x2, y2)
LINE_A = (300, 200, 100, 100, 500, 300)
LINE_B = (400, 250, 100, 400, 700, 100)      # cắt chéo qua LINE_A
LINE_A_SEG = LINE_A[2:]
LINE_B_SEG = LINE_B[2:]


def line_frame(seg, colour=(0, 255, 0, 255), width=1280, height=960):
    """Khung hình nền nhạt có một tuyến vẽ đúng chỗ `seg` (mặc định màu XANH).

    Từ khi tuyến bị cô lập chỉ được gỡ khi ĐỌC ĐƯỢC nó đã xanh, các test phục hồi
    của chế độ OpenCV phải đưa vào khung hình thật chứ không chỉ "vắng mặt".
    """
    img = np.full((height, width, 4), (215, 190, 190, 255), np.uint8)
    cv2.line(img, (seg[0], seg[1]), (seg[2], seg[3]), colour, 4, cv2.LINE_AA)
    return img


def blank_frame(width=1280, height=960):
    """Khung hình trắng trơn: không đọc được màu tuyến (cửa sổ bị che)."""
    return np.full((height, width, 4), (215, 190, 190, 255), np.uint8)


def downs(events):
    return [e for e in events if e["event_type"] == "SDH_DOWN"]


def ups(events):
    return [e for e in events if e["event_type"] == TYPE_UP]


class VisionRecoveryTests(unittest.TestCase):
    def make(self, **kwargs):
        emitted = []
        return VisionMonitor(on_sdh_event=emitted.extend, **kwargs), emitted

    def scan(self, monitor, clusters, times=1, frame=None):
        for _ in range(times):
            monitor._process_detection(list(clusters), frame)

    # ── Phục hồi chung ───────────────────────────────────────────────────────

    def test_sdh_clear_emits_recovery(self):
        monitor, emitted = self.make()
        monitor._is_currently_down = True

        self.scan(monitor, [], times=3)

        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]["event_type"], TYPE_UP)

    def test_disabling_stuck_detection_resolves_stuck_alarm(self):
        monitor, emitted = self.make()
        monitor._is_stuck = True

        monitor.set_freeze_detection_enabled(False)

        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]["event_type"], TYPE_UP)

    # ── Mỗi tuyến đứt chỉ báo một lần rồi bị cô lập ──────────────────────────

    def test_line_alarms_once_after_confirmation(self):
        monitor, emitted = self.make()

        self.scan(monitor, [LINE_A])
        self.assertEqual(downs(emitted), [])           # mới thấy 1 lượt: chưa báo

        self.scan(monitor, [LINE_A])
        self.assertEqual(len(downs(emitted)), 1)       # đủ 2 lượt: báo

        self.scan(monitor, [LINE_A], times=20)
        self.assertEqual(len(downs(emitted)), 1)       # vẫn đứt: không báo lại

    def test_single_scan_blip_never_alarms(self):
        monitor, emitted = self.make()

        for _ in range(4):
            self.scan(monitor, [LINE_A])
            self.scan(monitor, [], times=2)

        self.assertEqual(emitted, [])
        self.assertEqual(monitor.tracked_lines(), [])

    def test_no_time_based_realarm(self):
        monitor, emitted = self.make()
        with patch("scraper.vision_monitor.time.time", return_value=1000.0):
            self.scan(monitor, [LINE_A], times=3)
        with patch("scraper.vision_monitor.time.time", return_value=1000.0 + 24 * 3600):
            self.scan(monitor, [LINE_A], times=3)

        self.assertEqual(len(downs(emitted)), 1)

    def test_ack_does_not_change_isolation(self):
        monitor, emitted = self.make()
        self.scan(monitor, [LINE_A], times=2)
        monitor.ack_all_active()

        self.scan(monitor, [LINE_A, (302, 201, 101, 101, 498, 299)], times=6)

        self.assertEqual(len(downs(emitted)), 1)
        self.assertEqual(len(monitor.tracked_lines()), 1)

    @unittest.skipUnless(_HAVE_CV2, "cần opencv-python")
    def test_recover_then_break_again_alarms_again(self):
        """Phục hồi của tuyến OpenCV: phải ĐỌC ĐƯỢC tuyến đã xanh (không phải chỉ vắng mặt)."""
        monitor, emitted = self.make()
        green = line_frame(LINE_A_SEG)
        self.scan(monitor, [LINE_A], times=3, frame=green)
        self.assertEqual(len(downs(emitted)), 1)

        # 2 lượt xanh chưa đủ, lượt thứ 3 mới gỡ cô lập
        self.scan(monitor, [], times=2, frame=green)
        self.assertEqual(ups(emitted), [])
        self.scan(monitor, [], frame=green)
        self.assertEqual(len(ups(emitted)), 1)
        self.assertEqual(monitor.tracked_lines(), [])

        self.scan(monitor, [LINE_A], times=2, frame=line_frame(LINE_A_SEG, (0, 0, 255, 255)))   # đứt lại
        self.assertEqual(len(downs(emitted)), 2)

    # ── Mất dấu tạm thời không phải là phục hồi ──────────────────────────────

    def test_one_or_two_missed_scans_do_not_alarm_again(self):
        """Mất dấu tạm thời: khung hình không đọc ra màu xanh nên tuyến VẪN bị cô lập."""
        monitor, emitted = self.make()
        self.scan(monitor, [LINE_A, LINE_B], times=2, frame=line_frame(LINE_A_SEG))
        self.assertEqual(len(downs(emitted)), 1)

        self.scan(monitor, [LINE_B], times=2, frame=blank_frame())   # A mất dấu 2 lượt
        self.scan(monitor, [LINE_A, LINE_B], times=3, frame=line_frame(LINE_A_SEG))

        self.assertEqual(len(downs(emitted)), 1)
        self.assertEqual(len(monitor.tracked_lines()), 2)

    @unittest.skipUnless(_HAVE_CV2, "cần opencv-python")
    def test_line_dropped_after_three_green_scans_while_other_remains(self):
        monitor, emitted = self.make()
        self.scan(monitor, [LINE_A, LINE_B], times=2, frame=line_frame(LINE_A_SEG))

        # A đã xanh trở lại (đọc được 3 lượt liên tiếp) trong khi B còn đứt
        self.scan(monitor, [LINE_B], times=3, frame=line_frame(LINE_A_SEG))

        self.assertEqual(len(monitor.tracked_lines()), 1)
        self.assertEqual(ups(emitted), [])             # chưa hết sự cố SDH
        self.assertEqual(monitor._incident_count, 1)

        self.scan(monitor, [LINE_A, LINE_B], times=2, frame=line_frame(LINE_A_SEG, (0, 0, 255, 255)))
        self.assertEqual(len(downs(emitted)), 2)       # A đứt lại → báo động mới

    # ── Nhận ra đúng tuyến ───────────────────────────────────────────────────

    def test_second_line_alarms_while_first_is_isolated(self):
        monitor, emitted = self.make()
        self.scan(monitor, [LINE_A], times=3)

        self.scan(monitor, [LINE_A, LINE_B], times=2)

        self.assertEqual(len(downs(emitted)), 2)
        self.assertIn("2 tuyến", downs(emitted)[1]["message"])

    def test_partial_detection_is_the_same_line(self):
        monitor, emitted = self.make()
        self.scan(monitor, [LINE_A], times=2)

        left_half = (200, 150, 100, 100, 300, 200)
        right_half = (410, 255, 320, 210, 500, 300)
        self.scan(monitor, [left_half], times=3)                 # bị che nửa phải
        self.scan(monitor, [left_half, right_half], times=3)     # nhãn đè lên giữa
        self.scan(monitor, [(302, 203, 102, 103, 502, 303)], times=3)   # xê dịch vài px

        self.assertEqual(len(downs(emitted)), 1)
        self.assertEqual(len(monitor.tracked_lines()), 1)

    def test_collinear_next_span_is_a_new_line(self):
        monitor, emitted = self.make()
        span_ab = (255, 260, 80, 260, 430, 260)
        span_bc = (645, 260, 470, 260, 820, 260)
        self.scan(monitor, [span_ab], times=3)

        self.scan(monitor, [span_ab, span_bc], times=2)

        self.assertEqual(len(downs(emitted)), 2)

    def test_point_clusters_of_simple_mode(self):
        monitor, emitted = self.make()
        self.scan(monitor, [(0, 0)], times=6)
        self.assertEqual(len(downs(emitted)), 1)

        self.scan(monitor, [], times=3)
        self.scan(monitor, [(0, 0)], times=2)
        self.assertEqual(len(downs(emitted)), 2)

    # ── Hình học ─────────────────────────────────────────────────────────────

    def test_group_segments_joins_edges_but_keeps_crossing_lines_apart(self):
        segments = [
            (100, 100, 500, 300), (102, 106, 502, 306),    # hai mép của cùng một tuyến
            (100, 400, 700, 100),                          # tuyến cắt chéo
            (510, 305, 560, 330),                          # mảnh nối tiếp của tuyến đầu
        ]
        groups = vm._group_segments(segments)

        self.assertEqual(len(groups), 2)

    def test_overlap_fraction(self):
        tracked = (0, 0, 400, 0)
        self.assertAlmostEqual(vm._overlap_fraction(tracked, (100, 0, 300, 0)), 1.0)
        self.assertAlmostEqual(vm._overlap_fraction(tracked, (440, 0, 800, 0)), 0.0)
        self.assertLess(vm._overlap_fraction(tracked, (0, 0, 800, 0)), 0.6)

    # ── Các phần khác ────────────────────────────────────────────────────────

    def test_analyze_simple_error_returns_none(self):
        monitor, _ = self.make()
        self.assertIsNone(monitor._analyze_simple(None))

    def test_old_cooldown_setters_still_accept_values(self):
        """Giữ cho mã cũ gọi không lỗi; giá trị không còn ảnh hưởng tới báo động."""
        monitor, emitted = self.make()
        monitor.set_cluster_cooldown_seconds(0)
        self.assertEqual(monitor.cluster_cooldown_seconds, 60)
        monitor.set_cluster_cooldown_seconds(600)
        self.assertEqual(monitor.recheck_interval_min, 10)

        with patch("scraper.vision_monitor.time.time", return_value=1000.0):
            self.scan(monitor, [LINE_A], times=2)
        with patch("scraper.vision_monitor.time.time", return_value=5000.0):
            self.scan(monitor, [LINE_A], times=2)
        self.assertEqual(len(downs(emitted)), 1)

    def test_window_source_loss_reports_once_and_recovers(self):
        emitted = []
        monitor = VisionMonitor(on_sdh_event=emitted.extend)
        monitor.target_window_keyword = "SDH"

        with patch.object(
            monitor, "_refresh_region_from_window", return_value=(False, "x")
        ):
            self.assertFalse(monitor._check_window_source())
            self.assertFalse(monitor._check_window_source())
            self.assertFalse(monitor._check_window_source())

            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0]["event_type"], TYPE_SDH_STUCK)
            self.assertEqual(emitted[0]["severity"], "Critical")

            # Đã báo rồi thì không phát thêm
            self.assertFalse(monitor._check_window_source())
            self.assertEqual(len(emitted), 1)

        with patch.object(
            monitor, "_refresh_region_from_window", return_value=(True, "SDH")
        ):
            self.assertTrue(monitor._check_window_source())

        self.assertEqual(len(emitted), 2)
        self.assertEqual(emitted[1]["event_type"], TYPE_UP)
        self.assertEqual(emitted[1]["node"], "Phần mềm SDH / ROI Vision")


if __name__ == "__main__":
    unittest.main()
