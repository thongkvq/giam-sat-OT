"""
alerts/voice_alert.py
=====================
VOICE ALERT ENGINE - Windows SAPI TTS (Offline, không cần internet).
- Sử dụng Microsoft Zira (English) hoặc giọng nào sẵn có trên máy.
- Phát thông báo giọng nói kèm tên node cụ thể.
- Non-blocking: mỗi thông báo chạy trong thread riêng.
- Queue-based: các thông báo không chồng chéo lên nhau.
- Kill Switch: clear_queue() + restart() để dừng ngay lập tức.
"""

import threading
import queue
import time
import os
try:
    import pythoncom
except ImportError:
    pythoncom = None
from typing import Optional

# Cờ kiểm tra pyttsx3 có sẵn không (offline safe)
_TTS_AVAILABLE = False
try:
    import pyttsx3
    _TTS_AVAILABLE = True
except ImportError:
    pass


# Chỉ đọc 2 từ ngắn gọn, không đọc tên node
_MESSAGES = {
    "NODE_DOWN":      "Node Down!",
    "INTERFACE_DOWN": "Interface Down!",
    "SDH_DOWN":       "S D H Down!",
    "NODE_UP":        "Node Up!",
}

# Giọng ưu tiên (theo thứ tự): Hazel (GB) > Zira (US) > first available
_PREFERRED_VOICES = ["Hazel", "Zira"]


