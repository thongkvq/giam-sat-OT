"""
alerts/audio_alert.py
=====================
AUDIO ENGINE V5 — MỘT LUỒNG PHÁT DUY NHẤT, NHIỀU KÊNH MCI CHỒNG NHAU.

Nguyên tắc:
- Import được trên Linux: `winsound` là import tuỳ chọn, mọi API Windows
  (`winsound`, `ctypes.windll`) nằm gọn trong `_WindowsAudioBackend` và chỉ
  được gọi bên trong backend lúc phát.
- MỘT luồng duy nhất tên `AudioPlayer` thực thi mọi lời gọi backend. Nhờ đó
  lệnh `stop`/`close` (MCI) luôn chạy trên đúng luồng đã mở file (hết lỗi 263).
- MỌI file (mp3 VÀ wav) phát qua MCI để SONG SONG được; `winsound.PlaySound`
  chỉ còn là dự phòng khi MCI mở lỗi.
- KHÔNG nuốt tiếng: còi lặp có alias riêng cố định, mỗi tiếng một-lần (chuỗi
  cảnh báo cổng, tiếng phục hồi) mở alias RIÊNG nên chồng được lên còi và lên
  nhau. Một chuỗi 3 tiếng cảnh báo dùng lại CHÍNH alias của nó cho cả 3 lần phát.
- Các hàm public chỉ đẩy lệnh vào `self._cmd_queue`; không tự phát gì.
- Chuỗi 3 tiếng cảnh báo chạy bằng LỊCH HẸN GIỜ trong vòng lặp worker (không ngủ
  chặn): lệnh đến giữa chừng được thi hành NGAY mà chuỗi vẫn phát đủ 3 tiếng. Chỉ
  lệnh `("stop",)` (kill switch / stop_all_sounds) mới huỷ phần còn lại.
- Giao diện là nơi DUY NHẤT biết sự cố nào còn tồn tại: `notify()` / `sync_active()`.
- Gộp theo lượt: loạt event chỉ tạo MỘT chuỗi cảnh báo cổng, MỘT tiếng phục hồi
  và MỘT câu đọc giọng nói.
- Sự cố NGHIÊM TRỌNG MỚI đến lúc còi đang hú cho sự cố KHÁC (lượt đó không sinh
  lệnh còi nào) ⇒ thêm MỘT chuỗi 3 tiếng cảnh báo: thà kêu thừa còn hơn im.
- KHÔNG nuốt tiếng khi file hỏng: tiếng cảnh báo cổng mà `play_file` trả False
  (thiếu file / MCI mở lỗi) thì lần phát đó rơi về beep 900 Hz — còi và tiếng phục
  hồi đã có dự phòng riêng.
- Luồng `AudioPlayer` chết thì lệnh xếp sau đó nằm im trong hàng đợi: `_enqueue()`
  dựng lại luồng trước khi xếp lệnh (chỉ khi instance tạo với `start_worker=True`).
  Một lệnh ném exception (kể cả từ backend) chỉ ghi log: lệnh kế tiếp và phần còn
  lại của lịch cảnh báo vẫn chạy.
- KILL SWITCH: kill_switch() dừng ngay mọi tiếng + TTS và ghi nhớ các sự cố đã tắt tiếng.

Chuỗi lệnh MCI theo từng kênh (để rà soát lại trên Windows):

  CÒI LẶP — alias cố định `alert_siren`
    open "<file>" type mpegvideo alias alert_siren
    setaudio alert_siren volume to <0..1000>
    play alert_siren from 0 repeat
    (dừng còi) stop alert_siren / close alert_siren     ← đóng DUY NHẤT kênh còi
    Mở lại còi: close alert_siren rồi open lại (cùng alias).

  TIẾNG MỘT-LẦN (chuỗi cảnh báo cổng, tiếng phục hồi) — alias cấp riêng
  `alert_one_shot_<n>`, đóng khi phát xong và quay vòng nên tối đa 8 alias:
    status <alias_cũ> mode          ← alias nào trả về khác "playing" thì close
    close <alias_cũ>
    open "<file>" type mpegvideo alias alert_one_shot_<n>
    setaudio alert_one_shot_<n> volume to <0..1000>
    play alert_one_shot_<n> from 0          (không "repeat")
  Chuỗi 3 tiếng cảnh báo cổng dùng LẠI `alert_one_shot_<n>` cho cả 3 lần:
    play alert_one_shot_<n> from 0   (lần 1 → 3)
    close alert_one_shot_<n>         (sau lần 3 / khi kênh bị dừng)

  DỪNG TẤT CẢ (`stop_file()` / lệnh `("stop",)`)
    stop <mọi alias> / close <mọi alias>   ← cả alert_siren lẫn mọi one-shot
"""

import os
import sys
import queue
import threading
import time
import ctypes
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

from filters.event_filter import (
    TYPE_INTERFACE_UP,
    TYPE_SDH_SCREEN_UP,
    TYPE_SDH_UP,
    normalize_node_key,
)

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

# MẤT GIÁM SÁT SolarWinds (hết phiên / mất mạng / cửa sổ bị đóng) và phục hồi của
# nó. Chuỗi CỐ ĐỊNH tại đây (không import từ filters.event_filter) để bộ phát âm
# thanh không phụ thuộc vào file đang được sửa ở nơi khác.
TYPE_MONITOR_LOST = "MONITOR_LOST"   # KHÔNG hú còi lặp, không thuộc _CRITICAL_TYPES
TYPE_MONITOR_UP   = "MONITOR_UP"     # giám sát đã trở lại — một loại PHỤC HỒI

