"""Giao diện thật + bộ phát âm thanh THẬT ở âm lượng 0 (không tiếng), log tạm. Ghi lại lệnh âm thanh theo từng bước.

Dùng để nghiệm thu "không nuốt tiếng" (audio engine V5 — nhiều kênh MCI chồng nhau):
- Bước 1/2: mỗi lượt Interface Down phải có ĐÚNG MỘT lệnh ("warning", "INTERFACE_DOWN"),
  kể cả khi lượt trước vừa phát xong — không còn khoảng cách tối thiểu 8 giây.
- Bước 3: lượt vừa có Node Down vừa có Interface Down phải có CẢ ("siren", …) LẪN
  ("warning", "INTERFACE_DOWN") — tiếng cổng chồng lên còi, còi không bị dừng lại.
- Bước 5/8: lượt có phục hồi phải có ("chime", …) kể cả khi còi đang hú.
- Bước 7: bấm TẮT CHUÔNG = lệnh ("stop",): dừng MỌI tiếng và huỷ lịch cảnh báo còn lại.
- Bước 10: hết sự cố ⇒ ("stop_siren",) chỉ tắt kênh còi.
"""
import os, sys, tempfile, time, shutil
from datetime import datetime, timedelta
PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = tempfile.gettempdir()
sys.path.insert(0, PROJECT); os.chdir(PROJECT)
import ui_dashboard
from alerts import audio_alert
TMP = tempfile.mkdtemp(prefix="scada_integ_")
ui_dashboard._get_runtime_base_dir = lambda: TMP
ran, said = [], []
class FakeVoice:
    enabled = True
    def announce_counts(self, counts): said.append(dict(counts))
    def restart(self): pass
    def set_enabled(self, e): pass
    def set_rate(self, r): pass
class QuietAudio(audio_alert.AudioAlert):
    def __init__(self, *a, **k):
        k["voice"] = FakeVoice()
        super().__init__(*a, **k)
        self.set_volume(0.0)
        self.log_file = os.path.join(TMP, "audio.log")
    def _run_command(self, cmd):
        ran.append(cmd); super()._run_command(cmd)
ui_dashboard.AudioAlert = QuietAudio
import scada_local_monitor as app_mod
from PIL import ImageGrab
app_mod.Style.load_custom_fonts(); app_mod.ctk.set_appearance_mode("Dark")
app = app_mod.ScadaApp(); app.geometry("1280x820+30+30"); app.attributes("-topmost", True)
d = app.dashboard
def pump(s=0.7):
    end = time.time() + s
    while time.time() < end: app.update(); time.sleep(0.02)
def ev(node, msg, et, ago=0):
    t = datetime.now() - timedelta(seconds=ago)
    return {"time": t.strftime("%d/%m/%Y %H:%M:%S"), "node": node, "message": msg, "event_type": et}
def step(name):
    pump()
    print(f"{name:46s} lenh={ran[:]}  doc={said[:]}  coi_UI={d._siren_active}  coi_audio={d._audio.siren_active}")
    ran.clear(); said.clear()
pump(1.2); ran.clear(); said.clear()
d._process_events([ev(f"SW-{i}", f"Interface GigabitEthernet1/0/{i} on Node SW-{i} is Down", "INTERFACE_DOWN") for i in range(20)])
step("1. 20 Interface Down cung luc")
d._process_events([ev(f"SW-{i}", f"Interface GigabitEthernet1/0/{i} on Node SW-{i} is Down", "INTERFACE_DOWN") for i in range(20, 30)])
step("2. them 10 Interface Down sau 1 giay")
d._process_events([ev("CORE-A", "Node CORE-A is Down", "NODE_DOWN"), ev("CORE-B", "Node CORE-B is Down", "NODE_DOWN"),
                   ev("SW-99", "Interface GigabitEthernet1/0/9 on Node SW-99 is Down", "INTERFACE_DOWN")])
step("3. 2 Node Down + 1 Interface")
class Row:
    def configure(self, **k): pass
ea = next(e for e in d._incidents if e.get("node") == "CORE-A")
d._ack_event(Row(), ea)
step("4. ACK rieng CORE-A")
d._process_events([ev("CORE-B", "Node CORE-B is Up", "NODE_UP")])
step("5. CORE-B phuc hoi")
d._process_events([ev("CORE-C", "Node CORE-C is Down", "NODE_DOWN")])
step("6. CORE-C Down")
d._kill_all_alerts()
step("7. bam TAT CHUONG (khong ACK)")
d._process_events([ev("SW-5", "Interface GigabitEthernet1/0/5 on Node SW-5 is Up", "NODE_UP")])
step("8. 1 cong phuc hoi, CORE-C van Down")
d._process_events([ev("CORE-D", "Node CORE-D is Down", "NODE_DOWN")])
step("9. CORE-D Down (su co moi)")
d._ack_all()
step("10. XAC NHAN TAT CA")
x, y, w, h = app.winfo_rootx(), app.winfo_rooty(), app.winfo_width(), app.winfo_height()
ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(os.path.join(OUT, "integ_final.png"))
d._audio.stop_worker(); app.destroy()
import threading; print("luong con song:", sorted(t.name for t in threading.enumerate()))
