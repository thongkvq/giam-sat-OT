"""tests/test_audio_priority.py — ba yêu cầu của người vận hành (bản 2.1).

1. "CỨ THẤY DOWN LÀ BÁO": event nghiêm trọng / cổng mà sổ cảnh báo (`_active_critical_alerts`)
   hoặc mục ghim của ĐÚNG cổng đó CHƯA có ⇒ là sự cố MỚI, kể cả khi bộ đếm dòng lặp
   (`IncidentTracker`) tưởng đây là dòng lặp (câu Up của lần trước bị mất ở tầng dưới
   nên bộ đếm vẫn nhớ trạng thái "down"). Dòng lặp THẬT (cùng lượt, còn trong cửa sổ)
   vẫn phải im.
2. Nút THỬ CÒI / THỬ GIỌNG nói xong phải TRẢ còi lại cho sự cố THẬT đang mở
   (`_end_sound_test` = `stop_siren()` + `sync_active(...)`).
3. Âm lượng GIỌNG ĐỌC chỉnh riêng được, mặc định 0.7, không nhân vào âm lượng tiếng
   cảnh báo (kể cả tiếng PHỤC HỒI).

Đồng hồ tiêm được, backend giả, `start_worker=False`: không chạm Windows, không vẽ gì.
"""

import os
import sys
import tempfile
import types
import unittest
from unittest import mock


def _ensure_gui_modules():
    """Máy chạy test không có tkinter/customtkinter: cắm stub tối thiểu để import
    được ui_dashboard (chỉ dùng lớp UIScadaMonitor, không vẽ gì)."""
    class _Dummy:
        def __init__(self, *a, **k):
            pass

        def __call__(self, *a, **k):
            return _Dummy()

        def __getattr__(self, name):
            return _Dummy

    def _stub(name):
        mod = types.ModuleType(name)
        mod.__path__ = []
        mod.__getattr__ = lambda attr: _Dummy
        return mod

    for name in ("tkinter", "tkinter.messagebox", "tkinter.font", "customtkinter"):
        try:
            __import__(name)
        except Exception:
            sys.modules.setdefault(name, _stub(name))


_ensure_gui_modules()

from alerts import audio_alert  # noqa: E402
from alerts.audio_alert import (  # noqa: E402
    AudioAlert,
    _DEFAULT_VOICE_VOLUME,
    TYPE_INTERFACE,
    TYPE_NODE,
    TYPE_UP,
)
from filters.event_filter import EventFilter, normalize_node_key  # noqa: E402
from filters.incident_tracker import IncidentTracker  # noqa: E402
from storage.incident_logger import IncidentLogger  # noqa: E402
from ui_dashboard import UIScadaMonitor, _FILTER_ALL  # noqa: E402

NODE_DOWN = "Node CORE-01 is Down."
PORT_DOWN = "CORE-01 - GigabitEthernet1/0/1 · uplink Down"
KEY_NODE = (TYPE_NODE, normalize_node_key(NODE_DOWN))
KEY_PORT = EventFilter.target_key({"node": PORT_DOWN, "message": PORT_DOWN})


class FakeAudio:
    """Bộ phát âm thanh giả của tầng giao diện."""

    def __init__(self):
        self.notify_calls = []      # (events, active)
        self.siren_active = False

    def is_muted(self, event_type):
        return False

    def notify(self, events, active):
        self.notify_calls.append((list(events), set(active)))
        self.siren_active = bool(active)

    def sync_active(self, active):
        self.siren_active = bool(active)

    def kill_switch(self):
        self.siren_active = False


class PinEnabled:
    def get(self):
        return True


class PinDisabled:
    def get(self):
        return False


