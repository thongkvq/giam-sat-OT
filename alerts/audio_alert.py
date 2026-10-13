"""
alerts/audio_alert.py
=====================
AUDIO ENGINE V4 — MỘT LUỒNG PHÁT DUY NHẤT + CÒI THEO ĐÚNG SỰ CỐ ĐANG TỒN TẠI.

Nguyên tắc:
- Import được trên Linux: `winsound` là import tuỳ chọn, mọi API Windows
  (`winsound`, `ctypes.windll`) nằm gọn trong `_WindowsAudioBackend` và chỉ
  được gọi bên trong backend lúc phát.
- MỘT luồng duy nhất tên `AudioPlayer` thực thi mọi lời gọi backend. Nhờ đó
  lệnh `stop`/`close` (MCI) luôn chạy trên đúng luồng đã mở file (hết lỗi 263).
- Các hàm public chỉ đẩy lệnh vào `self._cmd_queue`; không tự phát gì.
- Giao diện là nơi DUY NHẤT biết sự cố nào còn tồn tại: `notify()` / `sync_active()`.
- Gộp theo lượt: loạt event chỉ tạo MỘT chuỗi beep và MỘT câu đọc giọng nói.
- KILL SWITCH: kill_switch() dừng ngay còi + TTS và ghi nhớ các sự cố đã tắt tiếng.
"""

import os
import sys
import queue
import threading
import time
import ctypes
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

from filters.event_filter import normalize_node_key

# ── Import tuỳ chọn: chỉ Windows mới có ──
try:
    import winsound
except ImportError:
    winsound = None

# ── Import VoiceAlert (không crash nếu pyttsx3 chưa cài) ──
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

# Loại nghiêm trọng → còi hú lặp
_CRITICAL_TYPES = (TYPE_NODE, TYPE_SDH_DOWN, TYPE_SDH_STUCK)

# Loại còi ưu tiên cao nhất đứng trước
_SIREN_PRIORITY = (TYPE_NODE, TYPE_SDH_DOWN, TYPE_SDH_STUCK)

# Tên file âm thanh theo loại sự cố (thử lần lượt, mỗi tên thử .mp3 rồi .wav)
_SOUND_NAMES = {
    TYPE_NODE:      ("node_down",),
    TYPE_SDH_DOWN:  ("sdh_down", "node_down"),
    TYPE_SDH_STUCK: ("sdh_stuck", "sdh_down", "node_down"),
    TYPE_INTERFACE: ("interface_down",),
    TYPE_UP:        ("success",),
}


def _key_type(key) -> str:
    """Lấy event_type từ khoá (event_type, node_key); chấp nhận cả khoá trần."""
    if isinstance(key, (tuple, list)) and key:
        return key[0]
    return key