_EVENT_TYPES = (TYPE_NODE, TYPE_INTERFACE, TYPE_UP, TYPE_SDH_DOWN, TYPE_SDH_STUCK,
                TYPE_MONITOR_LOST)

# Loại nghiêm trọng → còi hú lặp
_CRITICAL_TYPES = (TYPE_NODE, TYPE_SDH_DOWN, TYPE_SDH_STUCK)

# Loại còi ưu tiên cao nhất đứng trước
_SIREN_PRIORITY = (TYPE_NODE, TYPE_SDH_DOWN, TYPE_SDH_STUCK)

# Âm lượng giọng đọc MẶC ĐỊNH. Người vận hành: "giọng đọc hơi to so với tiếng cảnh
# báo" ⇒ hạ mặc định xuống 0.7 và cho chỉnh bằng thanh trượt trong
# Cài đặt → Âm lượng → Giọng đọc (`_on_voice_volume_change` trong ui_dashboard).
_DEFAULT_VOICE_VOLUME = 0.7

# Tên file âm thanh theo loại sự cố (thử lần lượt, mỗi tên thử .mp3 rồi .wav)
# SDH có tiếng còi RIÊNG (assets/sounds/sdh_down.mp3, sdh_stuck.mp3) để người trực
# nghe là phân biệt được với Node Down; các tên sau vẫn giữ làm dự phòng cho bản
# cài cũ chưa có hai file đó.
# Loại câu đọc khi phục hồi (NODE_UP / INTERFACE_UP / SDH_UP / SDH_SCREEN_UP)
# không có trong bảng này thì dùng chung tiếng báo phục hồi "success".
_SOUND_NAMES = {
    TYPE_NODE:      ("node_down",),
    TYPE_SDH_DOWN:  ("sdh_down", "node_down"),
    TYPE_SDH_STUCK: ("sdh_stuck", "sdh_down", "node_down"),
    TYPE_INTERFACE: ("interface_down",),
    # Mất giám sát: tiếng riêng nếu có, chưa có thì dùng tiếng cảnh báo cổng.
    TYPE_MONITOR_LOST: ("monitor_lost", "interface_down"),
    # "recovery" là tiếng "ting" nhẹ; "success" (hai tông cao, nghe như còi) chỉ còn
    # là dự phòng cho bản cài chưa có file mới.
    TYPE_UP:        ("recovery", "success"),
}

# Loại phục hồi (kể cả loại chỉ dùng cho câu đọc) dùng chung một khoá chính sách.
_RECOVERY_KINDS = (TYPE_UP, TYPE_INTERFACE_UP, TYPE_SDH_UP, TYPE_SDH_SCREEN_UP,
                   TYPE_MONITOR_UP)


def _policy_key(event_type: str) -> str:
    """Khoá chính sách (mute / âm lượng) của một loại: mọi kiểu PHỤC HỒI dùng
    chung khoá TYPE_UP, nhờ vậy tắt tiếng "phục hồi" là tắt cho cả node/cổng/SDH."""
    return TYPE_UP if event_type in _RECOVERY_KINDS else event_type


