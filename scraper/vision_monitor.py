"""
scraper/vision_monitor.py
=========================
Hybrid Vision Monitor — Giám sát SDH trên bản đồ VNC/MobaXterm.

Hai chế độ phát hiện:
  - "simple"  : Pillow lấy màu trung bình vùng ROI (nhanh, nhẹ CPU)
  - "opencv"  : mss + OpenCV Hough Line (chính xác, nặng hơn)

Thread-safe thumbnail_queue để gửi ảnh preview sang UI thread.
Poll interval mặc định: 5 giây.
"""

import threading
import time
import queue
import os
import sys
from datetime import datetime
from typing import Optional, Callable

_WIN32GUI_AVAILABLE = False
try:
    import win32gui
    _WIN32GUI_AVAILABLE = True
except ImportError:
    pass

# ─── Dependencies ──────────────────────────────────────────────────────────────
_PIL_AVAILABLE = False
try:
    from PIL import Image
    _PIL_AVAILABLE = True
except ImportError:
    pass

_NP_AVAILABLE = False
try:
    import numpy as np
    _NP_AVAILABLE = True
except ImportError:
    pass

_CV2_AVAILABLE = False
try:
    import cv2
    _CV2_AVAILABLE = True
except ImportError:
    pass

_MSS_AVAILABLE = False
try:
    import mss as _mss_mod
    _MSS_AVAILABLE = True
except ImportError:
    pass

# ─── Ngưỡng phát hiện OpenCV ──────────────────────────────────────────────────
_DEFAULT_MIN_LINE_LENGTH = 70
_MAX_LINE_GAP    = 20
# Ti le dai/rong toi thieu de coi la TUYEN (loai vien chu nhat icon node,
# vi vien node gan vuong nen ti le ~1-2, con tuyen thi >= 3).
_MIN_ELONGATION  = 3.0

# ─── Ngưỡng phát hiện Simple (Pillow) ─────────────────────────────────────────
# Pixel trung bình được coi là "đỏ" khi: R > threshold_r, G < threshold_g, B < threshold_b
_DEFAULT_RED_THRESHOLD = 140   # Giá trị R tối thiểu
_DEFAULT_G_MAX         = 110   # Giá trị G tối đa
_DEFAULT_B_MAX         = 110   # Giá trị B tối đa

# ─── Thumbnail size gửi cho UI ────────────────────────────────────────────────
_THUMB_W = 500
_THUMB_H = 310
_DEFAULT_FREEZE_SCAN_THRESHOLD = 6
_MIN_CHANGED_PIXELS = 8
_FREEZE_SAMPLE_STEP = 8

TYPE_SDH_STUCK = "SDH_STUCK"
TYPE_UP = "NODE_UP"


def _log(message: str):
    try:
        print(message)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
        sys.stdout.buffer.write((message + "\n").encode(encoding, errors="backslashreplace"))
        sys.stdout.flush()


def _line_length(coords) -> float:
    """Tính độ dài pixel của một đường HoughLinesP [x1, y1, x2, y2]."""
    x1, y1, x2, y2 = coords
    return ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5


