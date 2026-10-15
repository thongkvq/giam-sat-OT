"""Tự kiểm tra bản cài: thư viện, tài nguyên, Edge, giọng đọc.

Chạy:  GIAMSAT_OT_x.y.exe --selfcheck   (hoặc  python scada_local_monitor.py --selfcheck)
Kết quả ghi vào selfcheck.txt cạnh file chạy. Không mở giao diện, không cần mạng.
"""
import ctypes
import os
import sys
import traceback
from datetime import datetime


def _base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _resource_dir():
    return getattr(sys, "_MEIPASS", _base_dir())


def _check_ui():
    import tkinter
    import customtkinter
    import darkdetect  # noqa: F401
    return f"Tk {tkinter.TkVersion}, customtkinter {customtkinter.__version__}"


def _check_images():
    import numpy as np
    import PIL
    from PIL import Image, ImageTk  # noqa: F401
    return f"numpy {np.__version__}, Pillow {PIL.__version__}"


def _check_opencv():
    import cv2
    import numpy as np

    img = np.zeros((120, 200, 3), np.uint8)
    cv2.line(img, (10, 10), (190, 110), (0, 0, 255), 2)
    mask = cv2.inRange(cv2.cvtColor(img, cv2.COLOR_BGR2HSV), (0, 100, 100), (10, 255, 255))
    lines = cv2.HoughLinesP(cv2.Canny(mask, 50, 150), 1, np.pi / 180, 20, minLineLength=40, maxLineGap=20)
    if lines is None:
        raise RuntimeError("OpenCV không tìm ra đường thẳng thử")
    return f"opencv {cv2.__version__}, tìm được {len(lines)} đoạn thẳng thử"


def _check_capture():
    import mss
    import win32gui

    with mss.mss() as sct:
        shot = sct.grab({"top": 0, "left": 0, "width": 8, "height": 8})
    return f"mss {mss.__version__} chụp {shot.width}x{shot.height}, win32gui {bool(win32gui.GetDesktopWindow())}"


def _check_window_capture():
    import tkinter as tk

    from scraper.vision_monitor import capture_window_bgra

    root = tk.Tk()
    try:
        root.title("selfcheck")
        root.geometry("240x140+40+40")
        tk.Frame(root, bg="#ff0000").pack(fill="both", expand=True)
        root.update()
        hwnd = ctypes.windll.user32.GetAncestor(root.winfo_id(), 2)
        shot = capture_window_bgra(hwnd)
    finally:
        root.destroy()
    if shot is None:
        raise RuntimeError("không chụp được nội dung cửa sổ")
    width, height, raw = shot
    blue, green, red = raw[-4], raw[-3], raw[-2]           # điểm ảnh góc dưới phải
    if (width, height) != (240, 140) or red < 200 or green > 60 or blue > 60:
        raise RuntimeError(f"ảnh cửa sổ sai: {width}x{height}, màu cuối ({red},{green},{blue})")
    scale = ctypes.windll.user32.GetDpiForSystem() / 96 * 100
    screens = ctypes.windll.user32.GetSystemMetrics
    return f"chụp đủ cửa sổ thử {width}x{height}; màn hình {screens(0)}x{screens(1)}, tỉ lệ {scale:.0f}%"


def _check_storage():
    import openpyxl
    import cryptography
    from cryptography.fernet import Fernet

    token = Fernet(Fernet.generate_key()).encrypt(b"x")
    return f"openpyxl {openpyxl.__version__}, cryptography {cryptography.__version__} ({len(token)} byte)"


def _check_app_modules():
    import pinned_layout  # noqa: F401
    import security.config_crypto  # noqa: F401
    from alerts.audio_alert import AudioAlert  # noqa: F401
    from filters.event_filter import EventFilter  # noqa: F401
    from scraper.solarwinds_scraper import SolarWindsScraper  # noqa: F401
    from scraper import vision_monitor
    from storage.incident_logger import IncidentLogger  # noqa: F401

    if not vision_monitor._CV2_AVAILABLE:
        raise RuntimeError("Vision không nạp được OpenCV")
    return "các module của ứng dụng nạp đủ, Vision dùng được OpenCV"