def make_ui(tmpdir):
    """Giao diện thật (không vẽ): đủ thuộc tính cho `_process_events`."""
    ui = object.__new__(UIScadaMonitor)
    ui._pinned_incidents = {}
    ui._pinned_remove_jobs = {}
    ui._pin_active_var = PinEnabled()
    ui._pinned_refresh_suspended = False
    ui._active_critical_alerts = set()
    ui._audio = FakeAudio()
    ui._siren_active = False
    ui._incidents = []
    ui._display_filter = _FILTER_ALL
    ui._incident_tracker = IncidentTracker()
    ui._logger = IncidentLogger(csv_path=os.path.join(tmpdir, "scada_incidents.csv"))
    ui.after = lambda _delay, _callback: "remove-job"
    ui.after_cancel = lambda _job: None
    ui._refresh_pinned_view = lambda: None
    ui._rebuild_filtered_view = lambda: None
    ui._render_row = lambda ev, insert_top=False: None
    ui._update_event_footer = lambda: None
    ui._refresh_stats = lambda: None
    ui._activate_siren_ui = lambda: setattr(ui, "_siren_active", True)
    ui._clear_siren_ui = lambda: setattr(ui, "_siren_active", False)
    return ui


def filtered(message: str) -> list:
    return EventFilter.filter_events([
        {"time": "10/14/2026 6:00 AM", "node": message, "message": message}
    ])