class VoiceAlert:
    """
    Hệ thống phát giọng nói cảnh báo sự cố mạng.
    Thread-safe, non-blocking, queue-based.
    Hỗ trợ Kill Switch: clear_queue() + restart().
    """

    def __init__(self, rate: int = 175, volume: float = 1.0, enabled: bool = True):
        """
        rate:    Tốc độ nói (words/min). Mặc định 175 (vừa đủ nghe rõ).
        volume:  Âm lượng TTS (0.0 – 1.0).
        enabled: Bật/tắt giọng nói.
        """
        self.enabled  = enabled and _TTS_AVAILABLE
        self._rate    = rate
        self._volume  = volume
        self._engine  = None
        self._queue   = queue.Queue()
        self._lock    = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None

        if self.enabled:
            self._start_worker()

    # ──────────────────────────────────────────────────────────
    #   PUBLIC API
    # ──────────────────────────────────────────────────────────

    def announce(self, event_type: str, node: str = ""):
        """
        Đọc ngắn gọn theo loại sự kiện để không chồng quá nhiều lời.
        """
        if not self.enabled:
            return

        # Chỉ xử lý các loại sự cố này
        if event_type not in _MESSAGES:
            return

        text = _MESSAGES[event_type]

        # Node down & SDH down: ưu tiên cao → xóa hàng chờ để phát ngay
        if event_type in ("NODE_DOWN", "SDH_DOWN"):
            self.clear_queue()

        self._queue.put(text)

    def set_rate(self, rate: int):
        """Đổi tốc độ đọc (words/min)."""
        self._rate = max(80, min(350, rate))

    def set_volume(self, volume: float):
        """Đổi âm lượng TTS (0.0 – 1.0)."""
        self._volume = max(0.0, min(1.0, volume))

    def set_enabled(self, enabled: bool):
        """Bật/tắt giọng nói."""
        self.enabled = enabled and _TTS_AVAILABLE
        if self.enabled and not self._running:
            self._start_worker()

    def clear_queue(self):
        """
        Xóa toàn bộ thông báo đang xếp hàng chờ.
        Worker thread vẫn tiếp tục chạy — sẵn sàng nhận thông báo mới.
        """
        with self._lock:
            while not self._queue.empty():
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
        print("[VoiceAlert] Queue đã được xóa.")

    def stop(self):
        """Dừng worker thread bằng poison pill."""
        self._running = False
        self._queue.put(None)   # Poison pill → worker thoát vòng lặp

    def restart(self):
        """
        Kill Switch hoàn toàn: dừng worker hiện tại và khởi động worker mới.
        Dùng khi người dùng nhấn ESC/ACK để dừng ngay lập tức.
        An toàn cho UI: Không gây treo giao diện (non-blocking).
        """
        # 1. Xóa hàng chờ
        self.clear_queue()

        # 2. Gửi lệnh dừng cho thread hiện tại
        self._running = False
        self._queue.put(None)

        # 3. Khởi động lại worker mới sau một nhịp nhỏ (để thread cũ kịp nhận poison pill)
        # Không dùng join(timeout=2) trực tiếp trên UI thread để tránh đứng máy
        def _deferred_start():
            if self._thread and self._thread.is_alive():
                self._thread.join(timeout=1.0) # Chờ tối đa 1s trong thread phụ
            
            if self.enabled:
                self._start_worker()
                print("[VoiceAlert] Worker TTS đã được tái tạo.")

        threading.Thread(target=_deferred_start, daemon=True).start()
        print("[VoiceAlert] Đã gửi lệnh Kill Switch cho TTS.")

    @staticmethod
    def is_available() -> bool:
        """Kiểm tra TTS có sẵn trên máy này không."""
        return _TTS_AVAILABLE

    # ──────────────────────────────────────────────────────────
    #   INTERNAL
    # ──────────────────────────────────────────────────────────

    def _start_worker(self):
        """Khởi động background thread xử lý queue TTS."""
        self._running = True
        self._thread  = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="VoiceAlert"
        )
        self._thread.start()

    def _worker_loop(self):
        """Worker: đọc từng item trong queue, phát TTS tuần tự."""
        if pythoncom:
            pythoncom.CoInitialize()
            
        try:
            # Khởi tạo engine trong thread riêng (SAPI yêu cầu COM trên cùng thread)
            try:
                engine = pyttsx3.init()
                self._configure_engine(engine)
            except Exception as e:
                print(f"[VoiceAlert] TTS engine init failed: {e}")
                self._running = False
                return

            while self._running:
                try:
                    text = self._queue.get(timeout=1.0)
                    if text is None:
                        break   # Poison pill → thoát vòng lặp

                    # Cập nhật settings trước mỗi lần đọc
                    try:
                        engine.setProperty('rate',   self._rate)
                        engine.setProperty('volume', self._volume)
                        engine.say(text)
                        engine.runAndWait()
                        print(f"[VoiceAlert] Spoke: '{text}'")
                    except Exception as e:
                        print(f"[VoiceAlert] Speak error: {e}")

                except queue.Empty:
                    continue
                except Exception as e:
                    print(f"[VoiceAlert] Worker error: {e}")

            # Dọn dẹp engine
            try:
                engine.stop()
                del engine
            except Exception:
                pass

        finally:
            if pythoncom:
                pythoncom.CoUninitialize()
            print("[VoiceAlert] Worker thread đã dừng.")

    def _configure_engine(self, engine):
        """Chọn giọng và cấu hình ban đầu."""
        engine.setProperty('rate',   self._rate)
        engine.setProperty('volume', self._volume)

        # Chọn giọng ưu tiên
        voices   = engine.getProperty('voices')
        selected = None
        for pref in _PREFERRED_VOICES:
            for v in voices:
                if pref.lower() in v.name.lower():
                    selected = v
                    break
            if selected:
                break

        if not selected and voices:
            selected = voices[0]    # Fallback: giọng đầu tiên

        if selected:
            engine.setProperty('voice', selected.id)
            print(f"[VoiceAlert] Voice selected: {selected.name}")
        else:
            print("[VoiceAlert] No suitable voice found, using default.")

    @staticmethod
    def _clean_node_name(node: str) -> str:
        """
        Rút gọn tên node thành dạng dễ đọc.
        VD: 'SW-TRAM-ABC_GE1/0/1' → 'SW TRAM ABC'
        """
        if not node:
            return "unknown node"
        name = node.split("_")[0].split("/")[0]
        name = name.replace("-", " ").replace(".", " ")
        return name[:40].strip()