def _check_resources():
    res = _resource_dir()
    fonts = [f for f in os.listdir(os.path.join(res, "fonts")) if f.lower().endswith(".ttf")]
    sounds = sorted(os.listdir(os.path.join(res, "assets", "sounds")))
    missing = [n for n in ("node_down.mp3", "interface_down.mp3", "success.mp3", "recovery.mp3") if n not in sounds]
    if missing or not fonts:
        raise RuntimeError(f"thiếu tài nguyên: {missing or 'fonts'}")
    return f"{len(fonts)} font, âm thanh: {', '.join(sounds)}"


def _check_voice():
    import time

    from alerts.voice_alert import VoiceAlert

    voice = VoiceAlert(rate=165, volume=0.0)        # âm lượng 0: đọc thật nhưng không ra loa
    if not voice.enabled:
        raise RuntimeError("không nạp được SAPI (comtypes)")
    try:
        took = []
        for counts in ({"NODE_DOWN": 1}, {"MONITOR_LOST": 1},
                       {"INTERFACE_UP": 1}, {"MONITOR_UP": 1}):
            before, started = voice.spoken, time.time()
            voice.announce_counts(counts)
            while voice.spoken == before and time.time() - started < 15:
                time.sleep(0.05)
            if voice.spoken == before:
                raise RuntimeError(f"không đọc được câu thứ {len(took) + 1}")
            took.append(time.time() - started)
    finally:
        voice.stop()
    if min(took) < 0.4:
        raise RuntimeError(f"có câu bị bỏ qua không đọc (thời gian {took})")
    return f"đọc được {len(took)} câu liên tiếp ({took[0]:.1f}s, {took[1]:.1f}s), giọng {voice.voice_name}"


def _check_browser():
    from playwright._impl._driver import compute_driver_executable
    from playwright.sync_api import sync_playwright

    driver = compute_driver_executable()
    node = driver[0] if isinstance(driver, (tuple, list)) else driver
    if not os.path.exists(str(node)):
        raise RuntimeError(f"thiếu trình điều khiển Playwright: {node}")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page()
            page.goto("about:blank")
            version = browser.version
        finally:
            browser.close()
    return f"Playwright điều khiển được Microsoft Edge {version}"


_CHECKS = (
    ("Giao diện", _check_ui),
    ("Xử lý ảnh", _check_images),
    ("OpenCV (Vision SDH)", _check_opencv),
    ("Chụp màn hình", _check_capture),
    ("Chụp thẳng cửa sổ", _check_window_capture),
    ("Lưu trữ và mã hoá", _check_storage),
    ("Module ứng dụng", _check_app_modules),
    ("Font và âm thanh", _check_resources),
    ("Giọng đọc", _check_voice),
    ("Trình duyệt Edge", _check_browser),
)


def run():
    from app_version import APP_NAME, APP_VERSION

    lines = [
        f"{APP_NAME} {APP_VERSION} - tự kiểm tra lúc {datetime.now():%d/%m/%Y %H:%M:%S}",
        f"Python {sys.version.split()[0]} tại {sys.base_prefix}",
        f"Bản đóng gói: {'có' if getattr(sys, 'frozen', False) else 'không (chạy từ mã nguồn)'}",
        "",
    ]
    failed = 0
    for name, check in _CHECKS:
        try:
            lines.append(f"[ĐẠT] {name}: {check()}")
        except Exception as exc:
            failed += 1
            lines.append(f"[LỖI] {name}: {type(exc).__name__}: {exc}")
            lines.append("      " + traceback.format_exc().strip().replace("\n", "\n      "))
    lines += ["", "KẾT QUẢ: ĐỦ THƯ VIỆN, CHẠY ĐƯỢC" if not failed else f"KẾT QUẢ: CÓ {failed} MỤC LỖI"]

    text = "\n".join(lines) + "\n"
    with open(os.path.join(_base_dir(), "selfcheck.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    try:
        print(text)
    except Exception:
        pass
    return 1 if failed else 0
