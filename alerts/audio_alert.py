"""
alerts/audio_alert.py
=====================
AUDIO ENGINE V3 — ĐẢM BẢO PHÁT RA LOA TRÊN MỌI MÁY WINDOWS.
- Absolute Path chuẩn (EXE/IDE).
- Non-blocking playback (winsound SND_ASYNC).
- Thread Safety & Mutex Lock.
- TRI TẦNG FALLBACK: WAV → winsound.Beep → Kernel32.Beep → MessageBeep.
- TÍCH HỢP GIỌNG NÓI: Windows SAPI TTS (offline, không cần internet).
- KILL SWITCH: kill_switch() dừng ngay cả Siren + TTS queue.
"""

import os
import sys
import winsound
import threading
import time
import ctypes
from datetime import datetime
from typing import Optional

from storage.incident_logger import IncidentLogger

# Import VoiceAlert (không crash nếu pyttsx3 chưa cài)
try:
    from alerts.voice_alert import VoiceAlert
    _VOICE_AVAILABLE = True
except ImportError:
    try:
        from voice_alert import VoiceAlert
        _VOICE_AVAILABLE = True
    except ImportError:
        _VOICE_AVAILABLE = False
        VoiceAlert = None

# Định vị thư mục gốc (Path Hardening)
if getattr(sys, 'frozen', False):
    BASE_PATH = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
else:
    BASE_PATH = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Định nghĩa các loại sự cố
TYPE_NODE      = "NODE_DOWN"
TYPE_INTERFACE = "INTERFACE_DOWN"
TYPE_UP        = "NODE_UP"
TYPE_SDH_DOWN  = "SDH_DOWN"
TYPE_SDH_STUCK = "SDH_STUCK"

_EVENT_TYPES = (TYPE_NODE, TYPE_INTERFACE, TYPE_UP, TYPE_SDH_DOWN, TYPE_SDH_STUCK)


