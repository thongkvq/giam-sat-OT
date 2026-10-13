"""Thử trọn chuỗi Vision SDH trên màn hình thật, không cần phần mềm SDH.

Mở giao diện (âm thanh giả, log tạm) và một cửa sổ "bản đồ SDH" tự vẽ; cho Vision
chụp vùng đó bằng chế độ OpenCV rồi lần lượt: để bình thường, cho tuyến A đỏ, cho
thêm tuyến B đỏ, cho A phục hồi, cho tất cả phục hồi, cho A đỏ lại. In ra các sự
kiện Vision phát ra ở từng giai đoạn. Cần opencv-python.

Chạy:  python tools/thu_vision_sdh_gia_lap.py
"""
import os
import sys
import tempfile
import time
import tkinter as tk

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)
os.chdir(PROJECT)

import ui_dashboard  # noqa: E402
from scraper import vision_monitor as vm  # noqa: E402

if not vm._CV2_AVAILABLE:
    sys.exit("Thiếu opencv-python: không thử được chế độ OpenCV.")

TMP = tempfile.mkdtemp(prefix="scada_vision_")
ui_dashboard._get_runtime_base_dir = lambda: TMP


class FakeAudio:
    voice_available = False
    siren_active = False

    def __init__(self, *a, **k):
        pass

    def is_muted(self, event_type):
        return False

    def __getattr__(self, name):
        return lambda *a, **k: None


ui_dashboard.AudioAlert = FakeAudio

import scada_local_monitor as app_mod  # noqa: E402

app_mod.Style.load_custom_fonts()
app_mod.ctk.set_appearance_mode("Dark")
app = app_mod.ScadaApp()
app.geometry("1100x720+10+10")
dash = dash_vision = None
dash = app.dashboard
vision = dash._vision
vision._log_dir = TMP

# ── Cửa sổ bản đồ giả ──
MAP_W, MAP_H = 640, 400
LINES = {
    "A": ((60, 70), (560, 300)),
    "B": ((80, 340), (580, 90)),      # cắt chéo qua A
    "C": ((320, 30), (320, 370)),
}
win = tk.Toplevel(app)
win.title("Ban do SDH gia lap")
win.overrideredirect(True)
sw = app.winfo_screenwidth()
win.geometry(f"{MAP_W}x{MAP_H}+{max(0, sw - MAP_W - 20)}+60")
win.attributes("-topmost", True)
canvas = tk.Canvas(win, width=MAP_W, height=MAP_H, bg="#191e28", highlightthickness=0)
canvas.pack()


def draw(red=()):
    canvas.delete("all")
    for name, (p, q) in LINES.items():
        canvas.create_line(*p, *q, fill="#ff0000" if name in red else "#00c800", width=3)
    for p, q in LINES.values():
        for x, y in (p, q):
            canvas.create_rectangle(x - 12, y - 9, x + 12, y + 9, fill="#c8c8c8", outline="")
    canvas.create_text(MAP_W // 2, 14, text="BAN DO SDH (GIA LAP)", fill="#8090a0")


def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.02)


draw()
pump(1.0)
vision.set_poll_interval(2)
vision.set_detection_mode("opencv")
vision.set_freeze_detection_enabled(False)      # bản đồ giả đứng yên, không thử phần treo hình
vision.set_region(canvas.winfo_rooty(), canvas.winfo_rootx(), MAP_W, MAP_H)
vision.start()

seen = 0


def phase(name, red, seconds, expect):
    global seen
    draw(red)
    pump(seconds)
    events = [e for e in reversed(dash._incidents)][seen:]
    seen = len(dash._incidents)
    got = [(e["event_type"], e.get("message", "")[9:40]) for e in events]
    lines = [(tuple(l["seg"]), l["alarmed"]) for l in vision.tracked_lines()]
    ok = "OK " if [g[0] for g in got] == expect else "SAI"
    print(f"{ok} {name:44s} su kien={got}  dang theo doi={len(lines)} tuyen  loi={vision.get_last_error()!r}")


phase("1. Binh thuong 7 giay", "", 7, [])
phase("2. Tuyen A do 14 giay", "A", 14, ["SDH_DOWN"])
phase("3. Them tuyen B do 10 giay (cat cheo A)", "AB", 10, ["SDH_DOWN"])
phase("4. A phuc hoi, B van do 10 giay", "B", 10, [])
phase("5. A do lai 8 giay", "AB", 8, ["SDH_DOWN"])
phase("6. Tat ca phuc hoi 10 giay", "", 10, ["NODE_UP"])
phase("7. A do lai 8 giay", "A", 8, ["SDH_DOWN"])

images = [f for f in os.listdir(TMP) if f.startswith("incident_")]
print("thu muc tam:", TMP)
print("anh su co da luu:", len(images), "| nhan trang thai Vision:", dash.lbl_vision_status.cget("text"))
print("dong trong khung su co:", [(e.get("display_target"), e["status"]) for e in dash._pinned_incidents.values()])
vision.stop()
app.destroy()
