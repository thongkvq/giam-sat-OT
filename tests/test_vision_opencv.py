"""Chạy đúng đường nhận dạng OpenCV trên ảnh dựng. Bỏ qua khi máy không có OpenCV."""
import contextlib
import io
import tempfile
import unittest

try:
    import cv2
    import numpy as np
    _HAVE_CV2 = True
except ImportError:
    _HAVE_CV2 = False

from scraper.vision_monitor import VisionMonitor

W, H = 900, 520
BG = (40, 30, 25, 255)
RED = (0, 0, 255, 255)        # BGRA như ảnh mss
GREEN = (0, 200, 0, 255)
LINES = {
    "A": ((80, 90), (760, 380)),
    "B": ((120, 440), (800, 120)),    # cắt chéo qua A
}
STAR = {
    "1": ((450, 260), (120, 80)),
    "2": ((450, 260), (800, 100)),
    "3": ((450, 260), (450, 480)),
}


def frame(lines, red=(), thick=2, extra=None):
    img = np.full((H, W, 4), BG, np.uint8)
    for name, (p, q) in lines.items():
        cv2.line(img, p, q, RED if name in red else GREEN, thick)
    for p, q in lines.values():
        for x, y in (p, q):                       # biểu tượng node ở hai đầu tuyến
            cv2.rectangle(img, (x - 12, y - 9), (x + 12, y + 9), (200, 200, 200, 255), -1)
    if extra:
        extra(img)
    return img


@unittest.skipUnless(_HAVE_CV2, "cần opencv-python")
class OpenCvDetectionTests(unittest.TestCase):
    def run_frames(self, frames):
        events = []
        with contextlib.redirect_stdout(io.StringIO()):
            monitor = VisionMonitor(on_sdh_event=events.extend, detection_mode="opencv")
            monitor._log_dir = tempfile.mkdtemp()
            counts = []
            for img in frames:
                found = monitor._analyze_opencv(img)
                self.assertIsNotNone(found)
                counts.append(len(found))
                # Đưa luôn khung hình đã phân tích: tuyến bị cô lập chỉ được gỡ khi
                # ĐỌC ĐƯỢC nó đã xanh trở lại (không còn "vắng 3 lượt là phục hồi").
                monitor._process_detection(found, img)
        downs = [e for e in events if e["event_type"] == "SDH_DOWN"]
        ups = [e for e in events if e["event_type"] == "NODE_UP"]
        return downs, ups, counts

    def test_no_red_no_alarm(self):
        downs, ups, counts = self.run_frames([frame(LINES)] * 5)
        self.assertEqual((len(downs), len(ups), set(counts)), (0, 0, {0}))

    def test_broken_line_alarms_exactly_once(self):
        downs, _, counts = self.run_frames([frame(LINES, "A")] * 12)
        self.assertEqual(len(downs), 1)
        self.assertEqual(set(counts), {1})

    def test_two_crossing_broken_lines_are_both_detected(self):
        downs, ups, counts = self.run_frames([frame(LINES, "AB")] * 5)
        self.assertEqual(set(counts), {2})
        self.assertEqual(len(downs), 1)
        self.assertIn("2 tuyến", downs[0]["message"])
        self.assertEqual(ups, [])

    def test_node_down_star_of_lines_is_detected(self):
        downs, _, counts = self.run_frames([frame(STAR, "123")] * 5)
        self.assertEqual(set(counts), {3})
        self.assertEqual(len(downs), 1)

    def test_second_line_breaking_later_alarms_again(self):
        downs, _, _ = self.run_frames([frame(LINES, "A")] * 3 + [frame(LINES, "AB")] * 4)
        self.assertEqual(len(downs), 2)

    def test_partly_covered_line_does_not_alarm_again(self):
        def cover(img):
            cv2.rectangle(img, (0, 0), (420, H), (90, 90, 90, 255), -1)

        frames = [frame(LINES, "A")] * 3 + [frame(LINES, "A", extra=cover)] * 3 + [frame(LINES, "A")] * 3
        downs, _, _ = self.run_frames(frames)
        self.assertEqual(len(downs), 1)

    def test_label_over_the_line_does_not_alarm_again(self):
        def label(img):
            cv2.rectangle(img, (380, 200), (460, 260), BG, -1)

        frames = [frame(LINES, "A", extra=label) if i % 2 else frame(LINES, "A") for i in range(10)]
        downs, _, _ = self.run_frames(frames)
        self.assertEqual(len(downs), 1)

    def test_recover_then_break_again(self):
        frames = [frame(LINES, "A")] * 3 + [frame(LINES)] * 4 + [frame(LINES, "A")] * 3
        downs, ups, _ = self.run_frames(frames)
        self.assertEqual((len(downs), len(ups)), (2, 1))

    def test_one_scan_red_blip_is_ignored(self):
        frames = [frame(LINES), frame(LINES, "A"), frame(LINES), frame(LINES), frame(LINES)]
        downs, ups, _ = self.run_frames(frames)
        self.assertEqual((len(downs), len(ups)), (0, 0))

    def test_solid_red_block_is_not_a_line(self):
        def block(img):
            cv2.rectangle(img, (300, 420), (560, 470), RED, -1)

        downs, _, counts = self.run_frames([frame({"A": LINES["A"]}, extra=block)] * 5)
        self.assertEqual((len(downs), set(counts)), (0, {0}))

    def test_text_labels_are_not_lines(self):
        def labels(img):
            cv2.putText(img, "NODE-DOWN-ALARM-TEXT-RED-LABEL", (20, 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, RED, 1, cv2.LINE_AA)
            cv2.putText(img, "Canh bao: INTERFACE GigabitEthernet1/0/21", (20, 500),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (60, 90, 255, 255), 1, cv2.LINE_AA)

        downs, _, counts = self.run_frames([frame(LINES, extra=labels)] * 4)
        self.assertEqual((len(downs), set(counts)), (0, {0}))

        downs, _, counts = self.run_frames([frame(LINES, "A", extra=labels)] * 4)
        self.assertEqual((len(downs), set(counts)), (1, {1}))

    def test_thick_cable_is_one_line_and_saves_one_image(self):
        import os

        events = []
        with contextlib.redirect_stdout(io.StringIO()):
            monitor = VisionMonitor(on_sdh_event=events.extend, detection_mode="opencv")
            monitor._log_dir = tempfile.mkdtemp()
            for _ in range(20):
                monitor._process_detection(monitor._analyze_opencv(frame(LINES, "A", thick=10)))
        # Mỗi báo động lưu 2 ảnh: bản có đánh dấu (incident_<t>.png) và bản RAW
        # (incident_<t>_raw.png) — bản đánh dấu vẽ đè lên tuyến nên không đọc lại được màu.
        images = sorted(f for f in os.listdir(monitor._log_dir) if f.startswith("incident_"))
        raw = [f for f in images if f.endswith("_raw.png")]
        marked = [f for f in images if not f.endswith("_raw.png")]
        self.assertEqual(len([e for e in events if e["event_type"] == "SDH_DOWN"]), 1)
        self.assertEqual(len(monitor.tracked_lines()), 1)
        self.assertEqual((len(marked), len(raw)), (1, 1))
        stamps = {f[len("incident_"):].removesuffix("_raw.png").removesuffix(".png") for f in images}
        self.assertEqual(len(stamps), 1)          # hai ảnh của cùng một sự cố


if __name__ == "__main__":
    unittest.main()
