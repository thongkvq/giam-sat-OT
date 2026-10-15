"""Vision SDH trên ảnh THẬT của máy trực + các luật mới.

Ảnh trong tests/fixtures/sdh_real/ là ảnh BGR chụp đúng vùng ROI của máy trực
(các ảnh `incident_*` đã bị ứng dụng vẽ dải màu CYAN lên chính tuyến nó phát
hiện, nên tuyến nằm dưới vệt cyan không thể dò lại được ở đó).

Bỏ qua toàn bộ khi máy không có OpenCV/numpy.
"""
import contextlib
import io
import math
import os
import re
import tempfile
import unittest
from unittest import mock

try:
    import cv2
    import numpy as np
    _HAVE_CV2 = True
except ImportError:  # pragma: no cover - máy không có thư viện
    _HAVE_CV2 = False

from scraper import vision_monitor as vm
from scraper.vision_monitor import TYPE_UP, VisionMonitor

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "sdh_real")

# Tuyến đứt thật REG DUC HUE – BEN TRE trên ảnh 1281x955 (đo được ở 10:33).
REAL_LINK = (628, 497, 654, 595)
ROI = {"top": 0, "left": 0, "width": 1281, "height": 955}


def load(name):
    """Ảnh fixture -> mảng BGRA đúng như thứ _analyze_opencv nhận từ mss."""
    img = cv2.imread(os.path.join(FIXTURES, name))
    if img is None:  # pragma: no cover - thiếu fixture
        raise unittest.SkipTest(f"thiếu fixture {name}")
    return cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)


def lavender_frame(width=1281, height=955):
    """Khung hình trắng trơn (nền bản đồ nhạt) — không đọc được màu tuyến."""
    return np.full((height, width, 4), (215, 190, 190, 255), np.uint8)


def province_sliver_frame():
    """Ảnh dựng mô phỏng đúng chỗ sinh báo động GIẢ trên bản đồ thật.

    Nền là màu tím nhạt của bản đồ ~RGB(190,190,215). Vùng tỉnh tô đỏ sẫm/mận
    (RGB(110,30,31) → (146,94,99), HSV V 110..161) ở đây là một DẢI DÀI MẢNH dọc
    theo tuyến: trên bản đồ thật tuyến xanh chạy men theo biên tỉnh nên phần tỉnh
    còn lộ ra chỉ là một dải mỏng như vậy (ảnh thật 10:33: đỏ 14px – tuyến – đỏ
    14px – nền nhạt). Một tuyến XANH 4px chạy dọc giữa dải như tuyến thật.
    """
    height, width = 520, 900
    img = np.full((height, width, 4), (215, 190, 190, 255), np.uint8)
    p, q = np.array([60.0, 110.0]), np.array([840.0, 420.0])
    along = (q - p) / np.linalg.norm(q - p)
    normal = np.array([-along[1], along[0]])
    quad = np.array([p - normal * 6, q - normal * 6, q + normal * 8, p + normal * 8], np.int32)
    gradient = np.zeros((height, width, 3), np.uint8)          # BGR
    for i in range(height):
        t = i / height
        gradient[i, :] = (int(31 + (99 - 31) * t), int(30 + (94 - 30) * t), int(110 + (146 - 110) * t))
    region = np.zeros((height, width), np.uint8)
    cv2.fillPoly(region, [quad], 255)
    selected = region > 0
    for channel in range(3):
        img[selected, channel] = gradient[selected, channel]
    cv2.line(img, tuple(p.astype(int)), tuple(q.astype(int)), (0, 255, 0, 255), 4, cv2.LINE_AA)
    return img