class DownAlwaysSoundsTests(unittest.TestCase):
    """Sự cố CHƯA có trong sổ cảnh báo / mục ghim ⇒ phải kêu, dù bộ đếm nói "lặp"."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ui = make_ui(tmp.name)

    def _sent(self):
        return [event for call in self.ui._audio.notify_calls for event in call[0]]

    def test_critical_down_sounds_again_when_its_alarm_row_was_closed(self):
        """Người trực ACK/xoá dòng cảnh báo rồi CÙNG câu Down tới lại (bộ đếm vẫn nhớ
        "down" vì chưa có câu Up nào tới): đây là sự cố MỚI ⇒ phải có tiếng."""
        self.ui._process_events(filtered(NODE_DOWN))
        self.assertEqual(len(self.ui._audio.notify_calls), 1)
        self.assertIn(KEY_NODE, self.ui._active_critical_alerts)

        # Người trực đóng cảnh báo trên bảng (ACK): sổ cảnh báo rỗng, bộ đếm thì không.
        self.ui._active_critical_alerts.clear()

        self.ui._process_events(filtered(NODE_DOWN))

        self.assertEqual(
            len(self.ui._audio.notify_calls), 2,
            "cảnh báo đã đóng thì câu Down kế tiếp là SỰ CỐ MỚI, không được coi là dòng lặp",
        )
        self.assertEqual([(item[0], item[2]) for item in self._sent()][-1], (TYPE_NODE, TYPE_NODE))
        self.assertIn(KEY_NODE, self.ui._active_critical_alerts)

    def test_interface_down_sounds_again_when_its_pin_was_deleted(self):
        """Cổng: sổ "đang mở" là mục ghim CHƯA phục hồi của đúng cổng đó."""
        self.ui._process_events(filtered(PORT_DOWN))
        self.assertEqual(len(self.ui._audio.notify_calls), 1)
        self.assertEqual(self.ui._pinned_incidents[KEY_PORT]["status"], "down")

        # Người trực xoá dòng khỏi khung sự cố còn tồn.
        self.ui._delete_pinned_event(KEY_PORT)
        self.ui._process_events(filtered(PORT_DOWN))

        self.assertEqual(
            len(self.ui._audio.notify_calls), 2,
            "mục ghim đã bị xoá ⇒ câu Down của cổng là sự cố MỚI",
        )

    def test_interface_down_keeps_the_tracker_verdict_when_the_pin_pane_is_off(self):
        """ĐỐI CHỨNG: khung ghim đang TẮT thì không có sổ để đối chiếu ⇒ giữ nguyên
        quyết định của bộ đếm dòng lặp (không kêu thừa)."""
        self.ui._pin_active_var = PinDisabled()
        self.ui._process_events(
            filtered("CORE-02 - GigabitEthernet1/0/9 · uplink Down")
            + filtered("CORE-02 - GigabitEthernet1/0/9 · uplink Down")
        )

        self.assertEqual(len(self.ui._audio.notify_calls), 1)
        self.assertEqual(len(self.ui._audio.notify_calls[0][0]), 1)

    def test_a_real_repeat_row_is_still_silent(self):
        """ĐỐI CHỨNG: câu timeout rồi câu "Node … is Down." của CÙNG trạm trong cùng
        một lượt (cùng khoá mục tiêu) vẫn chỉ kêu MỘT lần."""
        self.ui._process_events(
            filtered("CORE-01 has stopped responding (Request Timed Out)")
            + filtered(NODE_DOWN)
        )

        self.assertEqual(len(self.ui._audio.notify_calls), 1)
        self.assertEqual(len(self.ui._audio.notify_calls[0][0]), 1)


class FakeAudioBackend:
    """Backend giả cho `AudioAlert` — không chạm API Windows."""

    def __init__(self):
        self.plays = []      # (path, loop, volume, channel)
        self.siren_stops = 0

    def play_file(self, path, loop=False, volume=1.0, channel="one_shot"):
        self.plays.append((path, loop, volume, channel))
        return True

    def stop_file(self):
        pass

    def stop_siren(self):
        self.siren_stops += 1

    def beep(self, freq, ms):
        pass

    def purge(self):
        pass


class FakeVoice:
    """Giọng nói giả: ghi lại âm lượng được đặt."""

    def __init__(self, enabled=True):
        self.enabled = enabled
        self.volumes = []
        self.rates = []

    def announce_counts(self, counts):
        pass

    def restart(self):
        pass

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)

    def set_rate(self, rate):
        self.rates.append(rate)

    def set_volume(self, volume):
        self.volumes.append(volume)


def run_all_commands(audio):
    """Thi hành hết hàng đợi như luồng AudioPlayer thật (test không mở luồng)."""
    for cmd in audio.pending_commands():
        audio._run_command(cmd)


class SoundTestButtonsTests(unittest.TestCase):
    """Nút NGHE THỬ không được để sự cố THẬT đang mở im tiếng."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.incident = (TYPE_NODE, normalize_node_key("core-01"))
        self.scheduled = []
        self.ui = object.__new__(UIScadaMonitor)
        self.ui._active_critical_alerts = {self.incident}
        self.ui._siren_active = False
        self.ui._sync_siren_ui = lambda: None
        self.ui._activate_siren_ui = lambda: setattr(self.ui, "_siren_active", True)
        self.ui._clear_siren_ui = lambda: setattr(self.ui, "_siren_active", False)
        self.ui.after = lambda delay, callback: self.scheduled.append((delay, callback)) or "job"
        self.voice = FakeVoice(enabled=True)
        self.ui._audio = AudioAlert(
            sounds_dir=self.tmp,
            backend=FakeAudioBackend(),
            voice=self.voice,
            start_worker=False,
        )
        self.ui._audio.log_file = os.path.join(self.tmp, "audio_diagnostic.log")

    def _open_real_incident(self):
        """Một sự cố THẬT đang mở: còi đang hú trước khi bấm nút thử."""
        self.ui._audio.notify([(TYPE_NODE, "core-01")], {self.incident})
        run_all_commands(self.ui._audio)
        self.assertTrue(self.ui._audio.siren_active)

    def _finish_test_sound(self):
        """Hết 3 giây nghe thử: gọi đúng callback mà `after` đã hẹn."""
        self.assertEqual(len(self.scheduled), 1)
        _delay, callback = self.scheduled.pop()
        callback()
        run_all_commands(self.ui._audio)

    def test_siren_test_button_gives_the_siren_back_to_the_open_incident(self):
        self._open_real_incident()

        self.ui._test_siren_sound()
        run_all_commands(self.ui._audio)              # còi THỬ đang hú
        self.assertTrue(self.ui._audio.siren_active)

        self._finish_test_sound()

        self.assertIn(self.incident, self.ui._audio._active)
        self.assertTrue(
            self.ui._audio.siren_active,
            "nút THỬ CÒI tắt còi thử mà không dựng lại còi của sự cố đang mở",
        )

    def test_voice_test_button_gives_the_siren_back_to_the_open_incident(self):
        self._open_real_incident()

        self.ui._test_voice_sound()
        run_all_commands(self.ui._audio)

        self._finish_test_sound()

        self.assertTrue(
            self.ui._audio.siren_active,
            "nút THỬ GIỌNG NÓI tắt còi thử mà không dựng lại còi của sự cố đang mở",
        )

    def test_siren_test_without_any_open_incident_stays_silent(self):
        """ĐỐI CHỨNG: không có sự cố nào đang mở thì hết lượt thử là im hẳn."""
        self.ui._active_critical_alerts = set()
        self.ui._test_siren_sound()
        run_all_commands(self.ui._audio)

        self._finish_test_sound()

        self.assertFalse(self.ui._audio.siren_active)