def _is_recovery(event_type: str) -> bool:
    """True khi loại này là một PHỤC HỒI (NODE_UP / INTERFACE_UP / SDH_UP / SDH_SCREEN_UP)."""
    return _policy_key(event_type) == TYPE_UP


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

    NHIỀU KÊNH: mỗi tiếng có alias MCI riêng nên các tiếng phát SONG SONG được:
    - `siren`    → alias cố định `alert_siren` (còi hú lặp).
    - `one_shot` → MỖI FILE một alias `alert_one_shot_<n>`: file khác nhau (cảnh
                   báo cổng, báo phục hồi) chồng lên nhau và lên còi; phát lại
                   CÙNG file thì phát lại từ đầu trên chính alias của nó (chuỗi 3
                   tiếng cảnh báo nghe như trước, không tự chồng lên chính nó).
    Số alias bằng số file âm thanh nên không cần giới hạn hay dọn theo thời gian.
    """

    SIREN_CHANNEL = "siren"
    ONE_SHOT_CHANNEL = "one_shot"
    SIREN_ALIAS = "alert_siren"
    ONE_SHOT_PREFIX = "alert_one_shot_"

    def __init__(self, log=None):
        self._log = log if log is not None else (lambda message: None)
        self.alias = self.SIREN_ALIAS            # tương thích mã cũ: alias của còi
        self._one_shots: Dict[str, str] = {}     # đường dẫn file → alias một-lần
        self.channels = (self.SIREN_CHANNEL, self.ONE_SHOT_CHANNEL)

    # ── File: MỌI định dạng (mp3 + wav) qua MCI để chồng được ──
    def play_file(self, path: str, loop: bool = False, volume: float = 1.0,
                  channel: str = ONE_SHOT_CHANNEL) -> bool:
        if not path:
            return False
        abs_path = os.path.abspath(path)
        if not os.path.exists(abs_path):
            self._log(f"File not found: {abs_path}")
            return False

        if os.path.splitext(abs_path)[1].lower() in (".mp3", ".wav"):
            if self._play_mci(abs_path, loop=loop, volume=volume, channel=channel):
                return True
            return self._play_winsound(abs_path, loop=loop)

        return self._play_winsound(abs_path, loop=loop)

    def _play_winsound(self, abs_path: str, loop: bool = False) -> bool:
        """DỰ PHÒNG khi MCI mở lỗi — winsound KHÔNG chồng được tiếng."""
        if winsound is None:
            self._log("winsound unavailable (non-Windows) → cannot play as fallback.")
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
        """Dừng TẤT CẢ: mọi kênh (còi + mọi tiếng một-lần) và xả hàng đợi winsound."""
        for channel in self.channels:
            self._close_aliases(channel)
        self.purge()

    def stop_siren(self):
        """Dừng DUY NHẤT kênh còi; tiếng một-lần đang phát vẫn tiếp tục."""
        self._close_aliases(self.SIREN_CHANNEL)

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

    # ── MCI (mọi định dạng) — nhiều alias song song ──
    def _play_mci(self, file_path: str, loop: bool = False, volume: float = 1.0,
                  channel: str = ONE_SHOT_CHANNEL) -> bool:
        """Mở/phát một file trên alias của nó; False nếu MCI mở lỗi."""
        alias = self._alias_for(file_path, channel)
        try:
            # Đóng alias này trước (nếu đang mở): phát lại từ đầu, không đụng alias khác.
            self._mci(f"close {alias}")
            res = self._mci(f'open "{file_path}" type mpegvideo alias {alias}')
            if res != 0:
                self._log(f"MCI Open Error code {res} ({os.path.basename(file_path)})")
                return False

            mci_volume = max(0, min(1000, int(float(volume) * 1000)))
            self._mci(f"setaudio {alias} volume to {mci_volume}")

            play_cmd = f"play {alias} from 0"
            if loop:
                play_cmd += " repeat"
            res = self._mci(play_cmd)
            if res != 0:
                self._log(f"MCI Play Error code {res} ({os.path.basename(file_path)})")
                self._mci(f"close {alias}")
                return False
            self._log(f"MCI Playing [{channel}] {os.path.basename(file_path)} (alias {alias})")
            return True
        except Exception as e:
            self._log(f"MCI Play Exception: {e}")
            return False

    def _alias_for(self, file_path: str, channel: str) -> str:
        """Alias của một file: còi dùng alias cố định, mỗi file một-lần một alias riêng."""
        if channel == self.SIREN_CHANNEL:
            return self.SIREN_ALIAS
        key = os.path.normcase(file_path)
        alias = self._one_shots.get(key)
        if alias is None:
            alias = f"{self.ONE_SHOT_PREFIX}{len(self._one_shots) + 1}"
            self._one_shots[key] = alias
        return alias

    @staticmethod
    def _mci(command: str) -> int:
        return ctypes.windll.winmm.mciSendStringW(command, None, 0, 0)

    def _close_aliases(self, channel: str):
        """stop + close mọi alias của một kênh."""
        if channel == self.SIREN_CHANNEL:
            aliases = [self.SIREN_ALIAS]
        else:
            aliases = list(self._one_shots.values())
        for alias in aliases:
            try:
                self._mci(f"stop {alias}")
                self._mci(f"close {alias}")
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

    _SIREN_CHANNEL = "siren"
    _ONE_SHOT_CHANNEL = "one_shot"

    def __init__(self, sounds_dir: str = "assets/sounds", voice_enabled: bool = True,
                 backend=None, voice=None, start_worker: bool = True):
        self.sounds_dir = os.path.abspath(
            sounds_dir if os.path.isabs(sounds_dir) else os.path.join(BASE_PATH, sounds_dir)
        )

        # ── Log ──
        # Bản đóng gói: ghi log cạnh file exe (cùng chỗ nhật ký sự cố) để người vận
        # hành lấy ra được, không phải vào _internal.
        log_base = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else BASE_PATH
        self.log_dir  = os.path.join(log_base, "logs")
        os.makedirs(self.log_dir, exist_ok=True)
        self.log_file = os.path.join(self.log_dir, "audio_diagnostic.log")

        # ── Trạng thái ──
        self._lock            = threading.Lock()
        self._volume          = 1.0
        self._voice_volume    = _DEFAULT_VOICE_VOLUME   # âm lượng giọng đọc (chỉnh được)
        self._event_volumes   = {event_type: 1.0 for event_type in _EVENT_TYPES}
        self._event_muted     = {event_type: False for event_type in _EVENT_TYPES}

        self._active: set     = set()      # sự cố nghiêm trọng đang tồn tại (do giao diện cấp)
        self._silenced: set   = set()      # khoá đã bị kill_switch tắt tiếng
        self._siren_type: Optional[str] = None
        self._siren_active    = False

        self._legacy_active: set = set()   # dùng cho trigger() tương thích
        self._clock           = time.monotonic

        # ── Lịch chuỗi cảnh báo cổng (3 tiếng, không ngủ chặn luồng worker) ──
        self._warning_pending: List[Tuple[Optional[str], bool, float, float]] = []
        self._next_warning_play  = 0.0     # mốc thời gian của tiếng cảnh báo kế tiếp
        self._stop_all           = False   # lệnh ("stop",) vừa chạy: chặn tiếng còn lại

        # ── Backend (mọi API Windows nằm trong đây) ──
        self._backend = backend if backend is not None else _WindowsAudioBackend(log=self._log)
        self._warning_gap = 0.5
        self._fallback_gap = 0.05
        self._worker_poll = 0.5

        # ── Hàng đợi lệnh: chỉ luồng AudioPlayer thực thi ──
        self._cmd_queue: "queue.Queue" = queue.Queue()
        self._running = False
        self._player_thread: Optional[threading.Thread] = None
        # Nhớ instance này CÓ được phép có luồng phát không: `_enqueue()` chỉ dựng
        # lại luồng khi cờ này bật (test dùng start_worker=False thì không có luồng).
        self._worker_enabled = bool(start_worker)
        if start_worker:
            self._start_worker()

        # ── Map file âm thanh (tương thích cũ) ──
        self.sound_map = {event_type: self._sound_for(event_type) for event_type in _EVENT_TYPES}

        # ── Giọng nói TTS ──
        self._voice = voice
        if self._voice is None and voice_enabled and _VOICE_AVAILABLE and VoiceAlert:
            try:
                self._voice = VoiceAlert(
                    rate=165, volume=self._voice_volume, enabled=True,
                    start_worker=start_worker,
                )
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

    def _enqueue(self, cmd):
        """Đưa MỘT lệnh vào hàng đợi phát — dùng chung cho MỌI hàm public.

        Nếu luồng AudioPlayer đã chết (lỗi bất ngờ trong backend, luồng bị dừng
        ngoài ý muốn) thì mọi lệnh xếp sau đó nằm im vĩnh viễn trong hàng đợi:
        ở đây dựng lại luồng TRƯỚC khi xếp lệnh và ghi log một dòng. Instance tạo
        với `start_worker=False` (test) thì KHÔNG dựng luồng.
        """
        if self._worker_enabled:
            thread = self._player_thread
            if thread is None or not thread.is_alive():
                self._start_worker()
                self._log("AudioPlayer worker không còn sống → đã dựng lại luồng phát.")
        self._cmd_queue.put(cmd)

    def _worker_loop(self):
        """Thực thi tuần tự mọi lệnh — chỉ luồng này chạm vào backend.

        Chờ lệnh bằng `queue.get(timeout=…)`: hết giờ thì phát những tiếng cảnh báo
        đã tới hạn của chuỗi đang chạy. Nhờ vậy chuỗi 3 tiếng KHÔNG ngủ chặn luồng,
        lệnh đến giữa chừng được thi hành ngay mà chuỗi vẫn phát đủ.

        MỘT lệnh hỏng (kể cả lỗi từ backend) chỉ ghi log: luồng KHÔNG được chết,
        lệnh kế tiếp và phần còn lại của lịch cảnh báo vẫn phải chạy.
        """
        self._log("AudioPlayer worker started.")
        while self._running:
            timeout = self._worker_poll
            next_play = self._next_warning_play_at()
            if next_play is not None:
                # Thức dậy hơi sớm một chút để mốc hẹn giờ chắc chắn đã qua.
                timeout = min(timeout, max(0.0, next_play - self._clock() - 0.01))
            try:
                cmd = self._cmd_queue.get(timeout=timeout)
            except queue.Empty:
                # Hết giờ: lệnh nào đang chờ thì thi hành trước, rồi mới tới tiếng
                # cảnh báo đã tới hạn của chuỗi đang chạy.
                cmd = self._take_pending_command()
                if cmd is None:
                    try:
                        self._play_due_warnings()
                    except Exception as e:
                        self._log(f"Warning schedule error: {e}")
                    continue
            try:
                self._run_command(cmd)
            except Exception as e:
                self._log(f"Command error {cmd}: {e}")
        self._log("AudioPlayer worker stopped.")

    def _take_pending_command(self) -> Optional[tuple]:
        try:
            return self._cmd_queue.get_nowait()
        except queue.Empty:
            return None

    def _take_pending_stop(self) -> bool:
        """Thấy lệnh ("stop",) đang chờ thì thi hành NGAY và báo đã dừng tất cả.

        KHÔNG nuốt lệnh khác: chúng được trả lại hàng đợi nguyên thứ tự.
        """
        try:
            pending = list(self._cmd_queue.queue)
        except AttributeError:
            return False
        if not any(item and item[0] == "stop" for item in pending):
            return False
        stops = []
        while True:
            try:
                item = self._cmd_queue.get_nowait()
            except queue.Empty:
                break
            if item and item[0] == "stop":
                stops.append(item)
            else:
                self._cmd_queue.put(item)
        for item in stops:
            self._run_command(item)
        return self._stop_all

    def stop_worker(self):
        """Dừng luồng phát (dùng khi thoát ứng dụng).

        Chờ luồng thoát hẳn: nếu còn luồng cũ sống, nó sẽ giành mất lệnh của
        instance mới (hàng đợi là của riêng từng instance, nhưng luồng cũ vẫn đọc
        `self._cmd_queue` của chính nó — chờ ở đây để vòng đời rõ ràng).
        """
        self._running = False
        self._cmd_queue.put(("stop",))
        thread = self._player_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=self._worker_poll * 4 + 1.0)
        self._player_thread = None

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

        if kind == "stop":
            self._run_stop()
        elif kind == "stop_siren":
            self._stop_siren()          # sự cố đã đóng: chỉ tắt còi, không cắt tiếng khác
            with self._lock:
                self._siren_active = False
        elif kind == "siren":
            with self._lock:
                self._stop_all = False          # lệnh mới: tiếng mới được phép kêu
            self._run_siren(event_type)
        elif kind == "warning":
            with self._lock:
                self._stop_all = False
            self._start_warning_sequence(event_type)
        elif kind == "chime":
            with self._lock:
                self._stop_all = False
            self._run_chime(event_type)

    def _run_stop(self):
        """Kill switch / lệnh ("stop",): huỷ lịch còn lại và dừng MỌI tiếng."""
        with self._lock:
            self._cmd_queue = self._drop_queued_stops(self._cmd_queue)
            self._warning_pending = []
            self._next_warning_play = 0.0
            self._stop_all = True
            self._siren_active = False
        self._stop_all_sounds()
        self._log("STOP: đã huỷ lịch cảnh báo còn lại và dừng mọi tiếng.")

    @staticmethod
    def _drop_queued_stops(cmd_queue) -> "queue.Queue":
        """Bỏ các lệnh cũ còn nằm trong hàng đợi (không nuốt lệnh đến sau lúc này)."""
        survivors = []
        while True:
            try:
                item = cmd_queue.get_nowait()
            except queue.Empty:
                break
            if item and item[0] != "stop":
                survivors.append(item)
        for item in survivors:
            cmd_queue.put(item)
        return cmd_queue

    # ── Còi hú (loop) ──
    def _run_siren(self, event_type: str):
        self._stop_siren()          # chỉ đóng kênh còi, không cắt tiếng một-lần
        path = self._sound_for(event_type)
        volume = self._effective_volume(event_type)
        if self._backend.play_file(path, loop=True, volume=volume,
                                  channel=self._SIREN_CHANNEL):
            with self._lock:
                self._siren_active = True
            self._log(f"Started Siren (Loop): {path}")
            return

        self._log("Siren file failed → fallback beep siren.")
        with self._lock:
            self._siren_active = True
        # Hú dự phòng xen kẽ 1200/800 Hz cho tới khi có lệnh mới (beep không chồng được).
        while not self._is_stopped():
            for freq in (1200, 800):
                if self._is_stopped():
                    return
                self._backend.beep(freq, self._beep_ms(400, volume))
                nxt = self._next_command(self._fallback_gap)
                if nxt is not None:
                    self._run_command(nxt)
                    return

    def _is_stopped(self) -> bool:
        with self._lock:
            return self._stop_all

    def _next_warning_play_at(self) -> Optional[float]:
        with self._lock:
            if self._stop_all or not self._warning_pending:
                return None
            return self._next_warning_play

    def _play_due_warnings(self):
        """Phát những tiếng cảnh báo đã tới hạn (chạy trên luồng AudioPlayer).

        KHÔNG nuốt tiếng: file cảnh báo thiếu / MCI mở lỗi (backend trả False) thì
        lần phát đó rơi về beep 900 Hz, y như bản cũ — thà kêu thừa còn hơn im.
        Một tiếng hỏng KHÔNG được làm mất các tiếng còn lại của chuỗi.
        """
        now = self._clock()
        with self._lock:
            if self._stop_all:
                self._warning_pending = []
                return
            due = [item for item in self._warning_pending if item[3] <= now]
            if due:
                self._warning_pending = [item for item in self._warning_pending if item[3] > now]
        for path, loop, volume, _due_at in due:
            played = False
            if path:
                try:
                    played = bool(self._backend.play_file(
                        path, loop=loop, volume=volume, channel=self._ONE_SHOT_CHANNEL
                    ))
                except Exception as e:
                    self._log(f"Warning play error: {e}")
                    played = False
            if not played:
                self._log("Warning file failed → fallback beep.")
                try:
                    self._backend.beep(900, self._beep_ms(300, volume))
                except Exception as e:
                    self._log(f"Warning fallback beep error: {e}")
        if due:
            self._log(f"Warning sequence: đã phát {len(due)} tiếng cảnh báo cổng.")

    # ── Cảnh báo Interface Down: 3 tiếng, hẹn giờ từng tiếng ──
    def _start_warning_sequence(self, event_type: str = TYPE_INTERFACE, plays: int = 3):
        """Xếp `plays` tiếng cảnh báo vào lịch: tiếng đầu phát ngay, các tiếng sau
        cách nhau `self._warning_gap`. KHÔNG ngủ chặn: luồng worker vẫn nhận và
        thi hành lệnh khác ngay, chuỗi đang chạy vẫn phát đủ (chỉ ("stop",) huỷ).

        File và âm lượng lấy THEO LOẠI của lệnh: hai chuỗi khác loại (cảnh báo cổng,
        mất giám sát) chạy song song, không huỷ nhau.
        """
        path = self._warning_sound_for(event_type)
        volume = self._effective_volume(event_type)
        gap = max(0.0, float(self._warning_gap))
        now = self._clock()
        with self._lock:
            self._stop_all = False
            due_at = now                 # tiếng đầu phát ngay, không chờ thêm
            schedule = []
            for _index in range(plays):
                schedule.append((path, False, volume, due_at))
                due_at += gap
            head = min(self._warning_pending, key=lambda item: item[3], default=None)
            if head is not None and head[3] <= self._clock() + gap:
                self._warning_pending.remove(head)      # gộp: thay tiếng đang chờ
                schedule.insert(0, head)
            self._warning_pending.extend(schedule)
            self._next_warning_play = min(item[3] for item in self._warning_pending)
        self._log(f"Warning sequence: {plays} tiếng cảnh báo cổng (cách nhau {gap}s).")

        # Lệnh ("stop",) đến trước khi bắt đầu: huỷ luôn phần còn lại.
        self._take_pending_stop()
        self._play_due_warnings()

    # ── Báo phục hồi ──
    def _run_chime(self, event_type: str = TYPE_UP):
        path = self._sound_for(event_type)
        volume = self._effective_volume(event_type)
        if self._backend.play_file(path, loop=False, volume=volume,
                                  channel=self._ONE_SHOT_CHANNEL):
            self._log(f"Chime {event_type}: {path}")
            return
        for freq in (750, 950, 1150):
            if self._is_stopped():
                return
            self._backend.beep(freq, self._beep_ms(80, volume))
            nxt = self._next_command(0.06)
            if nxt is not None:
                self._run_command(nxt)
                return

    def _stop_all_sounds(self):
        """Dừng MỌI kênh (backend cũ chỉ có stop_file → vẫn chạy được)."""
        stop_all = getattr(self._backend, "stop_file", None)
        if callable(stop_all):
            stop_all()
        purge = getattr(self._backend, "purge", None)
        if callable(purge):
            purge()

    def _stop_siren(self):
        """Dừng DUY NHẤT kênh còi (backend cũ không có stop_siren → dừng tất cả)."""
        stop_siren = getattr(self._backend, "stop_siren", None)
        if callable(stop_siren):
            stop_siren()
            return
        self._stop_all_sounds()

    def _stop_playback(self):
        self._stop_all_sounds()

    def _beep_ms(self, duration: int, volume: float) -> int:
        """Điều chỉnh độ dài beep theo âm lượng hiệu dụng (tối thiểu 50ms)."""
        return max(50, int(duration * max(0.0, min(1.0, float(volume)))))

    # ──────────────────────────────────────────────────────────
    #   FILE ÂM THANH
    # ──────────────────────────────────────────────────────────

    def _sound_for(self, event_type: str) -> Optional[str]:
        """Tìm file âm thanh cho loại sự cố; None nếu không có file nào."""
        # Loại phục hồi riêng (INTERFACE_UP / SDH_UP / SDH_SCREEN_UP) dùng tiếng báo
        # phục hồi chung; KHÔNG được rơi về tiếng còi Node Down.
        names = (_SOUND_NAMES.get(event_type)
                 or _SOUND_NAMES.get(_policy_key(event_type))
                 or _SOUND_NAMES[TYPE_NODE])
        for name in names:
            for ext in (".mp3", ".wav"):
                candidate = os.path.abspath(os.path.join(self.sounds_dir, name + ext))
                if os.path.exists(candidate):
                    return candidate
        return None

    def _warning_sound_for(self, event_type: str) -> Optional[str]:
        """File cho chuỗi 3 tiếng cảnh báo, lấy THEO LOẠI của lệnh.

        Loại NGHIÊM TRỌNG (NODE_DOWN / SDH khi còi đang hú) vẫn dùng tiếng cảnh báo
        cổng như trước: còi của chính loại đó đang hú nên dùng lại file còi thì
        không phân biệt được với còi. Loại khác (INTERFACE_DOWN, MONITOR_LOST) lấy
        file theo loại — MONITOR_LOST thiếu file riêng thì rơi về tiếng cảnh báo cổng.
        """
        if event_type in _CRITICAL_TYPES:
            return self._sound_for(TYPE_INTERFACE)
        return self._sound_for(event_type)

    # ──────────────────────────────────────────────────────────
    #   CHÍNH SÁCH PHÁT (gọi được từ mọi luồng)
    # ──────────────────────────────────────────────────────────

    def notify(self, events: Iterable[Tuple[str, str]], active: Iterable):
        """
        Một lượt event mới + danh sách sự cố nghiêm trọng CÒN TỒN TẠI sau lượt này.

        events: list (event_type, node) hoặc (event_type, node, loại_câu_đọc) theo thứ
                tự thời gian. Phần tử thứ ba cho giọng nói biết phục hồi CỦA CÁI GÌ
                (NODE_UP / INTERFACE_UP / SDH_UP / SDH_SCREEN_UP / MONITOR_UP); thiếu
                thì đọc theo event_type. Chính tiếng báo phục hồi cũng mang loại đó,
                nên dòng log chẩn đoán ghi rõ "SDH_UP" chứ không còn là "NODE_UP" cho SDH.
                MONITOR_LOST (mất giám sát SolarWinds) là CẢNH BÁO, không phải sự cố
                nghiêm trọng: nó sinh đúng một chuỗi 3 tiếng, không hú còi.
        active: iterable khoá (event_type, node_key) còn tồn tại và chưa xác nhận.
                Sự cố đã bị kill switch tắt tiếng vẫn im, TRỪ khi lượt này có event
                NODE_DOWN mới: khoá (TYPE_NODE, normalize_node_key(node)) của trạm đó
                được gỡ khỏi `_silenced` nên còi hú lại. SDH_DOWN / SDH_STUCK không
                được gỡ (Vision tự phát lại theo chu kỳ, kill switch giữ im tới khi
                sự cố đóng).
        """
        events = list(events or ())
        commands = []

        with self._lock:
            self._active = set(active or ())
            self._silenced &= self._active

            # NODE_DOWN MỚI ⇒ gỡ tắt tiếng cho ĐÚNG trạm của nó TRƯỚC khi tính còi.
            # Kill switch chỉ giữ im chừng nào sự cố CHƯA đóng; giao diện chỉ gửi cho
            # `notify()` event đã là sự cố MỚI (dòng lặp trong 5 phút bị loại trước),
            # nên một NODE_DOWN tới đây nghĩa là trạm vừa rớt LẠI sau khi đã lên: phải
            # hú còi lại. CHỈ NODE_DOWN: SDH tự phát lại theo chu kỳ (Vision), kill
            # switch phải giữ im cho SDH_DOWN / SDH_STUCK tới khi sự cố đóng.
            for item in events:
                if not item or item[0] != TYPE_NODE or self.is_muted(TYPE_NODE):
                    continue
                self._silenced.discard(
                    (TYPE_NODE, normalize_node_key(item[1] if len(item) > 1 else ""))
                )

            # Còi theo đúng sự cố đang tồn tại
            siren_commands = self._siren_commands_locked()
            commands.extend(siren_commands)

            # Đếm event của lượt này (bỏ loại bị mute)
            counts: Dict[str, int] = {}
            voice_counts: Dict[str, int] = {}
            chime_kind = None       # loại phục hồi ĐẦU TIÊN của lượt (None = không có)
            for item in events:
                event_type = item[0]
                voice_key = (item[2] if len(item) > 2 else "") or event_type
                # Mọi kiểu phục hồi dùng chung khoá chính sách TYPE_UP.
                count_key = _policy_key(event_type)
                if self.is_muted(count_key):
                    continue
                counts[count_key] = counts.get(count_key, 0) + 1
                voice_counts[voice_key] = voice_counts.get(voice_key, 0) + 1
                if _is_recovery(event_type) and chime_kind is None:
                    chime_kind = voice_key

            # Interface Down: đúng MỘT chuỗi 3 tiếng cho cả lượt — KỂ CẢ khi còi
            # đang hú (tiếng cổng chồng lên còi) và không còn khoảng cách tối thiểu.
            if counts.get(TYPE_INTERFACE):
                commands.append(("warning", TYPE_INTERFACE))

            # Mất giám sát SolarWinds: đúng MỘT chuỗi 3 tiếng cho cả lượt, KỂ CẢ khi
            # còi đang hú. KHÔNG phải sự cố nghiêm trọng: không sinh lệnh còi, không
            # đụng `_silenced`. Lượt có cả INTERFACE_DOWN thì phát CẢ HAI chuỗi (hai
            # loại khác nhau, hai file khác nhau, chạy song song không huỷ nhau).
            if counts.get(TYPE_MONITOR_LOST):
                commands.append(("warning", TYPE_MONITOR_LOST))

            # Phục hồi: đúng MỘT tiếng báo cho cả lượt — KỂ CẢ khi còi đang hú.
            if counts.get(TYPE_UP):
                commands.append(("chime", chime_kind or TYPE_UP))

            # Sự cố NGHIÊM TRỌNG MỚI đến lúc còi ĐANG hú cho sự cố KHÁC: lượt này
            # không sinh lệnh còi nào nên nếu không thêm gì thì sự cố mới hoàn toàn
            # im lặng. Thêm ĐÚNG MỘT chuỗi 3 tiếng (chồng lên còi) để người trực
            # biết có sự cố mới. Lượt đã có tiếng cảnh báo cổng (INTERFACE_DOWN)
            # hay tiếng mất giám sát (MONITOR_LOST) thì thôi: đã có tiếng rồi,
            # không kêu hai lần.
            if not siren_commands and not counts.get(TYPE_INTERFACE) \
                    and not counts.get(TYPE_MONITOR_LOST):
                new_critical = self._new_audible_critical_locked(events)
                if new_critical:
                    commands.append(("warning", new_critical))

            # Lý do lượt này KHÔNG sinh lệnh nào — chỉ để ghi log chẩn đoán (không
            # đổi hành vi). None khi lượt CÓ lệnh.
            silent_reason = None if commands else self._silent_reason_locked(events)

        for cmd in commands:
            self._enqueue(cmd)

        # Ghi rõ event nào và sự cố nào đang giữ còi, để đọc log là biết vì sao kêu.
        detail = ", ".join(
            f"{(item[2] if len(item) > 2 and item[2] else item[0])}:{str(item[1])[:40]}"
            for item in events[:6]
        )
        if commands:
            self._log(f"notify: events={len(events)} [{detail}] "
                      f"active={list(self._active)} → {commands}")
        elif events:
            # Lượt CÓ event mà KHÔNG sinh lệnh nào: đúng ca "mất âm báo" cần chẩn
            # đoán, nên ghi MỘT dòng nêu lý do (tắt tiếng / mute / còi đã đúng loại
            # và không có sự cố mới nào kêu được).
            self._log(f"notify: events={len(events)} [{detail}] "
                      f"active={list(self._active)} → KHÔNG có lệnh nào: {silent_reason}")

        self._announce_counts(voice_counts)

    def sync_active(self, active: Iterable):
        """Chỉ đồng bộ trạng thái còi (xác nhận / xoá / phục hồi không có event mới)."""
        with self._lock:
            self._active = set(active or ())
            self._silenced &= self._active
            commands = self._siren_commands_locked()

        for cmd in commands:
            self._enqueue(cmd)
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
            self._enqueue(("stop",))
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
            self._enqueue(cmd)

    def is_muted(self, event_type: str) -> bool:
        """Kiểm tra một loại cảnh báo có đang mute không."""
        return self._event_muted.get(event_type, False)

    def _new_audible_critical_locked(self, events) -> Optional[str]:
        """Loại của sự cố NGHIÊM TRỌNG MỚI trong lượt mà CÒN KÊU được — None nếu không.

        "Còn kêu được" = loại không bị mute, khoá `(event_type, normalize_node_key(node))`
        của nó đang có trong `self._active` và KHÔNG nằm trong `self._silenced` (xét SAU
        khi đã gỡ tắt tiếng cho NODE_DOWN mới của lượt). Gọi khi đang giữ `self._lock`.
        """
        for item in events:
            if not item:
                continue
            event_type = item[0]
            if event_type not in _CRITICAL_TYPES or self.is_muted(event_type):
                continue
            key = (event_type, normalize_node_key(item[1] if len(item) > 1 else ""))
            if key in self._active and key not in self._silenced:
                return event_type
        return None

    def _silent_reason_locked(self, events) -> str:
        """Vì sao lượt này KHÔNG sinh lệnh âm thanh nào — CHỈ để ghi log chẩn đoán.

        Gọi khi đang giữ `self._lock`. Chỉ ĐỌC trạng thái, KHÔNG đổi hành vi: nhờ
        dòng log này mà đọc `logs/audio_diagnostic.log` là biết ngay một lượt event
        im lặng vì bị mute, vì kill switch còn tắt tiếng, hay vì còi đã đúng loại
        đang hú và không có sự cố mới nào kêu được.
        """
        live = [item for item in events if item]
        if live and all(self.is_muted(_policy_key(item[0])) for item in live):
            return ("mọi event của lượt đều bị TẮT TIẾNG (mute): "
                    f"{sorted({_policy_key(item[0]) for item in live})}")
        silenced = [
            f"{item[0]}:{str(item[1] if len(item) > 1 else '')[:40]}"
            for item in live
            if item[0] in _CRITICAL_TYPES
            and (item[0], normalize_node_key(item[1] if len(item) > 1 else "")) in self._silenced
        ]
        parts = []
        if silenced:
            parts.append(f"sự cố đang bị kill switch TẮT TIẾNG: {silenced}")
        if self._siren_type is not None:
            parts.append(f"còi đã đúng loại đang hú ({self._siren_type}); "
                         "không có sự cố MỚI nào kêu được và không có phục hồi")
        if not parts:
            parts.append("không loại event nào sinh được tiếng (mute / còi đã đúng "
                         "loại / sự cố mới đang bị tắt tiếng / loại không phát tiếng)")
        return "; ".join(parts)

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
        # Không còn còi: chỉ dừng KÊNH CÒI (lệnh "stop" là kill switch, cắt mọi tiếng).
        return [("siren", desired)] if desired else [("stop_siren",)]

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

        if _is_recovery(event_type):
            self._legacy_active = {
                key for key in self._legacy_active if key[1] != normalized_node
            }
            if not allow_recovery_sound:
                # Giao diện báo còn sự cố khác: chỉ đọc giọng nói, không đụng còi.
                if not self.is_muted(_policy_key(event_type)):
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
        self._enqueue(("siren", event_type))

    def stop_siren(self):
        """Dừng còi đang hú RỒI TRẢ CÒI LẠI cho sự cố THẬT còn tồn tại.

        Đây là API mà nút NGHE THỬ CÒI / THỬ GIỌNG NÓI (qua `_end_sound_test`) dùng:
        hết lượt thử, sự cố nghiêm trọng nào còn mở và CHƯA bị kill switch tắt tiếng
        thì còi phải hú lại — trước đây `stop_siren()` chỉ dừng nên sự cố thật vẫn mở
        mà còi im cho tới khi có event kế tiếp.

        `stop_all_sounds()` chỉ dừng (`_siren_type = None`), không dựng lại gì; ở đây
        hỏi lại quy tắc còi SAU khi đã dừng (`_siren_commands_locked()` so với
        `_siren_type`, nên phải đặt nó về None trước khi hỏi). Sự cố bị kill switch
        tắt tiếng vẫn im vì `_silenced` được giữ nguyên, và sự cố không còn trong
        `_active` (đã phục hồi / đã ACK) cũng không kêu lại.
        """
        self.stop_all_sounds()
        with self._lock:
            self._siren_type = None
            commands = self._siren_commands_locked()
        for cmd in commands:
            self._enqueue(cmd)
        if commands:
            self._log(
                f"stop_siren: trả còi lại cho {len(self._active)} sự cố đang mở → {commands}"
            )

    def stop_all_sounds(self):
        """Dừng ngay mọi âm thanh (không tắt tiếng lâu dài)."""
        self._enqueue(("stop",))
        with self._lock:
            self._siren_type = None
            self._siren_active = False
        self._log("All sounds stopped.")

    def beep_warning(self, event_type: str = TYPE_INTERFACE):
        """Phát cảnh báo Interface Down (3 tiếng)."""
        if self.is_muted(event_type):
            return
        self._enqueue(("warning", event_type))

    def play_success_chime(self, event_type: str = TYPE_UP):
        """Phát âm thanh báo thiết bị đã UP."""
        if self.is_muted(event_type):
            return
        self._enqueue(("chime", event_type))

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

    def set_voice_volume(self, volume: float):
        """Đổi âm lượng GIỌNG ĐỌC (0.0 – 1.0), độc lập với âm lượng tiếng cảnh báo.

        Giữ giá trị cả khi chưa có TTS (`self._voice is None`) để thanh trượt trong
        giao diện luôn đọc lại được đúng giá trị người vận hành vừa đặt.
        """
        value = max(0.0, min(1.0, float(volume)))
        self._voice_volume = value
        voice = self._voice
        if voice is not None:
            setter = getattr(voice, "set_volume", None)
            if callable(setter):
                try:
                    setter(value)
                except Exception as e:
                    self._log(f"Voice volume error: {e}")
        self._log(f"Voice volume: {int(round(value * 100))}%")

    def get_voice_volume(self) -> float:
        """Âm lượng giọng đọc đang dùng (0.0 – 1.0)."""
        return self._voice_volume

    @property
    def voice_available(self) -> bool:
        """Kiểm tra giọng nói có hoạt động không."""
        return self._voice is not None and getattr(self._voice, "enabled", False)

    def _effective_volume(self, event_type: str) -> float:
        return max(0.0, min(1.0, self._volume * self.get_event_volume(_policy_key(event_type))))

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