@unittest.skipUnless(_HAVE_CV2, "cần opencv-python và numpy")
class VisionSdhRealTests(unittest.TestCase):
    def make(self, **kwargs):
        events = []
        monitor = VisionMonitor(on_sdh_event=events.extend, detection_mode="opencv", **kwargs)
        monitor._log_dir = tempfile.mkdtemp()
        return monitor, events

    def scan(self, monitor, frame, times=1):
        """Đúng một lượt quét thật: dò tuyến rồi đưa cả khung hình vào luật báo động."""
        found = None
        for _ in range(times):
            with contextlib.redirect_stdout(io.StringIO()):
                found = monitor._analyze_opencv(frame)
                self.assertIsNotNone(found, "lỗi phân tích ảnh")
                monitor._process_detection(found, frame)
        return found

    def log_text(self, monitor):
        path = os.path.join(monitor._log_dir, "vision_sdh.log")
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    def downs(self, events):
        return [e for e in events if e["event_type"] == "SDH_DOWN"]

    def ups(self, events):
        return [e for e in events if e["event_type"] == TYPE_UP]

    # ── 1. Cắt ngưỡng V vẫn còn bắt được tuyến đứt thật ──────────────────────

    def test_real_broken_link_is_still_detected(self):
        for name in ("1033_clean_red.png", "0916_alarm_real.png"):
            monitor, _ = self.make()
            found = self.scan(monitor, load(name))
            self.assertTrue(found, f"{name}: phải còn thấy tuyến đứt thật")

            mid = ((REAL_LINK[0] + REAL_LINK[2]) / 2, (REAL_LINK[1] + REAL_LINK[3]) / 2)
            near = [
                det for det in found
                if vm._seg_length(det[2:]) >= 80
                and math.hypot((det[2] + det[4]) / 2 - mid[0], (det[3] + det[5]) / 2 - mid[1]) < 30
            ]
            self.assertTrue(near, f"{name}: tuyến đứt phải ở đúng chỗ REG DUC HUE – BEN TRE, thấy {found}")

    # ── 2. Vùng đỏ sẫm của bản đồ không còn bị coi là tuyến đứt ──────────────

    def test_dark_red_province_sliver_is_not_a_line_any_more(self):
        frame = province_sliver_frame()
        monitor, _ = self.make()

        # Ngưỡng CŨ (V >= 80) chính là hành vi đang chạy trên máy trực: dải đỏ sẫm
        # của tỉnh bị nhận là "tuyến đứt" → báo động giả (09:51, 10:44, 11:03).
        with mock.patch.object(vm, "_RED_MIN_VALUE", 80):
            with contextlib.redirect_stdout(io.StringIO()):
                old = monitor._analyze_opencv(frame)
        self.assertGreaterEqual(len(old), 1, "ngưỡng cũ phải tái hiện được báo động giả")

        with contextlib.redirect_stdout(io.StringIO()):
            new = monitor._analyze_opencv(frame)
        self.assertEqual(new, [], "đỏ sẫm (V < 200) không được coi là tuyến đứt nữa")

    def test_province_sliver_does_not_alarm_even_on_real_frame(self):
        monitor, events = self.make()
        self.scan(monitor, load("1103_alarm_false_line_real_green.png"), times=4)
        self.assertEqual(events, [])

    # ── 3. Chỉ phục hồi khi ĐỌC ĐƯỢC tuyến đã xanh ───────────────────────────

    def test_recovery_only_when_the_link_reads_green(self):
        monitor, events = self.make()
        self.scan(monitor, load("1033_clean_red.png"), times=2)
        self.assertEqual(len(self.downs(events)), 1)
        incidents = sorted(f for f in os.listdir(monitor._log_dir) if f.startswith("incident_"))
        self.assertIn("_raw.png", " ".join(incidents))          # có cả ảnh RAW

        # Ảnh 11:03: tuyến đã xanh thật ở đúng chỗ đó.
        self.scan(monitor, load("1103_alarm_false_line_real_green.png"), times=2)
        self.assertEqual(self.ups(events), [], "2 lượt xanh chưa đủ để gỡ cô lập")
        self.assertEqual(self.log_text(monitor).count("đọc được: ĐÃ XANH"), 1,
                         "chỉ ghi log khi kết quả đọc ĐỔI so với lượt trước")

        self.scan(monitor, load("1103_alarm_false_line_real_green.png"))
        self.assertEqual(len(self.ups(events)), 1)
        self.assertEqual(len(self.downs(events)), 1, "không được báo động lại")
        self.assertFalse(monitor._is_currently_down)
        self.assertTrue([f for f in os.listdir(monitor._log_dir) if f.startswith("recovery_")],
                        "phải lưu ảnh RAW lúc phục hồi")
        self.assertIn("PHỤC HỒI", self.log_text(monitor))

    def test_still_red_or_unreadable_never_recovers(self):
        # (a) Tuyến VẪN ĐỎ nhưng Hough không dò ra (nâng độ dài tối thiểu lên vô lý):
        #     đọc dọc tuyến phải ra "CÒN ĐỎ" → vẫn cô lập, không phục hồi, không báo lại.
        monitor, events = self.make()
        self.scan(monitor, load("1033_clean_red.png"), times=2)
        monitor.set_min_line_length(1000)
        self.scan(monitor, load("1033_clean_red.png"), times=6)

        self.assertEqual(self.ups(events), [], "tuyến vẫn đỏ thì không được báo phục hồi")
        self.assertEqual(len(self.downs(events)), 1, "không được báo động lại")
        self.assertTrue(monitor._is_currently_down)
        self.assertEqual(len(monitor.tracked_lines()), 1, "tuyến vẫn phải đang bị cô lập")
        self.assertIn("CÒN ĐỎ", self.log_text(monitor))

        # (b) Khung hình trắng trơn (cửa sổ bị che / nội dung khác): không đọc được màu
        #     → vẫn cô lập, không phát event nào.
        monitor, events = self.make()
        self.scan(monitor, load("1033_clean_red.png"), times=2)
        self.scan(monitor, lavender_frame(), times=6)

        self.assertEqual(self.ups(events), [], "không đọc được thì không được báo phục hồi")
        self.assertEqual(len(self.downs(events)), 1)
        self.assertTrue(monitor._is_currently_down)
        self.assertEqual(len(monitor.tracked_lines()), 1)
        self.assertIn("KHÔNG ĐỌC ĐƯỢC", self.log_text(monitor))

    # ── 4. Chọn lại ROI không được quên tuyến đang cô lập ────────────────────

    @unittest.skipUnless(vm._MSS_AVAILABLE, "cần mss để gọi start()")
    def test_restart_keeps_isolation_and_later_recovers(self):
        monitor, events = self.make()
        self.scan(monitor, load("1033_clean_red.png"), times=2)
        self.assertEqual(len(self.downs(events)), 1)

        # Đúng chuỗi thao tác của ui_dashboard khi người trực chọn lại ROI.
        with mock.patch.object(VisionMonitor, "_run_loop", lambda self: None):
            monitor.stop()
            monitor.set_region(ROI["top"], ROI["left"], ROI["width"], ROI["height"])
            monitor.start()
        self.assertTrue(monitor._is_currently_down, "còn đứt thì không được coi là đã phục hồi")

        self.scan(monitor, load("1033_clean_red.png"), times=3)
        self.assertEqual(len(self.downs(events)), 1, "không được báo động lại sau khi khởi động lại")
        self.assertTrue(all(line["alarmed"] for line in monitor.tracked_lines()))
        self.assertIn("nhận lại tuyến đang cô lập sau khi khởi động lại", self.log_text(monitor))

        self.scan(monitor, load("1103_alarm_false_line_real_green.png"), times=3)
        self.assertEqual(len(self.ups(events)), 1, "phục hồi thật thì vẫn phải phát event")

    @unittest.skipUnless(vm._MSS_AVAILABLE, "cần mss để gọi start()")
    def test_restart_without_readopting_never_infers_recovery(self):
        # Chọn lại ROI sang chỗ không còn thấy tuyến: vắng mặt KHÔNG được thành "phục hồi".
        monitor, events = self.make()
        self.scan(monitor, load("1033_clean_red.png"), times=2)
        with mock.patch.object(VisionMonitor, "_run_loop", lambda self: None):
            monitor.stop()
            monitor.set_region(ROI["top"], ROI["left"], ROI["width"], ROI["height"])
            monitor.start()
        self.assertTrue(monitor._is_currently_down)
        self.scan(monitor, lavender_frame(), times=10)

        self.assertEqual(self.ups(events), [], "không thấy xanh thì không được báo phục hồi")
        self.assertEqual(len(self.downs(events)), 1)
        self.assertFalse(monitor._is_currently_down, "hết thời gian nhận lại thì kết thúc im lặng")
        self.assertIn("không nhận lại được", self.log_text(monitor))

    # ── 5. Không đọc được màu quá lâu thì bỏ theo dõi, KHÔNG báo phục hồi ────

    def test_unreadable_too_long_is_dropped_without_recovery(self):
        monitor, events = self.make()
        with mock.patch("scraper.vision_monitor.time.time", return_value=1000.0):
            self.scan(monitor, load("1033_clean_red.png"), times=2)
        self.assertEqual(len(self.downs(events)), 1)

        blank = lavender_frame()
        with mock.patch("scraper.vision_monitor.time.time", return_value=1001.0):
            self.scan(monitor, blank)
        self.assertEqual(len(monitor.tracked_lines()), 1)       # mới không đọc được 1 lượt

        with mock.patch("scraper.vision_monitor.time.time",
                        return_value=1001.0 + vm._UNREADABLE_DROP_SECONDS + 1):
            self.scan(monitor, blank)

        self.assertEqual(monitor.tracked_lines(), [])
        self.assertEqual(self.ups(events), [], "chưa hề thấy phục hồi thì không phát event")
        self.assertFalse(monitor._is_currently_down)
        self.assertIn("BỎ THEO DÕI", self.log_text(monitor))

    # ── 6. Log quyết định của Vision ─────────────────────────────────────────

    def test_vision_log_is_written_and_rotated(self):
        monitor, _ = self.make()
        self.scan(monitor, load("1033_clean_red.png"), times=2)

        text = self.log_text(monitor)
        self.assertTrue(re.search(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] ", text, re.M))
        self.assertIn("Tuyến ứng viên", text)
        self.assertIn("BÁO ĐỘNG", text)

        monitor._vision_log_max_bytes = 300
        for index in range(60):
            monitor._vlog(f"lượt {index} " + "x" * 80)

        files = os.listdir(monitor._log_dir)
        self.assertIn("vision_sdh.log", files)
        for index in range(1, vm._VISION_LOG_BACKUPS + 1):
            self.assertIn(f"vision_sdh.log.{index}", files)
        self.assertNotIn(f"vision_sdh.log.{vm._VISION_LOG_BACKUPS + 1}", files)


if __name__ == "__main__":
    unittest.main()