class _WindowsAudioBackend:
    """
    NƠI DUY NHẤT chứa lời gọi Windows (winsound + ctypes.windll / MCI).
    Mọi hàm ở đây được gọi từ luồng `AudioPlayer` — nhờ vậy MCI `stop`/`close`
    luôn cùng luồng với `open`, không còn mã lỗi 263.
    """

    def __init__(self, log=None):
        self._log = log if log is not None else (lambda message: None)
        self.alias = "alert_mp3"

    # ── File (MP3 qua MCI, WAV qua winsound) ──
    def play_file(self, path: str, loop: bool = False, volume: float = 1.0) -> bool:
        if not path:
            return False
        abs_path = os.path.abspath(path)
        if not os.path.exists(abs_path):
            self._log(f"File not found: {abs_path}")
            return False

        if os.path.splitext(abs_path)[1].lower() == ".mp3":
            return self._play_mp3(abs_path, loop=loop, volume=volume)

        if winsound is None:
            self._log("winsound unavailable (non-Windows) → cannot play WAV.")
            return False
        try:
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC
            if loop:
                flags |= winsound.SND_LOOP
            winsound.PlaySound(abs_path, flags)
            return True
        except Exception as e:
            self._log(f"WinSound Play Error: {e}")
            return False

    def stop_file(self):
        """Dừng mọi file đang phát (WAV purge + MCI stop/close)."""
        if winsound is not None:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception as e:
                self._log(f"WinSound purge error: {e}")
        self._stop_mp3()

    def beep(self, freq: int, ms: int):
        """Beep tần số/độ dài (đã điều chỉnh theo âm lượng). TRI TẦNG FALLBACK."""
        # Tầng 1: winsound.Beep
        try:
            if winsound is not None:
                winsound.Beep(int(freq), int(ms))
                return
        except Exception as e:
            self._log(f"winsound.Beep failed: {e}")

        # Tầng 2: ctypes Kernel32 Beep
        try:
            ctypes.windll.kernel32.Beep(int(freq), int(ms))
            return
        except Exception as e:
            self._log(f"kernel32.Beep failed: {e}")

        # Tầng 3: MessageBeep (âm thanh hệ thống, LUÔN có tiếng nếu loa bật)
        try:
            ctypes.windll.user32.MessageBeep(0x00000030)  # MB_ICONEXCLAMATION
        except Exception as e:
            self._log(f"MessageBeep failed: {e}")

    def purge(self):
        """Xả mọi âm thanh đang chờ của winsound."""
        if winsound is None:
            return
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception as e:
            self._log(f"WinSound purge error: {e}")

    # ── MCI (MP3) ──
    def _play_mp3(self, file_path: str, loop: bool = False, volume: float = 1.0) -> bool:
        try:
            # 1. Close trước nếu đang mở alias này
            ctypes.windll.winmm.mciSendStringW(f"close {self.alias}", None, 0, 0)

            # 2. Open file
            open_cmd = f'open "{file_path}" type mpegvideo alias {self.alias}'
            res = ctypes.windll.winmm.mciSendStringW(open_cmd, None, 0, 0)
            if res != 0:
                self._log(f"MCI Open Error code {res}")
                return False

            # 3. Set volume riêng cho alias MP3 (0-1000 theo MCI)
            mci_volume = max(0, min(1000, int(float(volume) * 1000)))
            ctypes.windll.winmm.mciSendStringW(f"setaudio {self.alias} volume to {mci_volume}", None, 0, 0)

            # 4. Play
            play_cmd = f"play {self.alias} from 0"
            if loop:
                play_cmd += " repeat"

            ctypes.windll.winmm.mciSendStringW(play_cmd, None, 0, 0)
            self._log(f"MCI Playing MP3: {os.path.basename(file_path)}")
            return True
        except Exception as e:
            self._log(f"MCI Play Exception: {e}")
            return False

    def _stop_mp3(self):
        try:
            ctypes.windll.winmm.mciSendStringW(f"stop {self.alias}", None, 0, 0)
            ctypes.windll.winmm.mciSendStringW(f"close {self.alias}", None, 0, 0)
        except Exception:
            pass


