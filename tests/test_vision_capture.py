"""Chụp cửa sổ đang gắn: không bị che thì chụp màn hình; bị che thì ghép nền + các lớp nổi của chính ứng dụng đó."""
import unittest
from unittest.mock import patch

from scraper import vision_monitor as vm
from scraper.vision_monitor import VisionMonitor

_READY = vm._MSS_AVAILABLE and vm._PIL_AVAILABLE and vm._WIN32GUI_AVAILABLE

FRAME, MAP_LAYER = 1234, 5678
GREY, WHITE, BLACK = (144, 136, 128, 255), (255, 255, 255, 255), (0, 0, 0, 255)      # BGRA


def bgra(width, height, colour):
    return bytes(colour) * (width * height)


@unittest.skipUnless(_READY, "cần mss, Pillow và pywin32")
class WindowCaptureTests(unittest.TestCase):
    def make(self):
        monitor = VisionMonitor(on_sdh_event=lambda events: None)
        monitor.target_window_keyword = "SDH"
        monitor.target_window_hwnd = FRAME
        monitor.monitor_region = {"left": 100, "top": 50, "width": 300, "height": 200}
        return monitor

    def plan(self, monitor, layers, covered, shots):
        """Chạy _plan_capture với danh sách lớp và ảnh từng cửa sổ giả; trả (lý do không giám sát được, ảnh ghép)."""
        with patch.object(vm, "window_layers", return_value=(layers, covered)),                 patch.object(vm, "capture_window_bgra", side_effect=lambda hwnd: shots.get(hwnd)),                 patch.object(vm.win32gui, "ClientToScreen", return_value=(160, 90)),                 patch.object(vm.win32gui, "GetClientRect", return_value=(0, 0, 120, 80)):
            reason = monitor._plan_capture()
        return reason, monitor._pending_shot

    BOTH = {FRAME: (300, 200, bgra(300, 200, GREY)), MAP_LAYER: (120, 80, bgra(120, 80, WHITE))}

    def test_uncovered_window_uses_the_screen(self):
        monitor = self.make()
        reason, shot = self.plan(monitor, [MAP_LAYER], False, self.BOTH)

        self.assertEqual((reason, shot), ("", None))
        self.assertFalse(monitor.window_covered)

    def test_covered_window_is_composed_from_its_own_layers(self):
        monitor = self.make()
        monitor._compose_trusted = True
        reason, shot = self.plan(monitor, [MAP_LAYER], True, self.BOTH)

        self.assertEqual(reason, "")
        self.assertTrue(monitor.window_covered)
        self.assertEqual((shot.width, shot.height), (300, 200))
        self.assertEqual(shot.pixel(10, 10), (128, 136, 144))        # nền của khung
        self.assertEqual(shot.pixel(60, 40), (255, 255, 255))        # lớp bản đồ dán đúng vị trí (160-100, 90-50)
        self.assertEqual(shot.pixel(179, 119), (255, 255, 255))
        self.assertEqual(shot.pixel(181, 121), (128, 136, 144))
        self.assertEqual(shot.pixel(299, 199), (128, 136, 144))

    def test_covered_window_is_not_monitored_until_hidden_capture_was_verified(self):
        for trusted in (None, False):
            monitor = self.make()
            monitor._compose_trusted = trusted
            reason, shot = self.plan(monitor, [MAP_LAYER], True, self.BOTH)

            self.assertIn("bị ứng dụng giám sát che", reason)
            self.assertIsNone(shot)

    def test_black_layer_is_skipped(self):
        monitor = self.make()
        monitor._compose_trusted = True
        _reason, shot = self.plan(monitor, [MAP_LAYER], True, {
            FRAME: (300, 200, bgra(300, 200, GREY)),
            MAP_LAYER: (120, 80, bgra(120, 80, BLACK)),
        })

        self.assertEqual(shot.pixel(60, 40), (128, 136, 144))

    def test_covered_window_with_black_or_failed_frame_is_not_monitored(self):
        for shots in ({FRAME: (300, 200, bgra(300, 200, BLACK))}, {}):
            monitor = self.make()
            monitor._compose_trusted = True
            reason, shot = self.plan(monitor, [], True, shots)

            self.assertTrue(reason)
            self.assertIsNone(shot)

    def test_offscreen_window_is_composed_even_when_uncovered(self):
        monitor = self.make()
        monitor.window_offscreen = True
        reason, shot = self.plan(monitor, [], False, {FRAME: (300, 200, bgra(300, 200, GREY))})

        self.assertEqual(reason, "")
        self.assertEqual((shot.width, shot.height), (300, 200))

    def test_manual_region_never_uses_window_capture(self):
        monitor = self.make()
        monitor.set_region(10, 10, 300, 200)
        with patch.object(vm, "window_layers") as layers:
            self.assertEqual(monitor._plan_capture(), "")
        layers.assert_not_called()

    def learn(self, monitor, screen_colour, shots):
        from mss.screenshot import ScreenShot
        screen = ScreenShot(bytearray(bgra(300, 200, screen_colour)), {"left": 100, "top": 50, "width": 300, "height": 200})
        monitor._visible_layers = []
        with patch.object(vm, "capture_window_bgra", side_effect=lambda hwnd: shots.get(hwnd)):
            monitor._learn_compose_trust(screen)
        return monitor._compose_trusted

    def test_hidden_capture_is_trusted_only_when_it_matches_the_screen(self):
        frame_only = {FRAME: (300, 200, bgra(300, 200, GREY))}
        self.assertTrue(self.learn(self.make(), GREY, frame_only))
        self.assertFalse(self.learn(self.make(), WHITE, frame_only))     # màn hình có bản đồ, chụp ngầm chỉ ra nền
        self.assertFalse(self.learn(self.make(), GREY, {}))              # chụp ngầm hỏng

    def test_window_covered_without_verified_capture_raises_the_lost_window_alarm(self):
        events = []
        monitor = VisionMonitor(on_sdh_event=events.extend)
        monitor.target_window_keyword = "SDH"
        with patch.object(monitor, "_refresh_region_from_window", return_value=(True, "SDH")),                 patch.object(monitor, "_plan_capture", return_value="cửa sổ SDH đang bị ứng dụng giám sát che, không chụp ngầm được"):
            results = [monitor._check_window_source() for _ in range(4)]

        self.assertEqual(results, [False] * 4)
        self.assertEqual([e["event_type"] for e in events], ["SDH_STUCK"])
        self.assertIn("bị ứng dụng giám sát che", events[0]["message"])

        with patch.object(monitor, "_refresh_region_from_window", return_value=(True, "SDH")),                 patch.object(monitor, "_plan_capture", return_value=""):
            self.assertTrue(monitor._check_window_source())
        self.assertEqual([e["event_type"] for e in events], ["SDH_STUCK", "NODE_UP"])

    def layers(self, pids, own_pid=999):
        """Thứ tự từ trên xuống: 40, 30, 20, FRAME, 10. Trả (layers, covered) cho vùng của FRAME."""
        rects = {40: (500, 300, 900, 600), 30: (200, 100, 700, 500), 20: (5000, 5000, 5400, 5300),
                 FRAME: (100, 50, 1300, 750), 10: (0, 0, 1920, 1080)}

        def enum(callback, extra):
            for hwnd in (40, 30, 20, FRAME, 10):
                callback(hwnd, extra)

        with patch.object(vm.win32gui, "EnumWindows", side_effect=enum), \
                patch.object(vm.win32gui, "IsWindowVisible", return_value=True), \
                patch.object(vm.win32gui, "IsIconic", return_value=False), \
                patch.object(vm, "_visible_rect", side_effect=rects.get), \
                patch.object(vm, "_is_see_through", return_value=False), \
                patch.object(vm, "_window_pid", side_effect=pids.get), \
                patch.object(vm.os, "getpid", return_value=own_pid):
            return vm.window_layers(FRAME, (108, 81, 1292, 742))

    def test_windows_of_other_programs_above_are_layers_not_covers(self):
        # 30 và 40 thuộc tiến trình lạ (ví dụ khung VNC): là lớp hiển thị, không phải vật che.
        self.assertEqual(self.layers({40: 7, 30: 8, 20: 7, FRAME: 5, 10: 1}), ([30, 40], False))

    def test_only_this_app_counts_as_a_cover(self):
        self.assertEqual(self.layers({40: 999, 30: 8, 20: 7, FRAME: 5, 10: 1}), ([30], True))
        # cửa sổ của ứng dụng này nằm chỗ khác (20) hoặc nằm dưới (10) thì không che
        self.assertEqual(self.layers({40: 7, 30: 8, 20: 999, FRAME: 5, 10: 999}), ([30, 40], False))

    def test_maximized_neighbour_on_the_other_monitor_is_not_a_cover(self):
        # Đúng tình huống máy trực: ứng dụng giám sát phóng to ở màn hình 1, MobaXterm ở màn hình 2.
        # Vùng thật sự hiện ra của ứng dụng giám sát dừng ở x=1920, không đè lên vùng chụp.
        rects = {40: (0, 0, 1920, 1032), FRAME: (1920, 0, 3840, 1040)}

        def enum(callback, extra):
            for hwnd in (40, FRAME):
                callback(hwnd, extra)

        def run(cover_rect):
            rects[40] = cover_rect
            with patch.object(vm.win32gui, "EnumWindows", side_effect=enum), \
                    patch.object(vm.win32gui, "IsWindowVisible", return_value=True), \
                    patch.object(vm.win32gui, "IsIconic", return_value=False), \
                    patch.object(vm, "_visible_rect", side_effect=rects.get), \
                    patch.object(vm, "_is_see_through", return_value=False), \
                    patch.object(vm, "_window_pid", return_value=999), \
                    patch.object(vm.os, "getpid", return_value=999):
                return vm.window_layers(FRAME, (1920, 51, 3840, 1040))

        self.assertEqual(run((0, 0, 1920, 1032)), ([], False))
        self.assertEqual(run((-8, -8, 1928, 1040)), ([], False))       # chỉ lấn 8px viền: vẫn không coi là đè
        self.assertEqual(run((900, 100, 2600, 900)), ([], True))       # kéo hẳn sang đè lên: có đè

    def front(self, rects, pids, see_through=()):
        order = sorted(rects, reverse=True)          # số lớn nằm trên

        def enum(callback, extra):
            for hwnd in order:
                callback(hwnd, extra)

        with patch.object(vm.win32gui, "EnumWindows", side_effect=enum), \
                patch.object(vm.win32gui, "IsWindowVisible", return_value=True), \
                patch.object(vm.win32gui, "IsIconic", return_value=False), \
                patch.object(vm, "_visible_rect", side_effect=rects.get), \
                patch.object(vm, "_is_see_through", side_effect=lambda h: h in see_through), \
                patch.object(vm, "_window_pid", side_effect=pids.get):
            return vm.front_surface(FRAME)

    def test_untitled_detached_tab_of_the_same_program_becomes_the_surface(self):
        main = (1920, 0, 3840, 1040)
        tab = (1920, 8, 3840, 1088)                  # TFormDetachedTab phủ gần hết cửa sổ chính
        self.assertEqual(self.front({FRAME: main, 9000: tab}, {FRAME: 5, 9000: 5}), 9000)
        # của chương trình khác, hoặc chỉ là hộp thoại nhỏ, hoặc đang ẩn: giữ cửa sổ đã chọn
        self.assertEqual(self.front({FRAME: main, 9000: tab}, {FRAME: 5, 9000: 6}), FRAME)
        self.assertEqual(self.front({FRAME: main, 9000: (2200, 200, 2800, 600)}, {FRAME: 5, 9000: 5}), FRAME)
        self.assertEqual(self.front({FRAME: main, 9000: tab}, {FRAME: 5, 9000: 5}, see_through=(9000,)), FRAME)
        # nằm DƯỚI cửa sổ đã chọn thì không tính
        self.assertEqual(self.front({FRAME: main, 100: tab}, {FRAME: 5, 100: 5}), FRAME)

    def test_biggest_window_wins_when_titles_are_the_same(self):
        monitor = VisionMonitor(on_sdh_event=lambda events: None)
        monitor.target_window_keyword = "SDH - MobaXterm"
        sizes = {11: (0, 0, 800, 450), 22: (0, 0, 1900, 1000), 33: (0, 0, 2500, 1300)}
        titles = {11: "SDH - MobaXterm", 22: "SDH - MobaXterm", 33: "SDH - MobaXterm - ghi chú dài hơn"}

        def enum(callback, extra):
            for hwnd in (11, 22, 33):          # lớp nổi đứng trên cùng
                callback(hwnd, extra)

        with patch.object(vm.win32gui, "EnumWindows", side_effect=enum), \
                patch.object(vm.win32gui, "IsWindowVisible", return_value=True), \
                patch.object(vm.win32gui, "IsIconic", return_value=False), \
                patch.object(vm.win32gui, "GetWindowText", side_effect=titles.get), \
                patch.object(vm.win32gui, "GetClientRect", side_effect=sizes.get), \
                patch.object(vm.win32gui, "ClientToScreen", return_value=(0, 23)), \
                patch.object(vm, "front_surface", side_effect=lambda hwnd: hwnd), \
                patch.object(VisionMonitor, "_is_outside_screen", return_value=False):
            ok, _detail = monitor._refresh_region_from_window()

        self.assertTrue(ok)
        self.assertEqual(monitor.target_window_hwnd, 22)       # tên trùng khít, to nhất
        self.assertEqual(monitor.monitor_region["width"], 1900)

    def test_outside_screen_check(self):
        with patch("ctypes.windll.user32.GetSystemMetrics", side_effect=lambda i: {76: 0, 77: 0, 78: 1920, 79: 1080}[i]):
            self.assertFalse(VisionMonitor._is_outside_screen(0, 23, 1920, 1017))
            self.assertTrue(VisionMonitor._is_outside_screen(-300, 50, 2500, 900))
            self.assertTrue(VisionMonitor._is_outside_screen(100, 600, 800, 700))


if __name__ == "__main__":
    unittest.main()
