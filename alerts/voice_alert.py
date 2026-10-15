"""
alerts/voice_alert.py
=====================
VOICE ALERT ENGINE - Windows SAPI TTS (Offline, không cần internet).
- Gọi thẳng SAPI (SpVoice) qua comtypes: mỗi câu đều được đọc thật và chờ đọc xong.
  (Trước đây đi qua pyttsx3: chỉ câu đầu tiên phát ra tiếng, các câu sau bị bỏ qua.)
- Sử dụng giọng Hazel / Zira hoặc giọng nào sẵn có trên máy.
- Non-blocking: worker thread riêng đọc thông báo.
- GỘP THÔNG BÁO: các event trong cùng một lượt được cộng dồn thành MỘT câu
  (không bao giờ có quá một câu đang chờ) → loạt 20 event không còn 20 câu nối nhau.
- Kill Switch: restart() xoá phần đang chờ và cắt ngang câu đang đọc.

Module này import được trên Linux: comtypes là import tuỳ chọn, chỉ được dùng
bên trong worker thread khi thực sự có TTS.
"""

import math
import sys
import threading
import time
from typing import Dict, Optional

# Cờ kiểm tra SAPI có dùng được không (offline safe)
_TTS_AVAILABLE = False
if sys.platform == "win32":
    try:
        import comtypes
        import comtypes.client
        _TTS_AVAILABLE = True
    except Exception:
        pass

# Loại câu đọc cho event PHỤC HỒI (event_type của chúng đều là NODE_UP).
VOICE_NODE_UP = "NODE_UP"
VOICE_INTERFACE_UP = "INTERFACE_UP"
VOICE_SDH_UP = "SDH_UP"
VOICE_SDH_SCREEN_UP = "SDH_SCREEN_UP"

# Thứ tự đọc + câu chữ (một cái, nhiều cái) cho từng loại. Sự cố trước, phục hồi sau.
_PHRASES = (
    ("NODE_DOWN",         "Node down",             "{n} nodes down"),
    ("SDH_DOWN",          "S D H down",            "S D H down"),
    ("SDH_STUCK",         "S D H screen frozen",   "S D H screen frozen"),
    ("INTERFACE_DOWN",    "Interface down",        "{n} interfaces down"),
    ("MONITOR_LOST",      "Monitoring lost",       "Monitoring lost"),
    (VOICE_NODE_UP,       "Node up",               "{n} nodes up"),
    (VOICE_INTERFACE_UP,  "Interface up",          "{n} interfaces up"),
    (VOICE_SDH_UP,        "S D H up",              "S D H up"),
    (VOICE_SDH_SCREEN_UP, "S D H screen restored", "S D H screen restored"),
    ("MONITOR_UP",        "Monitoring restored",   "Monitoring restored"),
)

_SVSF_ASYNC = 1             # SpVoice.Speak: trả về ngay, đọc ở nền
_SVSF_PURGE = 2             # SpVoice.Speak: bỏ hết phần đang đọc / đang chờ


def build_announcement(counts: Dict[str, int]) -> str:
    """
    Dựng MỘT câu thông báo từ {loại: số_lượng}.

    Thứ tự: NODE_DOWN → SDH_DOWN → SDH_STUCK → INTERFACE_DOWN → MONITOR_LOST →
    NODE_UP → INTERFACE_UP → SDH_UP → SDH_SCREEN_UP → MONITOR_UP. Bỏ loại có số
    lượng 0 / không có. Nối bằng ". " và kết thúc bằng ".". Không có gì thì trả "".
    """
    if not counts:
        return ""

    parts = []
    for key, one, many in _PHRASES:
        try:
            n = int(counts.get(key, 0) or 0)
        except (TypeError, ValueError):
            n = 0
        if n > 0:
            parts.append(one if n == 1 else many.format(n=n))

    if not parts:
        return ""
    return ". ".join(parts) + "."


def sapi_rate(words_per_minute: int) -> int:
    """Đổi tốc độ đọc (từ/phút) sang thang -10..10 của SAPI (0 ≈ 157 từ/phút)."""
    try:
        rate = int(round(math.log(max(1, int(words_per_minute)) / 156.63, 1.11)))
    except (TypeError, ValueError):
        rate = 0
    return max(-10, min(10, rate))


# Giọng ưu tiên (theo thứ tự): Hazel (GB) > Zira (US) > first available
_PREFERRED_VOICES = ["Hazel", "Zira"]