class AudioAlert:
    """
    Hệ thống phát âm thanh cảnh báo (Windows).

    - Mọi lời gọi backend chạy trên MỘT luồng `AudioPlayer`.
    - Các hàm public chỉ đẩy lệnh vào hàng đợi; không phát trực tiếp.
    - Trạng thái còi do `notify()` / `sync_active()` quyết định (giao diện cấp
      danh sách sự cố còn tồn tại).
    """

    _WARNING_MIN_GAP = 8.0
    _CHIME_MIN_GAP   = 3.0

    def __init__(self, sounds_dir: str = "assets/sounds", voice_enabled: bool = True,
                 backend=None, voice=None, start_worker: bool = True):
        self.sounds_dir = os.path.abspath(
            sounds_dir if os.path.isabs(sounds_dir) else os.path.join(BASE_PATH, sounds_dir)
        )

        # ── Log ──
        self.log_dir  = os.path.join(BASE_PATH, "logs")
        os.makedirs(self.log_dir, exist_ok=True)
        self.log_file = os.path.join(self.log_dir, "audio_diagnostic.log")

        # ── Trạng thái ──
        self._lock            = threading.Lock()
        self._volume          = 1.0
        self._event_volumes   = {event_type: 1.0 for event_type in _EVENT_TYPES}
        self._event_muted     = {event_type: False for event_type in _EVENT_TYPES}

        self._active: set     = set()      # sự cố nghiêm trọng đang tồn tại (do giao diện cấp)
        self._silenced: set   = set()      # khoá đã bị kill_switch tắt tiếng
        self._siren_type: Optional[str] = None
        self._siren_active    = False

        self._legacy_active: set = set()   # dùng cho trigger() tương thích
        self._clock           = time.monotonic
        self._last_warning    = float("-inf")
        self._last_chime      = float("-inf")

        # ── Backend (mọi API Windows nằm trong đây) ──
        self._backend = backend if backend is not None else _WindowsAudioBackend(log=self._log)
        self._warning_gap = 0.5
        self._fallback_gap = 0.05
        self._worker_poll = 0.5

        # ── Hàng đợi lệnh: chỉ luồng AudioPlayer thực thi ──
        self._cmd_queue: "queue.Queue" = queue.Queue()
        self._running = False
        self._player_thread: Optional[threading.Thread] = None
        if start_worker:
            self._start_worker()

        # ── Map file âm thanh (tương thích cũ) ──
        self.sound_map = {event_type: self._sound_for(event_type) for event_type in _EVENT_TYPES}

        # ── Giọng nói TTS ──
        self._voice = voice
        if self._voice is None and voice_enabled and _VOICE_AVAILABLE and VoiceAlert:
            try:
                self._voice = VoiceAlert(rate=165, volume=1.0, enabled=True, start_worker=start_worker)
                self._log("VoiceAlert TTS initialized OK.")
            except Exception as e:
                self._log(f"VoiceAlert init failed (sẽ bỏ qua giọng nói): {e}")

        self._log(f"Init complete. BASE_PATH={BASE_PATH}")
        self._log(f"Sounds dir: {self.sounds_dir}")
        self._log(f"Voice TTS: {'ON' if self._voice else 'OFF'}")

    # ──────────────────────────────────────────────────────────
    #   LUỒNG PHÁT DUY NHẤT
    # ──────────────────────────────────────────────────────────

    def _start_worker(self):
        self._running = True
        self._player_thread = threading.Thread(
            target=self._worker_loop, daemon=True, name="AudioPlayer"
        )
        self._player_thread.start()

    def _worker_loop(self):
        """Thực thi tuần tự mọi lệnh — chỉ luồng này chạm vào backend."""
        self._log("AudioPlayer worker started.")
        while self._running:
            try:
                cmd = self._cmd_queue.get(timeout=self._worker_poll)
            except queue.Empty:
                continue
            try:
                self._run_command(cmd)
            except Exception as e:
                self._log(f"Command error {cmd}: {e}")
        self._log("AudioPlayer worker stopped.")

    def stop_worker(self):
        """Dừng luồng phát (dùng khi thoát ứng dụng)."""
        self._running = False
        self._cmd_queue.put(("stop",))

    def pending_commands(self) -> List[tuple]:
        """Lấy (và xoá) toàn bộ lệnh đang chờ — dùng cho test với start_worker=False."""
        cmds = []
        while True:
            try:
                cmds.append(self._cmd_queue.get_nowait())
            except queue.Empty:
                break
        return cmds

    def _next_command(self, timeout: float) -> Optional[tuple]:
        """Chờ một lệnh mới trong `timeout` giây; None nếu hết giờ (ngắt được)."""
        try:
            return self._cmd_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def _run_command(self, cmd):
        """Thực thi một lệnh bằng backend (chạy trên luồng AudioPlayer)."""
        if not cmd:
            return
        kind = cmd[0]
        event_type = cmd[1] if len(cmd) > 1 else ""

        if kind == "siren":
            self._run_siren(event_type)
        elif kind == "warning":
            self._run_warning(event_type)
        elif kind == "chime":
            self._run_chime(event_type)
        elif kind == "stop":
            self._backend.stop_file()
            self._backend.purge()
            with self._lock:
                self._siren_active = False

    # ── Còi hú (loop) ──
    def _run_siren(self, event_type: str):
        self._stop_playback()
        path = self._sound_for(event_type)
        volume = self._effective_volume(event_type)
        if self._backend.play_file(path, loop=True, volume=volume):
            with self._lock:
                self._siren_active = True
            self._log(f"Started Siren (Loop): {path}")
            return

        self._log("Siren file failed → fallback beep siren.")
        with self._lock:
            self._siren_active = True
        # Hú dự phòng xen kẽ 1200/800 Hz cho tới khi có lệnh mới.
        while True:
            for freq in (1200, 800):
                self._backend.beep(freq, self._beep_ms(400, volume))
                nxt = self._next_command(self._fallback_gap)
                if nxt is not None:
                    self._run_command(nxt)
                    return

    # ── Cảnh báo Interface Down: 3 tiếng ──
    def _run_warning(self, event_type: str = TYPE_INTERFACE):
        path = self._sound_for(TYPE_INTERFACE)
        volume = self._effective_volume(event_type)
        for index in range(3):
            nxt = self._next_command(0)
            if nxt is not None:
                self._log("Warning sequence aborted by new command.")
                self._run_command(nxt)
                return

            if not self._backend.play_file(path, loop=False, volume=volume):
                self._backend.beep(900, self._beep_ms(300, volume))

            if index < 2:
                nxt = self._next_command(self._warning_gap)
                if nxt is not None:
                    self._log("Warning sequence aborted by new command.")
                    self._run_command(nxt)
                    return

    # ── Báo phục hồi ──
    def _run_chime(self, event_type: str = TYPE_UP):
        path = self._sound_for(TYPE_UP)
        volume = self._effective_volume(event_type)
        if self._backend.play_file(path, loop=False, volume=volume):
            return
        for freq in (750, 950, 1150):
            self._backend.beep(freq, self._beep_ms(80, volume))
            nxt = self._next_command(0.06)
            if nxt is not None:
                self._run_command(nxt)
                return

    def _stop_playback(self):
        self._backend.stop_file()
        self._backend.purge()

    def _beep_ms(self, duration: int, volume: float) -> int:
        """Điều chỉnh độ dài beep theo âm lượng hiệu dụng (tối thiểu 50ms)."""
        return max(50, int(duration * max(0.0, min(1.0, float(volume)))))

    # ──────────────────────────────────────────────────────────
    #   FILE ÂM THANH
    # ──────────────────────────────────────────────────────────

    def _sound_for(self, event_type: str) -> Optional[str]:
        """Tìm file âm thanh cho loại sự cố; None nếu không có file nào."""
        names = _SOUND_NAMES.get(event_type) or _SOUND_NAMES[TYPE_NODE]
        for name in names:
            for ext in (".mp3", ".wav"):
                candidate = os.path.abspath(os.path.join(self.sounds_dir, name + ext))
                if os.path.exists(candidate):
                    return candidate
        return None

    # ──────────────────────────────────────────────────────────
    #   CHÍNH SÁCH PHÁT (gọi được từ mọi luồng)
    # ──────────────────────────────────────────────────────────

    def notify(self, events: Iterable[Tuple[str, str]], active: Iterable):
        """
        Một lượt event mới + danh sách sự cố nghiêm trọng CÒN TỒN TẠI sau lượt này.

        events: list (event_type, node) hoặc (event_type, node, loại_câu_đọc) theo thứ
                tự thời gian. Phần tử thứ ba cho giọng nói biết phục hồi CỦA CÁI GÌ
                (NODE_UP / INTERFACE_UP / SDH_UP / SDH_SCREEN_UP); thiếu thì đọc theo event_type.
        active: iterable khoá (event_type, node_key) còn tồn tại và chưa xác nhận.
        """
        events = list(events or ())
        commands = []

        with self._lock:
            self._active = set(active or ())
            self._silenced &= self._active

            # Còi theo đúng sự cố đang tồn tại
            commands.extend(self._siren_commands_locked())

            # Đếm event của lượt này (bỏ loại bị mute)
            counts: Dict[str, int] = {}
            voice_counts: Dict[str, int] = {}
            for item in events:
                event_type = item[0]
                if self.is_muted(event_type):
                    continue
                counts[event_type] = counts.get(event_type, 0) + 1
                voice_key = (item[2] if len(item) > 2 else "") or event_type
                voice_counts[voice_key] = voice_counts.get(voice_key, 0) + 1

            now = self._clock()

            # Interface Down: đúng MỘT chuỗi 3 tiếng cho cả lượt (khi còi không hú)
            if (counts.get(TYPE_INTERFACE) and self._siren_type is None
                    and (now - self._last_warning) >= self._WARNING_MIN_GAP):
                commands.append(("warning", TYPE_INTERFACE))
                self._last_warning = now

            # Phục hồi: đúng MỘT tiếng báo khi còi KHÔNG hú sau khi đã áp dụng quy
            # tắc còi (sự cố cũ đã tắt tiếng hoặc bị mute không chặn tiếng phục hồi).
            if (counts.get(TYPE_UP) and self._siren_type is None
                    and (now - self._last_chime) >= self._CHIME_MIN_GAP):
                commands.append(("chime", TYPE_UP))
                self._last_chime = now

        for cmd in commands:
            self._cmd_queue.put(cmd)

        if commands:
            self._log(f"notify: events={len(events)} active={len(self._active)} → {commands}")

        self._announce_counts(voice_counts)

    def sync_active(self, active: Iterable):
        """Chỉ đồng bộ trạng thái còi (xác nhận / xoá / phục hồi không có event mới)."""
        with self._lock:
            self._active = set(active or ())
            self._silenced &= self._active
            commands = self._siren_commands_locked()

        for cmd in commands:
            self._cmd_queue.put(cmd)
        if commands:
            self._log(f"sync_active: active={len(self._active)} → {commands}")

    @property
    def siren_active(self) -> bool:
        """True khi còi đang hú (sự thật lấy từ `_siren_type`, không phải bản sao trạng thái)."""
        return self._siren_type is not None

    def adopt_silenced(self, active: Iterable):
        """
        Nạp lại sự cố CŨ khi mở ứng dụng (đọc từ file log) mà KHÔNG hú còi.

        Ghi nhớ `active` là tập sự cố hiện có và coi như đã tắt tiếng; không đưa
        lệnh nào vào hàng đợi. Chỉ sự cố nghiêm trọng MỚI mới làm còi kêu lại.
        """
        with self._lock:
            self._active = set(active or ())
            self._silenced = set(self._active)
            self._siren_type = None
            self._siren_active = False
        self._log(f"adopt_silenced: nạp {len(self._active)} sự cố cũ ở trạng thái tắt tiếng.")

    def kill_switch(self):
        """
        KILL SWITCH — dừng ngay còi + TTS.
        Các sự cố đang tồn tại bị tắt tiếng; chỉ sự cố nghiêm trọng MỚI mới hú lại.
        """
        self._log("=== KILL SWITCH ACTIVATED ===")
        with self._lock:
            self._cmd_queue.put(("stop",))
            self._silenced = set(self._active)
            self._siren_type = None
            self._siren_active = False

        if self._voice:
            try:
                self._voice.restart()   # clear queue + worker mới
                self._log("VoiceAlert worker restarted.")
            except Exception as e:
                self._log(f"VoiceAlert restart error: {e}")

    def set_event_muted(self, event_type: str, muted: bool):
        """Bật/tắt mute riêng cho một loại cảnh báo rồi áp dụng lại quy tắc còi."""
        with self._lock:
            self._event_muted[event_type] = bool(muted)
            commands = self._siren_commands_locked()
        for cmd in commands:
            self._cmd_queue.put(cmd)

    def is_muted(self, event_type: str) -> bool:
        """Kiểm tra một loại cảnh báo có đang mute không."""
        return self._event_muted.get(event_type, False)

    def _siren_commands_locked(self) -> List[tuple]:
        """Tính lệnh còi cần thiết so với `self._siren_type` hiện tại."""
        audible = {
            key for key in self._active
            if key not in self._silenced and not self.is_muted(_key_type(key))
        }
        desired = None
        for event_type in _SIREN_PRIORITY:
            if any(_key_type(key) == event_type for key in audible):
                desired = event_type
                break

        if desired == self._siren_type:
            return []

        self._siren_type = desired
        self._siren_active = desired is not None
        return [("siren", desired)] if desired else [("stop",)]

    def _announce_counts(self, counts: Dict[str, int]):
        """Đọc giọng nói ĐÚNG MỘT LẦN cho cả lượt."""
        if not counts or not self._voice:
            return
        try:
            self._voice.announce_counts(dict(counts))
        except Exception as e:
            self._log(f"Voice announce error: {e}")

    # ──────────────────────────────────────────────────────────
    #   PUBLIC API
    # ──────────────────────────────────────────────────────────

    def trigger(self, event_type: str, node: str = "", allow_recovery_sound: bool = True):
        """
        API tương thích cho mã cũ (giao diện). Tự duy trì tập sự cố nghiêm trọng
        trong `_legacy_active` rồi chuyển sang `notify()`.
        """
        normalized_node = normalize_node_key(node or event_type)

        if event_type == TYPE_UP:
            self._legacy_active = {
                key for key in self._legacy_active if key[1] != normalized_node
            }
            if not allow_recovery_sound:
                # Giao diện báo còn sự cố khác: chỉ đọc giọng nói, không đụng còi.
                if not self.is_muted(event_type):
                    self._announce_counts({event_type: 1})
                return
        elif event_type in _CRITICAL_TYPES:
            self._legacy_active.add((event_type, normalized_node))

        self.notify([(event_type, node)], set(self._legacy_active))

    def start_siren(self, event_type: str = TYPE_NODE):
        """Phát còi hú lặp lại (tôn trọng mute)."""
        if self.is_muted(event_type):
            self._log(f"Siren muted for event: {event_type}")
            return
        with self._lock:
            self._siren_type = event_type
            self._siren_active = True
        self._cmd_queue.put(("siren", event_type))

    def stop_siren(self):
        """Dừng tất cả âm thanh."""
        self.stop_all_sounds()

    def stop_all_sounds(self):
        """Dừng ngay mọi âm thanh (không tắt tiếng lâu dài)."""
        self._cmd_queue.put(("stop",))
        with self._lock:
            self._siren_type = None
            self._siren_active = False
        self._log("All sounds stopped.")

    def beep_warning(self, event_type: str = TYPE_INTERFACE):
        """Phát cảnh báo Interface Down (3 tiếng)."""
        if self.is_muted(event_type):
            return
        self._cmd_queue.put(("warning", event_type))

    def play_success_chime(self, event_type: str = TYPE_UP):
        """Phát âm thanh báo thiết bị đã UP."""
        if self.is_muted(event_type):
            return
        self._cmd_queue.put(("chime", event_type))

    def set_volume(self, volume: float):
        """Cập nhật âm lượng (0.0 - 1.0)."""
        self._volume = max(0.0, min(1.0, volume))

    def get_volume(self) -> float:
        return self._volume

    def set_event_volume(self, event_type: str, volume: float):
        """Cập nhật âm lượng riêng cho một loại cảnh báo (0.0 - 1.0)."""
        self._event_volumes[event_type] = max(0.0, min(1.0, float(volume)))

    def get_event_volume(self, event_type: str) -> float:
        """Lấy âm lượng riêng của một loại cảnh báo."""
        return self._event_volumes.get(event_type, 1.0)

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
        return self._voice is not None and getattr(self._voice, "enabled", False)

    def _effective_volume(self, event_type: str) -> float:
        return max(0.0, min(1.0, self._volume * self.get_event_volume(event_type)))

    def check_system_mute(self) -> bool:
        """Kiểm tra trạng thái Mute của hệ thống (True nếu nghi ngờ bị mute)."""
        try:
            self._log("Checking system mute status...")
            self._backend.beep(440, 50)
            self._log("System NOT muted (beep succeeded).")
            return False
        except Exception:
            self._log("System may be MUTED (beep failed).")
            return True

    # ──────────────────────────────────────────────────────────
    #   DIAGNOSTICS
    # ──────────────────────────────────────────────────────────

    _LOG_MAX_BYTES = 1024 * 1024   # 1 MB

    def _rotate_log(self):
        """File log > 1 MB thì đổi tên thành audio_diagnostic.log.1 (ghi đè bản cũ)."""
        try:
            if os.path.exists(self.log_file) and os.path.getsize(self.log_file) > self._LOG_MAX_BYTES:
                backup = self.log_file + ".1"
                if os.path.exists(backup):
                    os.remove(backup)
                os.rename(self.log_file, backup)
        except Exception:
            pass

    def _log(self, message: str):
        """Ghi log chẩn đoán âm thanh."""
        now       = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_entry = f"[{now}] {message}\n"
        print(f"[AUDIO] {message}")
        try:
            self._rotate_log()
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(log_entry)
        except Exception:
            pass
