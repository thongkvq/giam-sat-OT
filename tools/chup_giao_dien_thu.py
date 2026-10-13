"""Mở giao diện thật với âm thanh giả và thư mục log tạm, bơm sự cố giả, chụp ảnh cửa sổ."""
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = tempfile.gettempdir()
sys.path.insert(0, PROJECT)
os.chdir(PROJECT)

import ui_dashboard  # noqa: E402

TMP = tempfile.mkdtemp(prefix="scada_gui_")
ui_dashboard._get_runtime_base_dir = lambda: TMP


class FakeAudio:
    """Ghi lại mọi lời gọi, không phát ra tiếng."""

    voice_available = False
    siren_active = False

    def __init__(self, *a, **k):
        self.calls = []

    def is_muted(self, event_type):
        return False

    def __getattr__(self, name):
        def _record(*a, **k):
            self.calls.append((name, a, k))
            return None
        return _record


ui_dashboard.AudioAlert = FakeAudio

import scada_local_monitor as app_mod  # noqa: E402
from PIL import ImageGrab  # noqa: E402

app_mod.Style.load_custom_fonts()
app_mod.ctk.set_appearance_mode("Dark")
app = app_mod.ScadaApp()
app.geometry(os.environ.get("SCADA_GEOM", "1280x820") + "+30+30")
app.attributes("-topmost", True)
dash = app.dashboard


def pump(seconds=0.8):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.02)


def shot(name):
    pump(1.0)
    x, y = app.winfo_rootx(), app.winfo_rooty()
    w, h = app.winfo_width(), app.winfo_height()
    path = os.path.join(OUT, os.environ.get("SCADA_PREFIX", "") + name)
    ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(path)
    print("saved", path, f"{w}x{h}")


def ev(minutes_ago, node, message, etype):
    t = datetime.now() - timedelta(minutes=minutes_ago)
    return {"time": t.strftime("%d/%m/%Y %H:%M:%S"), "node": node, "message": message, "event_type": etype}


few = [
    ev(9, "CORE-SW-01", "Node CORE-SW-01 is Down", "NODE_DOWN"),
    ev(8, "SW-TRAM-05", "Interface GigabitEthernet1/0/5 on Node SW-TRAM-05 is Down", "INTERFACE_DOWN"),
    ev(7, "Tuyến Truyền Dẫn (SDH)", "[Vision] Phát hiện 1 tuyến đứt trên bản đồ VNC", "SDH_DOWN"),
]
many = [ev(6, "CORE-SW-02", "Node CORE-SW-02 is Down", "NODE_DOWN")] + [
    ev(5, f"Bc-SW{i}.spc-scada.com", f"Interface GigabitEthernet1/0/{20 + i} on Node Bc-SW{i}.spc-scada.com is Down", "INTERFACE_DOWN")
    for i in range(1, 12)
]

pump(1.5)
dash._process_events(few)
shot("gui_1_few.png")
dash._process_events(many)
shot("gui_2_many.png")
dash._toggle_vision_controls()
shot("gui_3_many_controls_open.png")
dash._toggle_vision_controls()
dash._process_events([ev(0, "CORE-SW-02", "Node CORE-SW-02 is Up", "NODE_UP")])
shot("gui_4_after_recovery.png")

print("pinned:", len(dash._pinned_incidents), "| cols:", getattr(dash, "_pinned_cols", "?"))
print("audio calls:", [(c[0], c[1][:1] if c[0] in ("notify",) else "") for c in dash._audio.calls][:20])
app.destroy()