class VoiceAlert:
    """
    Hệ thống phát giọng nói cảnh báo sự cố mạng.
    Thread-safe, non-blocking, gộp nhiều event thành một câu.
    Hỗ trợ Kill Switch: restart().
    """

    def __init__(self, rate: int = 175, volume: float = 1.0, enabled: bool = True,
                 start_worker: bool = True):
        """
        rate:         Tốc độ nói (words/min). Mặc định 175.
        volume:       Âm lượng TTS (0.0 – 1.0).
        enabled:      Bật/tắt giọng nói.
        start_worker: False thì KHÔNG tạo luồng worker (dùng cho test).
        """
        self.enabled  = enabled and _TTS_AVAILABLE
        self._rate    = rate
        self._volume  = volume
        self._lock    = threading.Lock()
        self._pending_counts: Dict[str, int] = {}
        self._wake    = threading.Event()
        self._abort   = threading.Event()      # cắt ngang câu đang đọc
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self.voice_name = ""                   # giọng đang dùng (để chẩn đoán)
        self.spoken = 0                        # số câu đã đọc xong

        if self.enabled and start_worker:
            self._start_worker()

    # ──────────────────────────────────────────────────────────
    #   PUBLIC API
    # ──────────────────────────────────────────────────────────

    def announce_counts(self, counts: Dict[str, int]):
        """
        Cộng dồn số lượng event vào hàng chờ rồi đánh thức worker.
        Worker chỉ đọc MỘT câu cho toàn bộ phần đang chờ.
        """
        if not self.enabled or not counts:
            return

        with self._lock:
            for event_type, value in counts.items():
                try:
                    n = int(value)
                except (TypeError, ValueError):
                    continue
                if n > 0:
                    self._pending_counts[event_type] = self._pending_counts.get(event_type, 0) + n

        self._wake.set()

    def announce(self, event_type: str, node: str = ""):
        """Vỏ tương thích: đọc ngắn gọn theo một loại sự kiện."""
        self.announce_counts({event_type: 1})

    def set_rate(self, rate: int):
        """Đổi tốc độ đọc (words/min)."""
        self._rate = max(80, min(350, rate))

    def set_volume(self, volume: float):
        """Đổi âm lượng TTS (0.0 – 1.0)."""
        self._volume = max(0.0, min(1.0, volume))

    def set_enabled(self, enabled: bool):
        """Bật/tắt giọng nói."""
        self.enabled = enabled and _TTS_AVAILABLE
        if self.enabled and not self._worker_alive():
            self._start_worker()

    def clear_queue(self):
        """
        Xóa toàn bộ thông báo đang chờ (kể cả phần đang cộng dồn).
        Worker thread vẫn tiếp tục chạy — sẵn sàng nhận thông báo mới.
        """
        with self._lock:
            self._pending_counts = {}
        self._wake.clear()
        print("[VoiceAlert] Queue đã được xóa.")

    def stop(self):
        """Dừng worker thread."""
        self._running = False
        self._abort.set()
        self._wake.set()

    def restart(self):
        """
        Kill Switch: xoá phần đang chờ và cắt ngang câu đang đọc. Không block.
        Worker vẫn sống để đọc thông báo mới; nếu worker đã chết thì dựng lại.
        """
        self.clear_queue()
        self._abort.set()
        if self.enabled and not self._worker_alive():
            self._start_worker()
        print("[VoiceAlert] Đã gửi lệnh Kill Switch cho TTS.")

    @staticmethod
    def is_available() -> bool:
        """Kiểm tra TTS có sẵn trên máy này không."""
        return _TTS_AVAILABLE

    # ──────────────────────────────────────────────────────────
    #   INTERNAL
    # ──────────────────────────────────────────────────────────

    def _worker_alive(self) -> bool:
        return bool(self._running and self._thread and self._thread.is_alive())

    def _take_pending_text(self) -> str:
        """Lấy + xóa phần đang chờ, trả về câu đã dựng ("" nếu không có gì)."""
        with self._lock:
            counts = self._pending_counts
            self._pending_counts = {}
        return build_announcement(counts)

    def _start_worker(self):
        """Khởi động background thread xử lý hàng chờ TTS."""
        self._running = True
        self._wake.clear()
        self._thread  = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="VoiceAlert"
        )
        self._thread.start()

    def _worker_loop(self):
        """Worker: mỗi lần rảnh thì lấy TOÀN BỘ phần đang chờ và đọc thành một câu."""
        comtypes.CoInitialize()     # SAPI là COM: tạo và dùng trên cùng một luồng
        try:
            try:
                voice = comtypes.client.CreateObject("SAPI.SpVoice")
                self._select_voice(voice)
            except Exception as e:
                print(f"[VoiceAlert] TTS engine init failed: {e}")
                self._running = False
                return

            while self._running:
                self._wake.wait(0.5)
                if not self._running:
                    break
                self._wake.clear()

                text = self._take_pending_text()
                if not text:
                    continue

                try:
                    self._speak(voice, text)
                except Exception as e:
                    print(f"[VoiceAlert] Speak error: {e}")

            try:
                voice.Speak("", _SVSF_ASYNC | _SVSF_PURGE)
            except Exception:
                pass
        finally:
            comtypes.CoUninitialize()
            print("[VoiceAlert] Worker thread đã dừng.")

    def _speak(self, voice, text: str):
        """Đọc một câu và chờ đọc xong; dừng ngay khi có Kill Switch."""
        self._abort.clear()
        voice.Rate = sapi_rate(self._rate)
        voice.Volume = int(round(max(0.0, min(1.0, self._volume)) * 100))
        started = time.time()
        voice.Speak(text, _SVSF_ASYNC)
        while not voice.WaitUntilDone(100):
            if self._abort.is_set() or not self._running:
                voice.Speak("", _SVSF_ASYNC | _SVSF_PURGE)
                print(f"[VoiceAlert] Cut off: '{text}'")
                return
        self.spoken += 1
        print(f"[VoiceAlert] Spoke: '{text}' ({time.time() - started:.1f}s)")

    def _select_voice(self, voice):
        """Chọn giọng ưu tiên; không có thì giữ giọng mặc định của Windows."""
        tokens = voice.GetVoices()
        names = [tokens.Item(i).GetDescription() for i in range(tokens.Count)]
        for pref in _PREFERRED_VOICES:
            for index, name in enumerate(names):
                if pref.lower() in name.lower():
                    voice.Voice = tokens.Item(index)
                    self.voice_name = name
                    print(f"[VoiceAlert] Voice selected: {name}")
                    return
        self.voice_name = names[0] if names else ""
        print(f"[VoiceAlert] Using default voice: {self.voice_name or 'none'}")