class VisionMonitor:
    """
    Giám sát vùng màn hình chỉ định, phát hiện dấu hiệu SDH Down.
    Thread-safe. Gửi ảnh thumbnail qua queue để UI hiển thị.
    """

    def __init__(
        self,
        on_sdh_event: Optional[Callable] = None,
        detection_mode: str = "opencv",     # "simple" | "opencv"
        poll_interval: int = 5,             # giây
        red_threshold: int = _DEFAULT_RED_THRESHOLD,
        min_line_length: int = _DEFAULT_MIN_LINE_LENGTH,
        freeze_scan_threshold: int = _DEFAULT_FREEZE_SCAN_THRESHOLD,
        recheck_interval_min: int = 180,    # phút — thời gian im lặng trước khi báo lại cùng 1 tuyến
        cluster_cooldown_seconds: int | None = None,
    ):
        self.on_sdh_event   = on_sdh_event
        self.detection_mode = detection_mode
        self.poll_interval  = poll_interval
        self.red_threshold  = red_threshold
        self.min_line_length = min_line_length
        self.freeze_scan_threshold = max(2, int(freeze_scan_threshold))
        # Thời gian (phút) im lặng sau khi báo 1 tuyến đứt, trước khi báo lại nếu vẫn còn.
        self.recheck_interval_min = max(1, int(recheck_interval_min))
        self.freeze_detection_enabled = True
        self.thinness_threshold = 22 # Mặc định cho cáp 10px
        self.cluster_cooldown_seconds = (
            self.recheck_interval_min * 60
            if cluster_cooldown_seconds is None
            else max(0, int(cluster_cooldown_seconds))
        )

        self._thread: Optional[threading.Thread] = None
        self._is_running  = False
        self._stop_event  = threading.Event()

        # Vùng giám sát: dict mss-compatible {top, left, width, height}
        self.monitor_region: Optional[dict] = None
        self.target_window_keyword: str = ""
        self.target_window_title: str = ""
        self.target_window_hwnd: Optional[int] = None

        # Thread-safe queues
        # thumbnail_queue: giữ tối đa 1 ảnh mới nhất (UI lấy ra rồi bỏ)
        self.thumbnail_queue: queue.Queue = queue.Queue(maxsize=1)

        # Trạng thái nội bộ
        self._is_currently_down = False
        self._is_stuck          = False
        self._incident_count    = 0
        self._clear_count       = 0
        self._last_triggered    = 0.0   # epoch time lần báo động gần nhất
        self._previous_sample = None
        self._unchanged_scans = 0
        self._last_error = ""
        self._last_frame_time = 0.0
        # Per-cluster cooldown: {(cx, cy): last_triggered_time}
        # Mỗi cụm có cooldown độc lập, không ảnh hưởng nhau
        self._cluster_cooldowns: dict = {}
        # Các cụm đã được người dùng ACK — im hẳn tới khi tuyến phục hồi (hết đỏ)
        # hoặc tái phát ở vị trí mới. list[(cx, cy)]
        self._acked_clusters: list = []
        self._state_lock = threading.Lock()

        # Log path
        if getattr(sys, 'frozen', False):
            _base = os.path.dirname(sys.executable)
        else:
            _base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self._log_dir = os.path.join(_base, "logs")
        os.makedirs(self._log_dir, exist_ok=True)

    # ──────────────────────────────────────────────────────────────────────────
    #   PUBLIC API
    # ──────────────────────────────────────────────────────────────────────────

    def set_region(self, top: int, left: int, width: int, height: int):
        """Thiết lập vùng màn hình cần giám sát."""
        self.target_window_keyword = ""
        self.target_window_title = ""
        self.target_window_hwnd = None
        self.monitor_region = {
            "top":    top,
            "left":   left,
            "width":  width,
            "height": height,
        }
        _log(f"[Vision] Vùng giám sát: top={top}, left={left}, w={width}, h={height}")

    def set_detection_mode(self, mode: str):
        """Chuyển chế độ phát hiện: 'simple' hoặc 'opencv'."""
        if mode in ("simple", "opencv"):
            self.detection_mode = mode
            _log(f"[Vision] Detection mode: {mode.upper()}")

    def set_poll_interval(self, seconds: int):
        """Đổi tần suất quét (giây)."""
        self.poll_interval = max(2, int(seconds))

    def set_red_threshold(self, value: int):
        """Đổi ngưỡng phát hiện đỏ (Simple mode)."""
        self.red_threshold = max(50, min(255, int(value)))

    def set_min_line_length(self, value: int):
        """Đổi độ dài pixel tối thiểu của đường thẳng (OpenCV mode)."""
        self.min_line_length = max(10, int(value))

    def set_freeze_scan_threshold(self, value: int):
        """Đổi số lượt quét liên tiếp không đổi để coi ROI bị treo."""
        self.freeze_scan_threshold = max(2, int(value))

    def set_recheck_interval_min(self, minutes: int):
        """Đổi thời gian (phút) im lặng trước khi báo lại cùng 1 tuyến đứt."""
        self.recheck_interval_min = max(1, int(minutes))
        self.cluster_cooldown_seconds = self.recheck_interval_min * 60
        print(f"[Vision] Thời gian báo lại sự cố: {self.recheck_interval_min} phút.")

    def set_cluster_cooldown_seconds(self, seconds: int):
        """Đổi cooldown theo giây (API tương thích giao diện GitHub)."""
        self.cluster_cooldown_seconds = max(0, int(seconds))
        self.recheck_interval_min = max(1, self.cluster_cooldown_seconds // 60)

    def ack_all_active(self):
        """
        Xác nhận (ACK) tất cả các cụm sự cố đang hoạt động.
        Sau khi ACK, các cụm này IM HẲN — không báo lại theo timer nữa,
        chỉ báo lại khi tuyến phục hồi (hết đỏ) rồi tái phát, hoặc xuất hiện
        cụm mới ở vị trí khác. Được gọi từ UI khi người dùng nhấn ACK.
        """
        with self._state_lock:
            for key in self._cluster_cooldowns:
                if key not in self._acked_clusters:
                    self._acked_clusters.append(key)
        print(f"[Vision] Đã ACK {len(self._acked_clusters)} cụm — im hẳn tới khi phục hồi/tái phát.")

    def set_freeze_detection_enabled(self, enabled: bool):
        """Bật/tắt tính năng phát hiện ROI đứng hình."""
        was_stuck = self._is_stuck
        self.freeze_detection_enabled = bool(enabled)
        self._unchanged_scans = 0
        self._is_stuck = False
        self._previous_sample = None
        if was_stuck and not self.freeze_detection_enabled:
            self._trigger_recovery_event(
                "Phần mềm SDH / ROI Vision",
                "[Vision] Đã tắt giám sát treo ROI; kết thúc cảnh báo đứng hình",
            )

    def set_cluster_cooldown_seconds(self, seconds: int):
        """Đổi thời gian cooldown cho từng cụm tuyến đứt."""
        self.cluster_cooldown_seconds = max(0, int(seconds))

    def bind_to_window(self, title_keyword: str) -> tuple[bool, str]:
        """Bind ROI to the client area of a window matched by title keyword."""
        keyword = (title_keyword or "").strip()
        if not keyword:
            self.target_window_keyword = ""
            self.target_window_title = ""
            self.target_window_hwnd = None
            return False, "Empty window keyword"
        self.target_window_keyword = keyword
        return self._refresh_region_from_window()

    def clear_window_binding(self):
        """Stop tracking a specific window title."""
        self.target_window_keyword = ""
        self.target_window_title = ""
        self.target_window_hwnd = None

    def list_visible_windows(self) -> list[str]:
        """Return visible desktop window titles that can be used for ROI binding."""
        if not _WIN32GUI_AVAILABLE:
            return []

        titles: list[str] = []
        seen: set[str] = set()

        def _enum_cb(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return
                title = (win32gui.GetWindowText(hwnd) or "").strip()
                if not title or title in seen:
                    return
                rect = win32gui.GetClientRect(hwnd)
                width = max(0, rect[2] - rect[0])
                height = max(0, rect[3] - rect[1])
                if width < 20 or height < 20:
                    return
                seen.add(title)
                titles.append(title)
            except Exception:
                return

        try:
            win32gui.EnumWindows(_enum_cb, None)
        except Exception:
            return []

        titles.sort(key=str.lower)
        return titles

    def start(self):
        """Khởi động thread giám sát."""
        if self._is_running:
            _log("[Vision] Đã đang chạy, bỏ qua lệnh start.")
            return
        if not self.monitor_region:
            self._last_error = "Chưa thiết lập vùng giám sát"
            _log("[Vision] Chưa thiết lập vùng giám sát!")
            return
        if not _MSS_AVAILABLE:
            self._last_error = "Thiếu thư viện mss"
            _log("[Vision] Thiếu thư viện 'mss'. Vui lòng cài: pip install mss")
            return

        self._stop_event.clear()
        self._is_running        = True
        self._is_currently_down = False
        self._incident_count    = 0
        self._clear_count       = 0
        self._last_triggered    = 0.0   # Reset cooldown mỗi lần khởi động lại
        self._cluster_cooldowns = {}    # Reset toàn bộ per-cluster cooldown
        self._last_error        = ""
        self._last_frame_time   = 0.0

        self._previous_sample   = None
        self._unchanged_scans   = 0
        self._is_stuck          = False
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="VisionMonitor"
        )
        self._thread.start()
        _log(f"[Vision] Đã khởi động — mode={self.detection_mode}, poll={self.poll_interval}s")

    def stop(self):
        """Dừng thread giám sát."""
        self._stop_event.set()
        self._is_running = False
        if self._thread and self._thread.is_alive():
            try: self._thread.join(timeout=1.0)
            except: pass
        self._thread = None
        _log("[Vision] Đã dừng giám sát SDH.")

    def is_running(self) -> bool:
        return self._is_running and (self._thread is not None and self._thread.is_alive())

    def get_last_error(self) -> str:
        """Return the latest Vision capture/analysis error for UI diagnostics."""
        return self._last_error

    def get_last_frame_age(self) -> Optional[float]:
        """Return seconds since the latest captured frame, or None if no frame arrived."""
        if not self._last_frame_time:
            return None
        return max(0.0, time.time() - self._last_frame_time)

    def get_latest_thumbnail(self) -> Optional["Image.Image"]:
        """
        Lấy ảnh thumbnail mới nhất (non-blocking).
        Trả về PIL Image hoặc None nếu chưa có.
        """
        try:
            return self.thumbnail_queue.get_nowait()
        except queue.Empty:
            return None

    # ──────────────────────────────────────────────────────────────────────────
    #   INTERNAL — MAIN LOOP
    # ──────────────────────────────────────────────────────────────────────────

    def _run_loop(self):
        """Vòng lặp chính — chụp ảnh và phân tích mỗi poll_interval giây."""
        with _mss_mod.mss() as sct:
            while not self._stop_event.is_set():
                if self.target_window_keyword:
                    self._refresh_region_from_window()
                if self.monitor_region:
                    try:
                        self._analyze_frame(sct)
                        self._last_error = ""
                    except Exception as e:
                        self._last_error = str(e)
                        _log(f"[Vision] Lỗi phân tích frame: {e}")

                # Chờ đến lần tiếp theo (có thể bị interrupt bởi stop_event)
                self._stop_event.wait(self.poll_interval)

    # ──────────────────────────────────────────────────────────────────────────
    #   INTERNAL — ANALYSIS
    # ──────────────────────────────────────────────────────────────────────────

    def _analyze_frame(self, sct):
        """Chụp ảnh và phân tích theo chế độ được chọn."""
        # 1. Chụp vùng màn hình
        screenshot = sct.grab(self.monitor_region)
        self._last_frame_time = time.time()
        self._track_roi_freeze(screenshot)

        # 2. Convert sang PIL Image (luôn cần cho thumbnail)
        if _PIL_AVAILABLE:
            pil_img = Image.frombytes(
                "RGB",
                (screenshot.width, screenshot.height),
                screenshot.rgb
            )
            # Gửi thumbnail cho UI (discard ảnh cũ nếu queue đầy)
            try:
                # Không bắt buộc dùng LANCZOS, dùng default cho an toàn
                if hasattr(Image, 'Resampling'):
                    thumb = pil_img.resize((_THUMB_W, _THUMB_H), Image.Resampling.LANCZOS)
                else:
                    thumb = pil_img.resize((_THUMB_W, _THUMB_H))
                
                # Bỏ ảnh cũ nếu còn
                while not self.thumbnail_queue.empty():
                    try:
                        self.thumbnail_queue.get_nowait()
                    except queue.Empty:
                        break
                
                # Cho ảnh mới vào
                self.thumbnail_queue.put_nowait(thumb)
            except Exception as e:
                _log(f"[Vision] Lỗi thumbnail: {e}")
        else:
            pil_img = None

        # 3. Phân tích — trả về list[(cx, cy)] cho từng cụm phát hiện
        if self.detection_mode == "simple" and _PIL_AVAILABLE and _NP_AVAILABLE and pil_img:
            clusters = self._analyze_simple(pil_img)
        elif self.detection_mode == "opencv" and _CV2_AVAILABLE:
            clusters = self._analyze_opencv(screenshot)
        elif _PIL_AVAILABLE and _NP_AVAILABLE and pil_img:
            # Fallback về simple nếu opencv chưa có
            clusters = self._analyze_simple(pil_img)
        else:
            clusters = []

        # 4. Logic báo động theo từng cụm
        self._process_detection(clusters)

    def _track_roi_freeze(self, screenshot):
        """Detect when the ROI image remains unchanged for too many scans."""
        if not self.freeze_detection_enabled:
            self._unchanged_scans = 0
            self._is_stuck = False
            self._previous_sample = None
            return
        if not _NP_AVAILABLE:
            return

        try:
            img_np = np.array(screenshot)
            sample = img_np[::_FREEZE_SAMPLE_STEP, ::_FREEZE_SAMPLE_STEP, :3].copy()
        except Exception as e:
            _log(f"[Vision] Không thể lấy mẫu ROI freeze: {e}")
            return

        if self._previous_sample is None or self._previous_sample.shape != sample.shape:
            self._previous_sample = sample
            self._unchanged_scans = 0
            self._is_stuck = False
            return

        changed_pixels = int(np.count_nonzero(np.any(sample != self._previous_sample, axis=2)))
        if changed_pixels <= _MIN_CHANGED_PIXELS:
            self._unchanged_scans += 1
            if self._unchanged_scans >= self.freeze_scan_threshold and not self._is_stuck:
                self._is_stuck = True
                self._trigger_stuck_event(self._unchanged_scans)
        else:
            was_stuck = self._is_stuck
            self._unchanged_scans = 0
            self._is_stuck = False
            if was_stuck:
                self._trigger_recovery_event(
                    "Phần mềm SDH / ROI Vision",
                    "[Vision] ROI đã thay đổi trở lại; phần mềm SDH không còn đứng hình",
                )

        self._previous_sample = sample

    def _refresh_region_from_window(self) -> tuple[bool, str]:
        """Refresh the ROI from the tracked window's client rectangle."""
        if not _WIN32GUI_AVAILABLE:
            return False, "win32gui unavailable"
        keyword = (self.target_window_keyword or "").strip().lower()
        if not keyword:
            return False, "No window keyword"

        matches: list[tuple[int, str]] = []

        def _enum_cb(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return
                title = win32gui.GetWindowText(hwnd) or ""
                if title and keyword in title.lower():
                    matches.append((hwnd, title))
            except Exception:
                return

        try:
            win32gui.EnumWindows(_enum_cb, None)
        except Exception as e:
            return False, f"EnumWindows failed: {e}"

        if not matches:
            self.target_window_hwnd = None
            self.target_window_title = ""
            return False, f"No window matched: {self.target_window_keyword}"

        hwnd, title = max(matches, key=lambda item: len(item[1]))
        try:
            left_top = win32gui.ClientToScreen(hwnd, (0, 0))
            rect = win32gui.GetClientRect(hwnd)
            width = max(0, rect[2] - rect[0])
            height = max(0, rect[3] - rect[1])
        except Exception as e:
            return False, f"GetClientRect failed: {e}"

        if width < 20 or height < 20:
            return False, f"Window client area too small: {width}x{height}"

        self.target_window_hwnd = hwnd
        self.target_window_title = title
        self.monitor_region = {
            "top": left_top[1],
            "left": left_top[0],
            "width": width,
            "height": height,
        }
        return True, title

    def _analyze_simple(self, pil_img: "Image.Image") -> list:
        """
        Phát hiện màu đỏ bằng Numpy (tối ưu hiệu năng cực cao).
        Trả về list[(cx, cy)] — Simple mode coi toàn ROI là 1 cụm tại (0, 0).
        """
        try:
            img_arr = np.array(pil_img)
            r = img_arr[:, :, 0].astype(np.int16)
            g = img_arr[:, :, 1].astype(np.int16)
            b = img_arr[:, :, 2].astype(np.int16)

            mask = (r >= self.red_threshold) & (r > g + 15) & (r > b - 40)
            red_pixels = np.sum(mask)
            total_pixels = img_arr.shape[0] * img_arr.shape[1]
            red_ratio = red_pixels / total_pixels if total_pixels > 0 else 0

            is_red = (red_pixels >= 30) and (red_ratio > 0.008)

            if is_red:
                _log(f"[Vision/Simple] ⚠️  RED DETECTED: {red_pixels} px ({red_ratio*100:.2f}%)")

            # Simple mode không xác định được vị trí cụm, dùng (0, 0) làm đại diện
            return [(0, 0)] if is_red else []

        except Exception as e:
            _log(f"[Vision/Simple] Lỗi phân tích Numpy: {e}")
            return []

    def _analyze_opencv(self, screenshot) -> list:
        """
        Phát hiện đường thẳng màu đỏ bằng OpenCV Hough Line.
        Xử lý chặt hơn để tránh false positive.
        """
        try:
            img_np  = np.array(screenshot)
            img_bgr = cv2.cvtColor(img_np, cv2.COLOR_BGRA2BGR)
            hsv     = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)

            # Lọc màu đỏ & hồng — dải HSV mở rộng (bao gồm pink và dark red)
            # Dải 1: đỏ -> cam nhạt/hồng đậm (H: 0-15)
            # Hạ S và V xuống 50 để bắt được đỏ sậm (Dark Red) và đỏ nhạt (Pink)
            # Lọc màu đỏ & hồng — dải HSV tập trung vào đỏ tươi/bão hòa cao
            # Tăng S_min và V_min lên 100 để loại bỏ nhiễu từ các vùng đỏ nhạt hoặc tối
            # Ha S_min/V_min xuong 80 de bat duoc ca duong do MANH (1-2px):
            # pixel vien cua duong manh thuong nhat/toi hon tam duong.
            lower_red_1 = np.array([0,   80, 80])
            upper_red_1 = np.array([12,  255, 255])
            lower_red_2 = np.array([160, 80, 80])
            upper_red_2 = np.array([180, 255, 255])

            mask1 = cv2.inRange(hsv, lower_red_1, upper_red_1)
            mask2 = cv2.inRange(hsv, lower_red_2, upper_red_2)
            mask  = cv2.bitwise_or(mask1, mask2)

            # KHONG dung MORPH_OPEN (co truoc) vi no xoa mat duong do manh 1-2px.
            # Thay bang MORPH_CLOSE (noi doan dut) + dilate (lam day duong manh)
            # de Canny/Hough bat duoc.
            kernel = np.ones((3, 3), np.uint8)
            mask   = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=1)
            mask   = cv2.dilate(mask, kernel, iterations=1)
            
            # Chụp ảnh ROI debug lần đầu nếu chưa có
            debug_path = os.path.join(self._log_dir, "roi_debug_shot.png")
            if not os.path.exists(debug_path):
                cv2.imwrite(debug_path, img_bgr)

            # Chạy dò đường thẳng (HoughLinesP)
            edges = cv2.Canny(mask, 50, 150, apertureSize=3)
            lines = cv2.HoughLinesP(
                edges, 1, np.pi / 180,
                threshold=30,              # Ha xuong 30 de bat duoc tuyen do ngan/manh
                minLineLength=self.min_line_length,
                maxLineGap=_MAX_LINE_GAP,
            )

            if lines is None:
                return []

            # Giữ lại các đường đủ dài
            long_lines = [l for l in lines if _line_length(l[0]) >= self.min_line_length]
            if not long_lines:
                return []

            # Gộp các đường thành các cụm
            blank = np.zeros_like(edges)
            for line in long_lines:
                x1, y1, x2, y2 = line[0]
                cv2.line(blank, (x1, y1), (x2, y2), 255, 10) # Vẽ dày để nối các đoạn gần nhau

            # Noi cac doan cua CUNG MOT tuyen: tuyen la duong thang (hoi cong
            # o 2 dau) nen Hough co the tach thanh vai doan noi tiep. Close vua
            # phai de gop lai thanh 1 contour, khong gop lan 2 tuyen khac nhau.
            merge_kernel = np.ones((15, 15), np.uint8)
            blank = cv2.morphologyEx(blank, cv2.MORPH_CLOSE, merge_kernel, iterations=1)

            contours, _ = cv2.findContours(blank, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            
            valid_contours = []
            for c in contours:
                area = cv2.contourArea(c)
                # Tính toán "độ mảnh" (thinness) của contour
                # Sợi cáp sau khi vẽ dày 10px sẽ có diện tích xấp xỉ: chiều_dài * 10
                # Nếu diện tích quá lớn (> chiều dài * 20), đó là một khối (nút bấm, text box)
                rect = cv2.minAreaRect(c)
                (w_r, h_r) = rect[1]
                max_dim = max(w_r, h_r)
                min_dim = min(w_r, h_r)
                if max_dim <= 0 or area <= 50:
                    continue
                # Loai cac canh/khung cua icon node: duong vien icon cung mau do
                # co the bi Hough bat thanh "tuyen" rieng, nhung chieu dai bbox
                # thuong ngan hon nguong tuyen that.
                if max_dim < self.min_line_length:
                    continue
                # Loai vien chu nhat cua icon node (2 dau tuyen cung mau do):
                # vien node gan vuong, con TUYEN thi thuon dai. Chi giu vat the
                # co ti le dai/rong du lon.
                elongation = (max_dim / min_dim) if min_dim > 0 else 999.0
                if elongation < _MIN_ELONGATION:
                    continue
                if (area / max_dim) < self.thinness_threshold: # Cho phép sai số độ dày
                    valid_contours.append(c)

            # Tính centroid từng cụm để tracking per-cluster
            centroids = []
            for c in valid_contours:
                M = cv2.moments(c)
                if M["m00"] != 0:
                    cx = int(M["m10"] / M["m00"])
                    cy = int(M["m01"] / M["m00"])
                else:
                    bx, by, bw, bh = cv2.boundingRect(c)
                    cx, cy = bx + bw // 2, by + bh // 2
                centroids.append((cx, cy))

            if centroids:
                _log(f"[Vision/OpenCV] Phát hiện {len(centroids)} cụm tuyến đứt tại: {centroids}")
                # Lưu ảnh debug mỗi khi danh sách cụm thay đổi
                if len(centroids) != self._incident_count:
                    debug_img = img_bgr.copy()
                    for c in valid_contours:
                        x, y, w, h = cv2.boundingRect(c)
                        cv2.rectangle(debug_img, (x, y), (x+w, y+h), (0, 0, 255), 3)
                    incident_log = os.path.join(self._log_dir, f"incident_{int(time.time())}.png")
                    cv2.imwrite(incident_log, debug_img)

            return centroids

        except Exception as e:
            _log(f"[Vision/OpenCV] Lỗi phân tích: {e}")
            return []

    # ──────────────────────────────────────────────────────────────────────────
    #   INTERNAL — ALERT LOGIC
    # ──────────────────────────────────────────────────────────────────────────

    def _process_detection(self, clusters: list):
        """
        Xử lý kết quả phát hiện theo từng cụm độc lập.
        clusters: list[(cx, cy)] — centroid của mỗi cụm phát hiện được.
        Mỗi cụm có cooldown riêng, được gỡ khi biến mất, và cụm đã ACK sẽ
        im lặng đến khi phục hồi/tái phát.
        """
        _MATCH_DIST = 100   # px — khoảng cách tối đa để nhận dạng 2 cụm là cùng 1 tuyến

        if clusters:
            self._clear_count = 0
            self._is_currently_down = True
            self._incident_count = len(clusters)
            now = time.time()
            remaining_cooldowns = dict(self._cluster_cooldowns)

            with self._state_lock:
                for (cx, cy) in clusters:
                    # Nếu cụm này đã được ACK → im hẳn, chỉ cập nhật vị trí ACK
                    acked_key = self._match_cluster(cx, cy, self._acked_clusters, _MATCH_DIST)
                    if acked_key is not None:
                        # Cập nhật vị trí cụm ACK để bám theo dao động nhỏ của centroid
                        self._acked_clusters.remove(acked_key)
                        self._acked_clusters.append((cx, cy))
                        # Đồng bộ luôn cooldown key (nếu có) để tránh báo lại
                        cd_key = self._match_cluster(cx, cy, list(self._cluster_cooldowns.keys()), _MATCH_DIST)
                        if cd_key is not None and cd_key != (cx, cy):
                            self._cluster_cooldowns[(cx, cy)] = self._cluster_cooldowns.pop(cd_key)
                        print(f"[Vision] 🔇 Cụm tại ({cx},{cy}) đã ACK — im lặng tới khi phục hồi/tái phát.")
                        continue

                    # Tìm cụm đã biết gần nhất trong snapshot để nhận ra cụm biến mất.
                    matched_key = self._match_cluster(cx, cy, list(remaining_cooldowns.keys()), _MATCH_DIST)

                    if matched_key is None:
                        # ── CỤM MỚI hoàn toàn chưa từng thấy → Báo động ngay ──
                        self._cluster_cooldowns[(cx, cy)] = now
                        print(f"[Vision] ⚠️  Cụm MỚI tại ({cx},{cy}) — Kích hoạt báo động!")
                        self._trigger_down_event(len(clusters))
                    else:
                        last_t = remaining_cooldowns.pop(matched_key)
                        remaining = self.cluster_cooldown_seconds - (now - last_t)
                        if remaining <= 0:
                            # ── Cụm cũ, cooldown ĐÃ HẾT → Báo lại ──
                            del self._cluster_cooldowns[matched_key]
                            self._cluster_cooldowns[(cx, cy)] = now
                            print(f"[Vision] ⚠️  Cụm tại ({cx},{cy}) — Cooldown hết, báo lại!")
                            self._trigger_down_event(len(clusters))
                        else:
                            # ── Cụm cũ, đang trong cooldown → Im lặng, cập nhật vị trí ──
                            del self._cluster_cooldowns[matched_key]
                            self._cluster_cooldowns[(cx, cy)] = last_t
                            print(f"[Vision] ℹ️  Cụm tại ({cx},{cy}) — Cooldown còn {int(max(0, remaining)/60)} phút.")
                for stale_key in remaining_cooldowns:
                    self._cluster_cooldowns.pop(stale_key, None)
                    self._acked_clusters = [
                        key for key in self._acked_clusters if key != stale_key
                    ]
                    _log(f"[Vision] OK: Cluster {stale_key} recovered - cooldown cleared.")
        else:
            # Không thấy đỏ — cần 3 lần liên tiếp sạch mới đánh dấu bình thường
            self._clear_count += 1
            if self._clear_count >= 3 and self._is_currently_down:
                self._is_currently_down = False
                self._incident_count    = 0
                with self._state_lock:
                    self._cluster_cooldowns.clear()  # Tất cả cụm đã phục hồi → xóa cooldown
                    self._acked_clusters.clear()     # Phục hồi → xóa ACK, tái phát sẽ báo lại
                _log("[Vision] OK: SDH line recovered. Alert cleared.")
                self._trigger_recovery_event(
                    "Tuyến Truyền Dẫn (SDH)",
                    "[Vision] Tuyến SDH đã trở lại bình thường",
                )

    @staticmethod
    def _match_cluster(cx: int, cy: int, keys: list, match_dist: float):
        """Tìm key cụm gần nhất trong danh sách keys, trả về None nếu không có cụm nào đủ gần."""
        matched_key = None
        min_dist     = float('inf')
        for key in keys:
            kx, ky = key
            dist = ((cx - kx) ** 2 + (cy - ky) ** 2) ** 0.5
            if dist < match_dist and dist < min_dist:
                min_dist    = dist
                matched_key = key
        return matched_key

    def _trigger_down_event(self, line_count: int = 1):
        """Phát sinh event SDH Down và gọi callback."""
        _log(f"[Vision] ALERT: Detected {line_count} broken line(s) on map!")
        if self.on_sdh_event:
            ev = {
                "time":       datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                "node":       "Tuyến Truyền Dẫn (SDH)",
                "message":    f"[Vision] Phát hiện {line_count} tuyến đứt trên bản đồ VNC",
                "event_type": "SDH_DOWN",
                "severity":   "Critical",
            }
            self.on_sdh_event([ev])

    def _trigger_stuck_event(self, scan_count: int):
        """Emit event when the ROI looks frozen for too many scans."""
        _log(f"[Vision] ROI không thay đổi suốt {scan_count} lượt quét, nghi treo SDH.")
        if self.on_sdh_event:
            ev = {
                "time":       datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                "node":       "Phần mềm SDH / ROI Vision",
                "message":    f"[Vision] ROI không đổi trong {scan_count} lượt quét, nghi phần mềm SDH bị treo",
                "event_type": TYPE_SDH_STUCK,
                "severity":   "Critical",
            }
            self.on_sdh_event([ev])

    def _trigger_recovery_event(self, node: str, message: str):
        """Phát sinh event phục hồi để UI đóng đúng cảnh báo Vision tương ứng."""
        if self.on_sdh_event:
            ev = {
                "time":       datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                "node":       node,
                "message":    message,
                "event_type": TYPE_UP,
                "severity":   "Restored",
            }
            self.on_sdh_event([ev])