class AudioAlert:
    """
    Hệ thống phát âm thanh cảnh báo cho Windows.
    Đảm bảo LUÔN có tiếng dù thiếu file WAV, dù volume thấp.
    Kill Switch: kill_switch() dừng ngay Siren + TTS.
    """

    def __init__(self, sounds_dir: str = "assets/sounds", voice_enabled: bool = True):
        self.sounds_dir = os.path.abspath(sounds_dir if os.path.isabs(sounds_dir) else os.path.join(BASE_PATH, sounds_dir))

        self._siren_active = False
        self._active_critical_alerts = set()
        self._volume       = 1.0
        self._event_volumes = {event_type: 1.0 for event_type in _EVENT_TYPES}
        self._event_muted   = {event_type: False for event_type in _EVENT_TYPES}
        self._lock         = threading.Lock()

        # Log
        self.log_dir  = os.path.join(BASE_PATH, "logs")
        os.makedirs(self.log_dir, exist_ok=True)
        self.log_file = os.path.join(self.log_dir, "audio_diagnostic.log")

        # Map file Âm thanh — ưu tiên MP3 cho các sự cố mới
        self.sound_map = {
            TYPE_NODE:      os.path.abspath(os.path.join(self.sounds_dir, "node_down.mp3")),
            TYPE_SDH_DOWN:  os.path.abspath(os.path.join(self.sounds_dir, "node_down.mp3")),
            TYPE_SDH_STUCK: os.path.abspath(os.path.join(self.sounds_dir, "node_down.mp3")),
            TYPE_INTERFACE: os.path.abspath(os.path.join(self.sounds_dir, "interface_down.mp3")),
            TYPE_UP:        os.path.abspath(os.path.join(self.sounds_dir, "success.mp3")),
        }

        # ── Khởi tạo giọng nói TTS ──
        self._voice: Optional[VoiceAlert] = None
        if voice_enabled and _VOICE_AVAILABLE and VoiceAlert:
            try:
                self._voice = VoiceAlert(rate=165, volume=1.0, enabled=True)
                self._log("VoiceAlert TTS initialized OK.")
            except Exception as e:
                self._log(f"VoiceAlert init failed (sẽ bỏ qua giọng nói): {e}")

        # Kiểm tra khả năng phát beep ngay từ đầu
        self._beep_works = self._test_beep_capability()
        self._log(f"Init complete. BASE_PATH={BASE_PATH}")
        self._log(f"Sounds dir: {self.sounds_dir}")
        self._log(f"Beep capability: {self._beep_works}")
        self._log(f"Voice TTS: {'ON' if self._voice else 'OFF'}")

    # ──────────────────────────────────────────────────────────
    #   PUBLIC API
    # ──────────────────────────────────────────────────────────

    def trigger(self, event_type: str, node: str = "", allow_recovery_sound: bool = True):
        """
        Kích hoạt âm thanh + giọng nói theo loại sự cố.
        node: Tên thiết bị/node bị ảnh hưởng (để giọng nói đọc tên cụ thể).
        """
        muted = self.is_muted(event_type)
        critical_types = (TYPE_NODE, TYPE_SDH_DOWN, TYPE_SDH_STUCK)
        normalized_node = IncidentLogger._sanitize_node(node or event_type).casefold()

        if event_type in critical_types:
            self._active_critical_alerts.add((event_type, normalized_node))

        if event_type == TYPE_UP:
            self._active_critical_alerts = {
                key for key in self._active_critical_alerts if key[1] != normalized_node
            }
            if self._active_critical_alerts or not allow_recovery_sound:
                self._log(
                    f"Recovery for {node} received; recovery sound deferred because "
                    f"{len(self._active_critical_alerts)} engine alert(s) remain or UI reports another active alert."
                )
                return
            # Chỉ cắt còi khi không còn Node/SDH nghiêm trọng nào đang hoạt động.
            self.stop_all_sounds()

        # 1. Phát âm thanh (còi/beep) — SND_ASYNC đảm bảo không block
        if muted:
            self._log(f"Muted event skipped: {event_type}")
        elif event_type in [TYPE_NODE, TYPE_SDH_DOWN, TYPE_SDH_STUCK]:
            self.start_siren(event_type)
        elif event_type == TYPE_INTERFACE:
            self.beep_warning(event_type)
        elif event_type == TYPE_UP:
            self.play_success_chime(event_type)

        # 2. Phát giọng nói thông báo (song song, non-blocking)
        if self._voice and not muted:
            try:
                self._voice.announce(event_type, node)
            except Exception as e:
                self._log(f"Voice announce error: {e}")

    def kill_switch(self):
        """
        KILL SWITCH — Dừng ngay lập tức TẤT CẢ âm thanh và giọng nói.
        Gọi khi người dùng nhấn ESC hoặc ACK.
        Khởi động lại VoiceAlert worker để sẵn sàng cho lần sau.
        """
        self._log("=== KILL SWITCH ACTIVATED ===")

        # 1. Dừng winsound + MCI (Dừng ngay lập tức)
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
            self._stop_mp3("alert_mp3")
            with self._lock:
                self._siren_active = False
            self._active_critical_alerts.clear()
            self._log("Sounds stopped via Kill Switch.")
        except Exception as e:
            self._log(f"Kill switch audio error: {e}")

        # 2. Dừng + Restart VoiceAlert worker
        if self._voice:
            try:
                self._voice.restart()   # clear queue + poison pill + spawn new worker
                self._log("VoiceAlert worker restarted.")
            except Exception as e:
                self._log(f"VoiceAlert restart error: {e}")

    def set_voice_enabled(self, enabled: bool):
        """Bật/tắt thông báo giọng nói."""
        if self._voice:
            self._voice.set_enabled(enabled)
        self._log(f"Voice TTS: {'ON' if enabled else 'OFF'}")

    def set_voice_rate(self, rate: int):
        """Đổi tốc độ đọc giọng nói (80-350 words/min)."""
        if self._voice:
            self._voice.set_rate(rate)

    @property
    def voice_available(self) -> bool:
        """Kiểm tra giọng nói có hoạt động không."""
        return self._voice is not None and self._voice.enabled

    def start_siren(self, event_type: str = TYPE_NODE):
        """Phát còi hú lặp lại (SND_ASYNC | SND_LOOP — không block)."""
        if self.is_muted(event_type):
            self._log(f"Siren muted for event: {event_type}")
            return
        with self._lock:
            if self._siren_active:
                self._log("Siren already playing, skipping start.")
                return
            self._siren_active = True

        # Lấy file âm thanh theo loại sự cố (Cho phép SDH down dùng âm thanh khác Node down sau này)
        file_path = self.sound_map.get(event_type, self.sound_map.get(TYPE_NODE))

        volume = self._effective_volume(event_type)
        if self._play_sound_file(file_path, loop=True, volume=volume):
            self._log(f"Started Siren (Loop): {file_path}")
        else:
            self._log("Siren WAV failed → Starting Fallback Siren Thread.")
            threading.Thread(target=self._fallback_siren, args=(event_type,), daemon=True).start()

    def stop_siren(self):
        """Dừng tất cả âm thanh."""
        self.stop_all_sounds()

    def stop_all_sounds(self):
        """Dừng ngay lập tức mọi âm thanh."""
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
            self._stop_mp3("alert_mp3")
            with self._lock:
                self._siren_active = False
            self._active_critical_alerts.clear()
            self._log("All sounds stopped.")
        except Exception as e:
            self._log(f"Error stopping sounds: {e}")

    def beep_warning(self, event_type: str = TYPE_INTERFACE):
        """Phát cảnh báo Interface Down (3 beep, non-blocking)."""
        if self.is_muted(event_type):
            return
        if self._siren_active:
            return
        threading.Thread(target=self._play_warning_sequence, args=(event_type,), daemon=True).start()

    def play_success_chime(self, event_type: str = TYPE_UP):
        """Phát âm thanh báo thiết bị đã UP."""
        if self.is_muted(event_type):
            return
        file_path = self.sound_map.get(TYPE_UP)
        volume = self._effective_volume(event_type)
        if not self._play_sound_file(file_path, volume=volume):
            threading.Thread(target=self._play_chime_fallback, args=(event_type,), daemon=True).start()

    def set_volume(self, volume: float):
        """Cập nhật âm lượng (0.0 - 1.0)."""
        self._volume = max(0.0, min(1.0, volume))

    def set_event_volume(self, event_type: str, volume: float):
        """Cập nhật âm lượng riêng cho một loại cảnh báo (0.0 - 1.0)."""
        self._event_volumes[event_type] = max(0.0, min(1.0, float(volume)))

    def get_event_volume(self, event_type: str) -> float:
        """Lấy âm lượng riêng của một loại cảnh báo."""
        return self._event_volumes.get(event_type, 1.0)

    def set_event_muted(self, event_type: str, muted: bool):
        """Bật/tắt mute riêng cho một loại cảnh báo."""
        self._event_muted[event_type] = bool(muted)

    def is_muted(self, event_type: str) -> bool:
        """Kiểm tra một loại cảnh báo có đang mute không."""
        return self._event_muted.get(event_type, False)

    def _effective_volume(self, event_type: str) -> float:
        return max(0.0, min(1.0, self._volume * self.get_event_volume(event_type)))

    # ──────────────────────────────────────────────────────────
    #   INTERNAL — CORE PLAYBACK
    # ──────────────────────────────────────────────────────────

    def _play_sound_file(self, file_path: str, loop: bool = False, volume: float = 1.0) -> bool:
        """
        Phát file âm thanh (Hỗ trợ WAV qua winsound và MP3 qua MCI).
        """
        if not file_path:
            return False

        abs_path = os.path.abspath(file_path)
        if not os.path.exists(abs_path):
            self._log(f"File not found: {abs_path}")
            return False

        ext = os.path.splitext(abs_path)[1].lower()
        
        # Nếu là MP3, dùng MCI
        if ext == ".mp3":
            return self._play_mp3(abs_path, loop=loop, volume=volume)
            
        # Nếu là WAV, dùng winsound
        try:
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC
            if loop:
                flags |= winsound.SND_LOOP
            winsound.PlaySound(abs_path, flags)
            return True
        except Exception as e:
            self._log(f"WinSound Play Error: {e}")
            return False

    def _play_mp3(self, file_path: str, loop: bool = False, alias: str = "alert_mp3", volume: float = 1.0) -> bool:
        """Phát MP3 sử dụng Windows MCI SendString (Không cần thư viện ngoài)."""
        try:
            # 1. Close trước nếu đang mở alias này
            ctypes.windll.winmm.mciSendStringW(f"close {alias}", None, 0, 0)
            
            # 2. Open file
            open_cmd = f'open "{file_path}" type mpegvideo alias {alias}'
            res = ctypes.windll.winmm.mciSendStringW(open_cmd, None, 0, 0)
            if res != 0:
                self._log(f"MCI Open Error code {res}")
                return False
                
            # 3. Set volume riêng cho alias MP3 (0-1000 theo MCI)
            mci_volume = max(0, min(1000, int(float(volume) * 1000)))
            ctypes.windll.winmm.mciSendStringW(f"setaudio {alias} volume to {mci_volume}", None, 0, 0)

            # 4. Play
            play_cmd = f"play {alias} from 0"
            if loop:
                play_cmd += " repeat"
            
            ctypes.windll.winmm.mciSendStringW(play_cmd, None, 0, 0)
            self._log(f"MCI Playing MP3: {os.path.basename(file_path)}")
            return True
        except Exception as e:
            self._log(f"MCI Play Exception: {e}")
            return False

    def _stop_mp3(self, alias: str = "alert_mp3"):
        """Dừng phát MP3."""
        try:
            ctypes.windll.winmm.mciSendStringW(f"stop {alias}", None, 0, 0)
            ctypes.windll.winmm.mciSendStringW(f"close {alias}", None, 0, 0)
        except:
            pass

    # ──────────────────────────────────────────────────────────
    #   INTERNAL — FALLBACK SEQUENCES (LUÔN CÓ TIẾNG)
    # ──────────────────────────────────────────────────────────

    def _play_warning_sequence(self, event_type: str = TYPE_INTERFACE):
        """Chuỗi cảnh báo Interface Down — 3 lần beep."""
        file_path = self.sound_map.get(TYPE_INTERFACE)
        volume = self._effective_volume(event_type)
        for _ in range(3):
            if self.is_muted(event_type):
                break
            if not self._play_sound_file(file_path, volume=volume):
                self._make_noise(900, 300, volume=volume)
            time.sleep(0.5)

    def _play_chime_fallback(self, event_type: str = TYPE_UP):
        """Chuỗi 3 tiếng beep nhẹ nhàng báo hiệu thiết bị đã UP (Dịu dàng)."""
        # Sử dụng tần số từ thấp đến cao, thời gian ngắn để tạo cảm giác tinh tế
        volume = self._effective_volume(event_type)
        for freq in [750, 950, 1150]:
            if self.is_muted(event_type):
                break
            self._make_noise(freq, 80, volume=volume)
            time.sleep(0.06)

    def _fallback_siren(self, event_type: str = TYPE_NODE):
        """Vòng lặp còi hú fallback — TRI TẦNG ĐẢM BẢO CÓ TIẾNG."""
        self._log("Fallback siren loop STARTED.")
        while True:
            with self._lock:
                if not self._siren_active:
                    break
            if self.is_muted(event_type):
                break
            self._make_noise(1200, 400, volume=self._effective_volume(event_type))
            time.sleep(0.05)
            with self._lock:
                if not self._siren_active:
                    break
            if self.is_muted(event_type):
                break
            self._make_noise(800, 400, volume=self._effective_volume(event_type))
            time.sleep(0.05)
        self._log("Fallback siren loop ENDED.")

    def _make_noise(self, freq: int, duration: int, volume: Optional[float] = None):
        """
        TRI TẦNG ĐẢM BẢO CÓ TIẾNG:
        1. winsound.Beep (PC speaker / sound card)
        2. ctypes Kernel32.Beep (bypass winsound)
        3. MessageBeep (System Sound — luôn hoạt động)
        """
        effective_volume = self._volume if volume is None else max(0.0, min(1.0, float(volume)))
        adj_duration = max(50, int(duration * effective_volume))

        # Tầng 1: winsound.Beep
        try:
            winsound.Beep(freq, adj_duration)
            return
        except Exception as e:
            self._log(f"winsound.Beep failed: {e}")

        # Tầng 2: ctypes Kernel32 Beep
        try:
            ctypes.windll.kernel32.Beep(freq, adj_duration)
            return
        except Exception as e:
            self._log(f"kernel32.Beep failed: {e}")

        # Tầng 3: MessageBeep (âm thanh hệ thống, LUÔN có tiếng nếu loa bật)
        try:
            ctypes.windll.user32.MessageBeep(0x00000030)  # MB_ICONEXCLAMATION
        except Exception as e:
            self._log(f"MessageBeep failed: {e}")

    # ──────────────────────────────────────────────────────────
    #   DIAGNOSTICS
    # ──────────────────────────────────────────────────────────

    def _test_beep_capability(self) -> bool:
        """Kiểm tra khả năng phát beep khi khởi tạo (50ms, không gây khó chịu)."""
        try:
            winsound.Beep(440, 50)
            return True
        except Exception:
            return False

    def _log(self, message: str):
        """Ghi log chẩn đoán âm thanh."""
        now       = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_entry = f"[{now}] {message}\n"
        print(f"[AUDIO] {message}")
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(log_entry)
        except Exception:
            pass

    def check_system_mute(self) -> bool:
        """Kiểm tra trạng thái Mute của hệ thống Windows."""
        try:
            self._log("Checking system mute status...")
            winsound.Beep(440, 50)
            self._log("System NOT muted (beep succeeded).")
            return False
        except Exception:
            self._log("System may be MUTED (beep failed).")
            return True