class VoiceVolumeTests(unittest.TestCase):
    """Âm lượng giọng đọc: mặc định 0.7, chỉnh được, không đụng tiếng cảnh báo."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def make_audio(self, voice=None, backend=None):
        return AudioAlert(
            sounds_dir=self.tmp,
            backend=backend if backend is not None else FakeAudioBackend(),
            voice=voice if voice is not None else FakeVoice(),
            start_worker=False,
        )

    def test_default_voice_volume_is_lower_than_one(self):
        audio = self.make_audio()
        self.assertEqual(audio.get_voice_volume(), _DEFAULT_VOICE_VOLUME)
        self.assertEqual(_DEFAULT_VOICE_VOLUME, 0.7)

    def test_voice_volume_reaches_the_voice_engine(self):
        voice = FakeVoice()
        audio = self.make_audio(voice=voice)

        audio.set_voice_volume(0.35)
        self.assertEqual(audio.get_voice_volume(), 0.35)
        self.assertEqual(voice.volumes, [0.35])

        audio.set_voice_volume(5)                     # chặn trên
        self.assertEqual(audio.get_voice_volume(), 1.0)

    def test_voice_volume_is_kept_when_tts_is_unavailable(self):
        audio = self.make_audio(voice=False)
        audio._voice = None
        audio.set_voice_volume(0.5)
        self.assertEqual(audio.get_voice_volume(), 0.5)

    def test_voice_engine_is_created_with_the_new_default(self):
        created = []

        class RecordingVoice:
            def __init__(self, rate=175, volume=1.0, enabled=True, start_worker=True):
                created.append((rate, volume, enabled))
                self.enabled = enabled

            def announce_counts(self, counts):
                pass

            def restart(self):
                pass

            def set_volume(self, volume):
                pass

        with mock.patch.object(audio_alert, "VoiceAlert", RecordingVoice), \
                mock.patch.object(audio_alert, "_VOICE_AVAILABLE", True):
            AudioAlert(
                sounds_dir=self.tmp,
                backend=FakeAudioBackend(),
                voice=None,
                start_worker=False,
            )

        self.assertEqual(created, [(165, 0.7, True)])

    def test_ui_slider_handler_sets_the_voice_volume(self):
        audio = self.make_audio()
        ui = object.__new__(UIScadaMonitor)
        ui._audio = audio
        ui.lbl_voice_vol_pct = mock.Mock()

        ui._on_voice_volume_change(0.4)

        self.assertEqual(audio.get_voice_volume(), 0.4)
        ui.lbl_voice_vol_pct.configure.assert_called_once_with(text="40%")

    def test_voice_volume_does_not_lower_the_alert_volumes(self):
        """Âm lượng giọng đọc RIÊNG: không nhân vào còi / tiếng cảnh báo cổng."""
        audio = self.make_audio()
        audio.set_voice_volume(0.2)

        self.assertEqual(audio._effective_volume(TYPE_NODE), 1.0)
        self.assertEqual(audio._effective_volume(TYPE_INTERFACE), 1.0)

    def test_recovery_volume_is_not_multiplied_below_the_other_types(self):
        """Tiếng PHỤC HỒI không bị nhân xuống thấp hơn các loại cảnh báo khác."""
        audio = self.make_audio()

        self.assertEqual(
            audio._effective_volume(TYPE_UP),
            audio._effective_volume(TYPE_NODE),
        )
        self.assertEqual(
            audio._effective_volume(TYPE_UP),
            audio._effective_volume(TYPE_INTERFACE),
        )


if __name__ == "__main__":
    unittest.main()
