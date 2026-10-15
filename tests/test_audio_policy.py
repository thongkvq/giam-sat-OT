"""tests/test_audio_policy.py — chính sách phát âm thanh (thuần logic, backend giả).

Chính sách hiện hành: KHÔNG nuốt tiếng. Mỗi lượt có sự cố cổng ⇒ đúng một lệnh
("warning", …) kể cả khi còi đang hú; mỗi lượt có phục hồi ⇒ đúng một lệnh
("chime", …) kể cả khi còi đang hú; không còn khoảng cách tối thiểu. Chuỗi 3 tiếng
cảnh báo chạy bằng lịch hẹn giờ trong luồng AudioPlayer nên lệnh đến giữa chừng
được thi hành NGAY mà chuỗi vẫn phát đủ 3 tiếng; chỉ ("stop",) mới huỷ phần còn lại.
"""

import ctypes
import os
import shutil
import sys
import tempfile
import time
import types
import unittest

from alerts.audio_alert import (
    AudioAlert,
    _WindowsAudioBackend,
    TYPE_INTERFACE,
    TYPE_MONITOR_LOST,
    TYPE_MONITOR_UP,
    TYPE_NODE,
    TYPE_SDH_DOWN,
    TYPE_SDH_STUCK,
    TYPE_UP,
)
from alerts.voice_alert import VoiceAlert, build_announcement
from filters.event_filter import normalize_node_key

A = (TYPE_NODE, "core-01")
B = (TYPE_NODE, "core-02")
C = (TYPE_NODE, "core-03")

# Câu thật của SolarWinds: node là CẢ CÂU, không phải tên trạm.
NODE_DOWN_A = "Node core-01 is Down."
NODE_DOWN_B = "Node core-02 has stopped responding (Request Timed Out)"


class FakeBackend:
    """Backend giả — không chạm API Windows. Ghi lại (path, loop, volume, channel)."""

    def __init__(self, play_ok: bool = True):
        self.play_ok = play_ok
        self.plays = []      # (path, loop, volume, channel)
        self.beeps = []      # (freq, ms)
        self.stops = 0       # số lần stop_file() (dừng TẤT CẢ kênh)
        self.purges = 0
        self.siren_stops = 0

    def play_file(self, path, loop=False, volume=1.0, channel="one_shot"):
        self.plays.append((path, loop, volume, channel))
        return self.play_ok

    def stop_file(self):
        self.stops += 1

    def stop_siren(self):
        self.siren_stops += 1

    def stop_channel(self, channel):
        if channel == "siren":
            self.siren_stops += 1
        else:
            self.stops += 1

    def beep(self, freq, ms):
        self.beeps.append((freq, ms))

    def purge(self):
        self.purges += 1

    def channels(self):
        return {play[3] for play in self.plays}

    def paths(self):
        return [os.path.basename(play[0]) if play[0] else "" for play in self.plays]


class ExplodingBackend(FakeBackend):
    """Backend giả ném exception ở LẦN GỌI `play_file` ĐẦU, các lần sau bình thường."""

    def __init__(self):
        super().__init__()
        self.exploded = False

    def play_file(self, path, loop=False, volume=1.0, channel="one_shot"):
        if not self.exploded:
            self.exploded = True
            raise RuntimeError("backend vỡ ở lần phát đầu")
        return super().play_file(path, loop=loop, volume=volume, channel=channel)


class FakeVoice:
    """Đối tượng giọng nói giả."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self.calls = []
        self.restarts = 0
        self.rates = []
        self.volumes = []

    def announce_counts(self, counts):
        self.calls.append(dict(counts))

    def restart(self):
        self.restarts += 1

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)

    def set_rate(self, rate):
        self.rates.append(rate)

    def set_volume(self, volume):
        self.volumes.append(volume)


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float):
        self.now += seconds


def wait_until(predicate, timeout: float = 3.0, interval: float = 0.005) -> bool:
    """Chờ tối đa `timeout` giây cho tới khi `predicate()` đúng."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def wait_for_play_count(backend, path_name: str, expected: int, timeout: float = 4.0) -> bool:
    """Chờ tới khi `path_name` đã được phát `expected` lần VÀ số lần phát đứng yên
    (tránh đọc đúng lúc lần phát thứ `expected` vừa xong nhưng lần thừa chưa lộ)."""
    if not wait_until(lambda: backend.paths().count(path_name) >= expected, timeout=timeout):
        return False
    time.sleep(0.3)
    return backend.paths().count(path_name) == expected


class FakeWinMM:
    """Giả `ctypes.windll.winmm` — ghi lại TỪNG chuỗi lệnh MCI."""

    def __init__(self):
        self.commands = []
        self.open_failures = set()
        self.playing = {}        # alias → True/False (mô phỏng "status <alias> mode")

    def mciSendStringW(self, command, buffer, length, handle):
        self.commands.append(command)
        if command.startswith("open "):
            alias = command.rsplit("alias ", 1)[-1].strip()
            path = command.split('"')[1] if '"' in command else ""
            if path in self.open_failures:
                return 266            # MCIERR_DEVICE_OPEN
            self.playing[alias] = True
            return 0
        if command.startswith("play "):
            alias = command.split()[1]
            self.playing[alias] = True
            return 0
        if command.startswith("status "):
            alias = command.split()[1]
            mode = "playing" if self.playing.get(alias) else "stopped"
            if buffer:
                buffer.value = mode
            return 0
        if command.startswith("close "):
            alias = command.split()[1]
            self.playing.pop(alias, None)
            return 0
        if command.startswith("stop "):
            self.playing[command.split()[1]] = False
            return 0
        return 0    # setaudio …, pause …


class AudioPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sounds = self.tmp.name

    def make_audio(self, clock=None, backend=None, voice=None, with_files=()):
        for name in with_files:
            with open(os.path.join(self.sounds, name), "wb") as fh:
                fh.write(b"RIFF")
        self.backend = backend if backend is not None else FakeBackend()
        self.voice = voice if voice is not None else FakeVoice()
        audio = AudioAlert(
            sounds_dir=self.sounds,
            backend=self.backend,
            voice=self.voice,
            start_worker=False,
        )
        if clock is not None:
            audio._clock = clock
        return audio

    # ── 1 ──
    def test_interface_burst_makes_one_warning_and_one_announcement(self):
        audio = self.make_audio()
        events = [(TYPE_INTERFACE, f"SW-{i}") for i in range(20)]

        audio.notify(events, ())

        self.assertEqual(audio.pending_commands(), [("warning", TYPE_INTERFACE)])
        self.assertEqual(self.voice.calls, [{TYPE_INTERFACE: 20}])

    # ── 2 (chính sách mới: không còn khoảng cách tối thiểu) ──
    def test_three_close_interface_turns_each_queue_one_warning(self):
        clock = FakeClock()
        audio = self.make_audio(clock=clock)

        audio.notify([(TYPE_INTERFACE, "SW-1")], ())
        clock.advance(0.4)
        audio.notify([(TYPE_INTERFACE, "SW-2")], ())
        clock.advance(0.4)
        audio.notify([(TYPE_INTERFACE, "SW-3")], ())

        self.assertEqual(audio.pending_commands(), [
            ("warning", TYPE_INTERFACE),
            ("warning", TYPE_INTERFACE),
            ("warning", TYPE_INTERFACE),
        ])

    def test_close_recovery_turns_each_queue_one_chime(self):
        clock = FakeClock()
        audio = self.make_audio(clock=clock)

        audio.notify([(TYPE_UP, "CORE-01")], ())
        clock.advance(0.2)
        audio.notify([(TYPE_UP, "CORE-02")], ())

        self.assertEqual(audio.pending_commands(), [("chime", TYPE_UP), ("chime", TYPE_UP)])

    def test_interface_down_turn_while_siren_howls_keeps_siren_and_warns(self):
        """(a) Còi Node Down đang hú: lượt có INTERFACE_DOWN vẫn phải có tiếng riêng."""
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, "core-01")], {A})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

        audio.notify([(TYPE_INTERFACE, "SW-01")], {A})

        self.assertEqual(audio.pending_commands(), [("warning", TYPE_INTERFACE)])
        self.assertEqual(audio._siren_type, TYPE_NODE)   # còi KHÔNG bị dừng / phát lại
        self.assertTrue(audio.siren_active)

    def test_recovery_turn_while_siren_howls_still_chimes(self):
        """(b) Còi đang hú, lượt có phục hồi của trạm KHÁC ⇒ vẫn có tiếng phục hồi."""
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, "core-01")], {A})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

        audio.notify([(TYPE_UP, "SW-99", "INTERFACE_UP")], {A})

        self.assertEqual(audio.pending_commands(), [("chime", "INTERFACE_UP")])
        self.assertEqual(audio._siren_type, TYPE_NODE)

    def test_turn_with_both_interface_down_and_recovery_plays_both(self):
        audio = self.make_audio()

        audio.notify([(TYPE_INTERFACE, "SW-01"), (TYPE_UP, "SW-02", "INTERFACE_UP")], ())

        self.assertEqual(audio.pending_commands(),
                         [("warning", TYPE_INTERFACE), ("chime", "INTERFACE_UP")])

    def test_muted_turn_plays_nothing(self):
        audio = self.make_audio()
        audio.set_event_muted(TYPE_INTERFACE, True)
        audio.set_event_muted(TYPE_UP, True)

        audio.notify([(TYPE_INTERFACE, "SW-01"), (TYPE_UP, "SW-02")], ())

        self.assertEqual(audio.pending_commands(), [])
        self.assertEqual(self.voice.calls, [])

    # ── 3 ──
    def test_critical_events_start_single_siren(self):
        audio = self.make_audio()
        events = [(TYPE_NODE, "A"), (TYPE_NODE, "B")]

        audio.notify(events, {A, B})

        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

    def test_critical_turn_with_interface_down_also_warns(self):
        """Lượt vừa có Node Down vừa có Interface Down: còi + tiếng cảnh báo cổng."""
        audio = self.make_audio()
        events = [(TYPE_NODE, "A"), (TYPE_NODE, "B"), (TYPE_INTERFACE, "X")]

        audio.notify(events, {A, B})

        self.assertEqual(audio.pending_commands(),
                         [("siren", TYPE_NODE), ("warning", TYPE_INTERFACE)])

    # ── 4 ──
    def test_sync_active_then_last_recovery_stops_then_chimes(self):
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, "A"), (TYPE_NODE, "B")], {A, B})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

        audio.sync_active({B})
        self.assertEqual(audio.pending_commands(), [])

        audio.notify([(TYPE_UP, "B")], ())
        self.assertEqual(audio.pending_commands(), [("stop_siren",), ("chime", TYPE_UP)])

    # ── 5 ──
    def test_kill_switch_silences_existing_but_new_incident_restarts_siren(self):
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, "A")], {A})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

        audio.kill_switch()
        self.assertIn(("stop",), audio.pending_commands())

        audio.sync_active({A})
        self.assertEqual(audio.pending_commands(), [])

        audio.notify([(TYPE_NODE, "C")], {A, C})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

    # ── 6 ──
    def test_siren_type_follows_priority(self):
        audio = self.make_audio()
        sdh = (TYPE_SDH_DOWN, "sdh-1")

        audio.notify([(TYPE_SDH_DOWN, "sdh-1")], {sdh})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_SDH_DOWN)])

        audio.notify([(TYPE_NODE, "A")], {sdh, A})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

    # ── 7 ──
    def test_muting_siren_type_stops_and_unmuting_restarts(self):
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, "A")], {A})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

        audio.set_event_muted(TYPE_NODE, True)
        self.assertEqual(audio.pending_commands(), [("stop_siren",)])

        audio.set_event_muted(TYPE_NODE, False)
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

    # ── 8 ──
    def test_build_announcement(self):
        self.assertEqual(build_announcement({}), "")
        self.assertEqual(build_announcement({TYPE_NODE: 1}), "Node down.")
        self.assertEqual(
            build_announcement({TYPE_INTERFACE: 5, TYPE_NODE: 2, TYPE_UP: 1}),
            "2 nodes down. 5 interfaces down. Node up.",
        )
        self.assertEqual(
            build_announcement({TYPE_SDH_STUCK: 3}), "S D H screen frozen."
        )
        self.assertEqual(build_announcement({TYPE_NODE: 0}), "")
        self.assertEqual(build_announcement({TYPE_SDH_DOWN: 1}), "S D H down.")
        self.assertEqual(build_announcement({TYPE_UP: 4}), "4 nodes up.")
        self.assertEqual(build_announcement({"INTERFACE_UP": 1}), "Interface up.")
        self.assertEqual(
            build_announcement({"INTERFACE_UP": 3, TYPE_UP: 1, "SDH_UP": 1, "SDH_SCREEN_UP": 1}),
            "Node up. 3 interfaces up. S D H up. S D H screen restored.",
        )

    def test_recovery_voice_says_what_recovered(self):
        audio = self.make_audio()
        audio.notify([
            (TYPE_UP, "CORE-01", "NODE_UP"),
            (TYPE_UP, "SW-05", "INTERFACE_UP"),
            (TYPE_UP, "SW-06", "INTERFACE_UP"),
            (TYPE_INTERFACE, "SW-07"),
        ], set())

        self.assertEqual(self.voice.calls[-1], {"NODE_UP": 1, "INTERFACE_UP": 2, TYPE_INTERFACE: 1})

    def test_muting_recovery_silences_every_recovery_voice(self):
        audio = self.make_audio()
        audio.set_event_muted(TYPE_UP, True)
        audio.notify([(TYPE_UP, "SW-05", "INTERFACE_UP")], set())

        self.assertEqual(self.voice.calls, [])

    def test_sapi_rate_scale(self):
        from alerts.voice_alert import sapi_rate
        self.assertEqual((sapi_rate(157), sapi_rate(175), sapi_rate(120)), (0, 1, -3))
        self.assertEqual((sapi_rate(10000), sapi_rate(1)), (10, -10))

    # ── 9 ──
    def test_voice_merges_pending_counts_into_one_sentence(self):
        voice = VoiceAlert(enabled=True, start_worker=False)
        voice.enabled = True   # máy không có pyttsx3 (Linux) → bật tay cho test

        voice.announce_counts({TYPE_NODE: 1})
        voice.announce_counts({TYPE_INTERFACE: 2})

        self.assertEqual(voice._take_pending_text(), "Node down. 2 interfaces down.")
        self.assertEqual(voice._take_pending_text(), "")

    # ── 10 ──
    def test_warning_sequence_plays_three_times_and_stop_cancels_pending(self):
        audio = self.make_audio(with_files=("interface_down.mp3",))
        audio._warning_gap = 0.0

        audio._start_warning_sequence(TYPE_INTERFACE)
        self.assertEqual(len(self.backend.plays), 3)

        backend = FakeBackend()
        audio2 = self.make_audio(backend=backend, with_files=("interface_down.mp3",))
        audio2._warning_gap = 0.0
        audio2._cmd_queue.put(("stop",))

        audio2._start_warning_sequence(TYPE_INTERFACE)
        self.assertLess(len(backend.plays), 3)
        self.assertGreaterEqual(backend.stops, 1)

    # ── 11 ──
    def test_sound_for_falls_back_to_node_down(self):
        def fresh_dir(names):
            path = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, path, ignore_errors=True)
            for name in names:
                with open(os.path.join(path, name), "wb") as fh:
                    fh.write(b"RIFF")
            return path

        only_node = fresh_dir(("node_down.mp3",))
        audio = AudioAlert(sounds_dir=only_node, backend=FakeBackend(),
                           voice=FakeVoice(), start_worker=False)
        self.assertEqual(audio._sound_for(TYPE_SDH_DOWN),
                         os.path.join(only_node, "node_down.mp3"))

        both = fresh_dir(("node_down.mp3", "sdh_down.mp3"))
        audio = AudioAlert(sounds_dir=both, backend=FakeBackend(),
                           voice=FakeVoice(), start_worker=False)
        self.assertEqual(audio._sound_for(TYPE_SDH_DOWN),
                         os.path.join(both, "sdh_down.mp3"))

        empty = fresh_dir(())
        audio = AudioAlert(sounds_dir=empty, backend=FakeBackend(),
                           voice=FakeVoice(), start_worker=False)
        self.assertIsNone(audio._sound_for(TYPE_SDH_STUCK))

    # ── 12 ──
    def test_adopt_silenced_gives_no_command_and_keeps_recovery_chime(self):
        audio = self.make_audio()

        audio.adopt_silenced({A})
        self.assertEqual(audio.pending_commands(), [])

        audio.notify([(TYPE_UP, "X")], {A})
        self.assertEqual(audio.pending_commands(), [("chime", TYPE_UP)])

    # ── 13 ──
    def test_adopt_silenced_new_incident_restarts_siren(self):
        audio = self.make_audio()
        audio.adopt_silenced({A})

        audio.notify([(TYPE_NODE, "B")], {A, B})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

    # ── 14 ──
    def test_siren_active_property_follows_siren_state(self):
        audio = self.make_audio()
        self.assertFalse(audio.siren_active)

        audio.notify([(TYPE_NODE, "A")], {A})
        self.assertTrue(audio.siren_active)

        audio.kill_switch()
        self.assertFalse(audio.siren_active)

        audio.notify([(TYPE_NODE, "B")], {A, B})
        self.assertTrue(audio.siren_active)

        audio.sync_active(set())
        self.assertFalse(audio.siren_active)

    # ── 15: MỖI lần rớt MỚI của trạm đã bị kill switch tắt tiếng ⇒ còi hú LẠI ──
    def test_new_node_down_after_kill_switch_honks_again(self):
        """(a) Kill switch tắt tiếng sự cố đang có; lượt NODE_DOWN MỚI của chính
        trạm đó (sự cố cũ chưa đóng, active vẫn {A}) phải hú còi lại."""
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, NODE_DOWN_A)], {A})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

        audio.kill_switch()
        self.assertIn(("stop",), audio.pending_commands())
        self.assertFalse(audio.siren_active)

        audio.notify([(TYPE_NODE, NODE_DOWN_A)], {A})

        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])
        self.assertTrue(audio.siren_active)
        self.assertNotIn(A, audio._silenced)

    def test_kill_switch_keeps_silence_for_interface_and_other_station(self):
        """(b) Sau kill switch: sự cố cổng và phục hồi của trạm KHÁC không gỡ tắt
        tiếng của trạm đang bị tắt tiếng ⇒ không có lệnh còi nào."""
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, NODE_DOWN_A)], {A})
        audio.pending_commands()
        audio.kill_switch()
        audio.pending_commands()

        audio.notify([(TYPE_INTERFACE, "SW-99")], {A})
        self.assertEqual(audio.pending_commands(), [("warning", TYPE_INTERFACE)])

        audio.notify([(TYPE_UP, "SW-98", "INTERFACE_UP")], {A})
        self.assertEqual(audio.pending_commands(), [("chime", "INTERFACE_UP")])

        self.assertIn(A, audio._silenced)
        self.assertFalse(audio.siren_active)

    def test_new_node_down_unlocks_only_its_own_station(self):
        """(c) A và B cùng bị tắt tiếng: lượt NODE_DOWN MỚI của B chỉ gỡ khoá của B."""
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, NODE_DOWN_A), (TYPE_NODE, NODE_DOWN_B)], {A, B})
        audio.pending_commands()
        audio.kill_switch()
        audio.pending_commands()
        self.assertEqual(audio._silenced, {A, B})

        audio.notify([(TYPE_NODE, NODE_DOWN_B)], {A, B})

        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])
        self.assertIn(A, audio._silenced)
        self.assertNotIn(B, audio._silenced)

    def test_adopted_incident_stays_silent_until_a_new_node_down(self):
        """(d) Sự cố cũ nạp lúc mở app vẫn im; chỉ NODE_DOWN MỚI mới hú còi."""
        audio = self.make_audio()

        audio.adopt_silenced({A})
        audio.sync_active({A})

        self.assertEqual(audio.pending_commands(), [])
        self.assertFalse(audio.siren_active)
        self.assertIn(A, audio._silenced)

        audio.notify([(TYPE_NODE, NODE_DOWN_A)], {A})

        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])
        self.assertTrue(audio.siren_active)

    def test_sdh_down_after_kill_switch_stays_silent(self):
        """(e) SDH giữ nguyên hành vi: kill switch im cho tới khi sự cố đóng."""
        for sdh_type in (TYPE_SDH_DOWN, TYPE_SDH_STUCK):
            with self.subTest(sdh_type=sdh_type):
                sdh = (sdh_type, "sdh-1")
                audio = self.make_audio()
                audio.notify([(sdh_type, "sdh-1")], {sdh})
                self.assertEqual(audio.pending_commands(), [("siren", sdh_type)])

                audio.kill_switch()
                audio.pending_commands()

                audio.notify([(sdh_type, "sdh-1")], {sdh})

                self.assertEqual(audio.pending_commands(), [])
                self.assertFalse(audio.siren_active)
                self.assertIn(sdh, audio._silenced)

    # ── 16: FILE CẢNH BÁO HỎNG ⇒ VẪN ĐỦ 3 TIẾNG (beep dự phòng) ──
    def test_warning_file_failure_falls_back_to_three_beeps(self):
        """(1) play_file trả False (thiếu file / MCI mở lỗi) ⇒ mỗi tiếng cảnh báo rơi
        về beep 900 Hz: chuỗi 3 tiếng KHÔNG được im."""
        audio = self.make_audio(backend=FakeBackend(play_ok=False),
                                with_files=("interface_down.mp3",))
        audio._warning_gap = 0.0

        audio._start_warning_sequence(TYPE_INTERFACE)

        self.assertEqual(self.backend.beeps, [(900, 300)] * 3)
        self.assertEqual(len(self.backend.plays), 3)     # có thử phát, nhưng hỏng cả 3

    def test_warning_without_sound_file_falls_back_to_beeps(self):
        """(1b) Không có file cảnh báo (path None) ⇒ beep dự phòng cho cả 3 tiếng."""
        audio = self.make_audio()                        # sounds_dir rỗng
        audio._warning_gap = 0.0

        audio._start_warning_sequence(TYPE_INTERFACE)

        self.assertEqual(self.backend.beeps, [(900, 300)] * 3)
        self.assertEqual(self.backend.plays, [])

    # ── 17: SỰ CỐ NGHIÊM TRỌNG MỚI KHI CÒI ĐANG HÚ ⇒ đúng MỘT chuỗi cảnh báo ──
    def test_new_node_down_while_siren_howls_adds_one_warning(self):
        """(2a) Còi đang hú cho A; NODE_DOWN MỚI của B không sinh lệnh còi nào ⇒ phải
        có ĐÚNG MỘT lệnh ("warning", NODE_DOWN) để người trực biết có sự cố mới."""
        self.assertEqual((TYPE_NODE, normalize_node_key(NODE_DOWN_B)), B)
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, NODE_DOWN_A)], {A})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

        audio.notify([(TYPE_NODE, NODE_DOWN_B)], {A, B})

        self.assertEqual(audio.pending_commands(), [("warning", TYPE_NODE)])
        self.assertEqual(audio._siren_type, TYPE_NODE)   # còi KHÔNG bị dừng / phát lại
        self.assertTrue(audio.siren_active)

    def test_new_sdh_down_while_node_siren_howls_adds_one_warning(self):
        """(2b) Còi Node đang hú, SDH_DOWN mới ⇒ một lệnh ("warning", SDH_DOWN)."""
        sdh = (TYPE_SDH_DOWN, "sdh-1")
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, NODE_DOWN_A)], {A})
        audio.pending_commands()

        audio.notify([(TYPE_SDH_DOWN, "sdh-1")], {A, sdh})

        self.assertEqual(audio.pending_commands(), [("warning", TYPE_SDH_DOWN)])
        self.assertEqual(audio._siren_type, TYPE_NODE)

    def test_new_node_down_with_interface_down_makes_only_one_warning(self):
        """(2c) Lượt vừa có NODE_DOWN mới vừa có INTERFACE_DOWN (còi đang hú) ⇒ chỉ
        MỘT lệnh warning, không kêu hai chuỗi."""
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, NODE_DOWN_A)], {A})
        audio.pending_commands()

        audio.notify([(TYPE_NODE, NODE_DOWN_B), (TYPE_INTERFACE, "SW-01")], {A, B})

        self.assertEqual(audio.pending_commands(), [("warning", TYPE_INTERFACE)])

    def test_sdh_down_replay_after_kill_switch_adds_nothing(self):
        """(2d) SDH_DOWN phát lại sau kill switch (cùng khoá, vẫn trong _silenced)
        ⇒ không lệnh nào."""
        sdh = (TYPE_SDH_DOWN, "sdh-1")
        audio = self.make_audio()
        audio.notify([(TYPE_SDH_DOWN, "sdh-1")], {sdh})
        audio.pending_commands()

        audio.kill_switch()
        audio.pending_commands()

        audio.notify([(TYPE_SDH_DOWN, "sdh-1")], {sdh})

        self.assertEqual(audio.pending_commands(), [])
        self.assertFalse(audio.siren_active)

    def test_first_node_down_makes_siren_without_extra_warning(self):
        """(2e) NODE_DOWN đầu tiên (còi CHƯA hú) ⇒ chỉ lệnh còi, không thêm warning."""
        audio = self.make_audio()

        audio.notify([(TYPE_NODE, NODE_DOWN_A)], {A})

        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

    def test_muted_new_critical_while_siren_howls_adds_nothing(self):
        """(2f) Sự cố nghiêm trọng mới nhưng loại đó đang MUTE ⇒ không thêm tiếng nào."""
        sdh = (TYPE_SDH_DOWN, "sdh-1")
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, NODE_DOWN_A)], {A})
        audio.pending_commands()
        audio.set_event_muted(TYPE_SDH_DOWN, True)
        audio.pending_commands()

        audio.notify([(TYPE_SDH_DOWN, "sdh-1")], {A, sdh})

        self.assertEqual(audio.pending_commands(), [])

    # ── 18: start_worker=False ⇒ _enqueue KHÔNG dựng luồng ──
    def test_no_worker_is_started_when_start_worker_is_false(self):
        audio = self.make_audio()

        audio.notify([(TYPE_INTERFACE, "SW-01")], ())

        self.assertIsNone(audio._player_thread)
        self.assertEqual(audio.pending_commands(), [("warning", TYPE_INTERFACE)])

    # ── 19: MẤT GIÁM SÁT — MONITOR_LOST (cảnh báo) / MONITOR_UP (phục hồi) ──
    def test_monitor_lost_turn_warns_once_and_speaks(self):
        audio = self.make_audio()

        audio.notify([(TYPE_MONITOR_LOST, "Giám sát SolarWinds")], ())

        self.assertEqual(audio.pending_commands(), [("warning", TYPE_MONITOR_LOST)])
        self.assertEqual(self.voice.calls, [{TYPE_MONITOR_LOST: 1}])

    def test_monitor_lost_burst_makes_one_warning_for_the_turn(self):
        audio = self.make_audio()

        audio.notify([(TYPE_MONITOR_LOST, "A"), (TYPE_MONITOR_LOST, "B")], ())

        self.assertEqual(audio.pending_commands(), [("warning", TYPE_MONITOR_LOST)])
        self.assertEqual(self.voice.calls, [{TYPE_MONITOR_LOST: 2}])

    def test_monitor_lost_while_siren_howls_adds_only_a_warning(self):
        """Mất giám sát KHÔNG phải sự cố nghiêm trọng: không còi, không stop, không đụng _silenced."""
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, "core-01")], {A})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

        audio.notify([(TYPE_MONITOR_LOST, "Giám sát SolarWinds")], {A})

        self.assertEqual(audio.pending_commands(), [("warning", TYPE_MONITOR_LOST)])
        self.assertEqual(audio._siren_type, TYPE_NODE)
        self.assertTrue(audio.siren_active)
        self.assertEqual(audio._silenced, set())

    def test_monitor_lost_with_interface_down_plays_both_warnings(self):
        audio = self.make_audio()

        audio.notify([(TYPE_INTERFACE, "SW-01"), (TYPE_MONITOR_LOST, "Giám sát")], ())

        self.assertEqual(audio.pending_commands(),
                         [("warning", TYPE_INTERFACE), ("warning", TYPE_MONITOR_LOST)])

    def test_muted_monitor_lost_plays_nothing(self):
        audio = self.make_audio()
        audio.set_event_muted(TYPE_MONITOR_LOST, True)

        audio.notify([(TYPE_MONITOR_LOST, "Giám sát SolarWinds")], ())

        self.assertEqual(audio.pending_commands(), [])
        self.assertEqual(self.voice.calls, [])

    def test_monitor_lost_has_its_own_mute_and_volume(self):
        audio = self.make_audio()
        audio.set_event_volume(TYPE_MONITOR_LOST, 0.5)
        audio.set_event_volume(TYPE_INTERFACE, 0.25)

        self.assertFalse(audio.is_muted(TYPE_MONITOR_LOST))
        self.assertEqual(audio.get_event_volume(TYPE_MONITOR_LOST), 0.5)
        self.assertEqual(audio.get_event_volume(TYPE_INTERFACE), 0.25)

    def test_monitor_lost_sound_prefers_own_file_then_interface_down(self):
        def fresh_dir(names):
            path = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, path, ignore_errors=True)
            for name in names:
                with open(os.path.join(path, name), "wb") as fh:
                    fh.write(b"RIFF")
            return path

        both = fresh_dir(("monitor_lost.mp3", "interface_down.mp3"))
        audio = AudioAlert(sounds_dir=both, backend=FakeBackend(),
                           voice=FakeVoice(), start_worker=False)
        self.assertEqual(audio._sound_for(TYPE_MONITOR_LOST),
                         os.path.join(both, "monitor_lost.mp3"))

        only_port = fresh_dir(("interface_down.mp3",))
        audio = AudioAlert(sounds_dir=only_port, backend=FakeBackend(),
                           voice=FakeVoice(), start_worker=False)
        self.assertEqual(audio._sound_for(TYPE_MONITOR_LOST),
                         os.path.join(only_port, "interface_down.mp3"))

    def test_monitor_up_is_a_recovery_chime(self):
        audio = self.make_audio()

        audio.notify([(TYPE_MONITOR_UP, "Giám sát SolarWinds")], ())

        self.assertEqual(audio.pending_commands(), [("chime", TYPE_MONITOR_UP)])
        self.assertEqual(self.voice.calls, [{TYPE_MONITOR_UP: 1}])

    def test_monitor_up_is_taken_from_the_third_event_position_too(self):
        audio = self.make_audio()

        audio.notify([(TYPE_UP, "Giám sát SolarWinds", TYPE_MONITOR_UP)], ())

        self.assertEqual(audio.pending_commands(), [("chime", TYPE_MONITOR_UP)])
        self.assertEqual(self.voice.calls, [{TYPE_MONITOR_UP: 1}])

    def test_muting_recovery_also_silences_monitor_up(self):
        audio = self.make_audio()
        audio.set_event_muted(TYPE_UP, True)

        audio.notify([(TYPE_MONITOR_UP, "Giám sát SolarWinds")], ())

        self.assertEqual(audio.pending_commands(), [])
        self.assertEqual(self.voice.calls, [])

    def test_monitor_phrases_in_announcement(self):
        self.assertEqual(build_announcement({TYPE_MONITOR_LOST: 1}), "Monitoring lost.")
        self.assertEqual(build_announcement({TYPE_MONITOR_UP: 1}), "Monitoring restored.")
        self.assertEqual(build_announcement({TYPE_MONITOR_LOST: 3}), "Monitoring lost.")
        self.assertEqual(
            build_announcement({TYPE_NODE: 1, TYPE_MONITOR_LOST: 1,
                                TYPE_INTERFACE: 2, TYPE_MONITOR_UP: 1}),
            "Node down. 2 interfaces down. Monitoring lost. Monitoring restored.",
        )


class AudioWorkerTests(unittest.TestCase):
    """Luồng AudioPlayer thật: lịch hẹn giờ, không chặn, không huỷ tiếng của nhau."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name in ("interface_down.mp3", "node_down.mp3", "recovery.mp3"):
            with open(os.path.join(self.tmp.name, name), "wb") as fh:
                fh.write(b"RIFF")
        self.backend = FakeBackend()
        self.audio = AudioAlert(
            sounds_dir=self.tmp.name,
            backend=self.backend,
            voice=FakeVoice(),
            start_worker=True,
        )
        self.addCleanup(self.audio.stop_worker)
        self.audio._worker_poll = 0.01
        self.audio._warning_gap = 0.15

    def test_chime_mid_warning_still_plays_all_three_warnings_and_the_chime(self):
        """(d) Lệnh chime đến giữa chuỗi warning: chuỗi vẫn đủ 3 tiếng, chime vẫn kêu."""
        self.audio._cmd_queue.put(("warning", TYPE_INTERFACE))
        self.assertTrue(wait_until(lambda: self.backend.paths().count("interface_down.mp3") >= 1))

        # Chime chen vào GIỮA chuỗi (sau tiếng thứ nhất, trước tiếng thứ ba).
        self.audio._cmd_queue.put(("chime", "INTERFACE_UP"))
        self.assertTrue(wait_for_play_count(self.backend, "interface_down.mp3", 3))
        self.assertTrue(wait_until(lambda: self.backend.paths().count("recovery.mp3") == 1))

        self.assertEqual(self.backend.paths().count("interface_down.mp3"), 3)
        self.assertEqual(self.backend.paths().count("recovery.mp3"), 1)
        self.assertEqual(sorted((os.path.basename(item[0]), item[3]) for item in self.backend.plays),
                         [("interface_down.mp3", "one_shot")] * 3 + [("recovery.mp3", "one_shot")])

    def test_stop_mid_warning_cancels_pending_plays(self):
        """(e) ("stop",) giữa chuỗi ⇒ không còn lần phát nào sau đó."""
        self.audio._cmd_queue.put(("warning", TYPE_INTERFACE))
        self.assertTrue(wait_until(lambda: len(self.backend.plays) == 1))

        self.audio._cmd_queue.put(("stop",))
        stopped = wait_until(lambda: self.backend.stops >= 1)
        self.assertTrue(stopped)
        self.assertEqual(len(self.backend.plays), 1)

        time.sleep(0.6)     # đủ dài để 2 lần phát còn lại lộ ra nếu lịch chưa bị huỷ
        self.assertEqual(len(self.backend.plays), 1)
        self.assertGreaterEqual(self.backend.stops, 1)

    def test_siren_and_warning_play_on_different_channels(self):
        """Còi đang hú KHÔNG bị chuỗi cảnh báo cổng cắt: hai kênh chồng nhau."""
        self.audio._cmd_queue.put(("siren", TYPE_NODE))
        self.assertTrue(wait_until(lambda: self.backend.siren_stops >= 1))

        self.audio._cmd_queue.put(("warning", TYPE_INTERFACE))
        self.assertTrue(wait_for_play_count(self.backend, "interface_down.mp3", 3))

        self.assertEqual(self.backend.paths()[0], "node_down.mp3")
        self.assertEqual(self.backend.paths().count("interface_down.mp3"), 3)
        self.assertEqual(self.backend.stops, 0)          # không dừng TẤT CẢ kênh giữa chừng
        self.assertEqual(self.backend.siren_stops, 1)
        siren_plays = [play for play in self.backend.plays if play[3] == "siren"]
        self.assertEqual(len(siren_plays), 1)
        self.assertTrue(siren_plays[0][1])               # còi: play … repeat

    def test_node_close_stops_only_the_siren_channel(self):
        """(f) Sự cố node đóng lại ⇒ chỉ kênh còi dừng."""
        self.audio.notify([(TYPE_NODE, "A")], {A})
        self.assertTrue(wait_until(lambda: self.backend.siren_stops >= 1))

        self.audio._cmd_queue.put(("warning", TYPE_INTERFACE))
        self.assertTrue(wait_for_play_count(self.backend, "interface_down.mp3", 3))
        plays_before = len(self.backend.plays)

        self.audio.notify([], ())        # sự cố đã đóng → stop còi
        self.assertTrue(wait_until(lambda: self.backend.siren_stops >= 2))

        self.assertEqual(self.backend.stops, 0)                   # KHÔNG dừng tất cả kênh
        self.assertEqual(len(self.backend.plays), plays_before)   # tiếng một-lần không bị cắt

    def test_dead_worker_is_restarted_by_the_next_command(self):
        """(3) Luồng AudioPlayer đã chết ⇒ lệnh mới dựng lại luồng và backend vẫn nhận."""
        self.audio._running = False
        dead = self.audio._player_thread
        dead.join(timeout=2.0)
        self.assertFalse(dead.is_alive())

        self.audio.notify([(TYPE_INTERFACE, "SW-01")], ())

        self.assertIsNot(self.audio._player_thread, dead)
        self.assertTrue(self.audio._player_thread.is_alive())
        self.assertTrue(wait_for_play_count(self.backend, "interface_down.mp3", 3))

    def test_backend_exception_loses_no_following_command(self):
        """(4) play_file ném exception ở lần ĐẦU ⇒ tiếng đó rơi về beep, phần còn lại
        của chuỗi cảnh báo VẪN chạy và lệnh kế tiếp trong hàng đợi VẪN được thi hành."""
        backend = ExplodingBackend()
        audio = AudioAlert(sounds_dir=self.tmp.name, backend=backend,
                           voice=FakeVoice(), start_worker=True)
        self.addCleanup(audio.stop_worker)
        audio._worker_poll = 0.01
        audio._warning_gap = 0.15

        audio.notify([(TYPE_INTERFACE, "SW-01")], ())
        audio.notify([(TYPE_UP, "SW-02", "INTERFACE_UP")], ())

        self.assertTrue(wait_until(lambda: backend.paths().count("recovery.mp3") == 1))
        self.assertTrue(wait_for_play_count(backend, "interface_down.mp3", 2))
        self.assertEqual(backend.beeps, [(900, 300)])           # tiếng hỏng → beep dự phòng
        self.assertTrue(audio._player_thread.is_alive())

    # ── 19: chuỗi 3 tiếng lấy FILE THEO LOẠI của lệnh ──
    def make_audio_with(self, files):
        """Worker thật + backend giả với thư mục âm thanh chỉ có `files`."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name in files:
            with open(os.path.join(tmp.name, name), "wb") as fh:
                fh.write(b"RIFF")
        backend = FakeBackend()
        audio = AudioAlert(sounds_dir=tmp.name, backend=backend,
                           voice=FakeVoice(), start_worker=True)
        self.addCleanup(audio.stop_worker)
        audio._worker_poll = 0.01
        audio._warning_gap = 0.15
        return audio, backend

    def test_monitor_lost_warning_plays_its_own_file_three_times(self):
        audio, backend = self.make_audio_with(("monitor_lost.mp3", "interface_down.mp3"))

        audio._cmd_queue.put(("warning", TYPE_MONITOR_LOST))

        self.assertTrue(wait_for_play_count(backend, "monitor_lost.mp3", 3))
        self.assertEqual(backend.paths().count("interface_down.mp3"), 0)
        self.assertEqual(set(play[3] for play in backend.plays), {"one_shot"})

    def test_monitor_lost_warning_falls_back_to_the_port_warning_file(self):
        audio, backend = self.make_audio_with(("interface_down.mp3",))

        audio._cmd_queue.put(("warning", TYPE_MONITOR_LOST))

        self.assertTrue(wait_for_play_count(backend, "interface_down.mp3", 3))
        self.assertEqual(backend.beeps, [])

    def test_critical_warning_keeps_the_port_warning_sound(self):
        """NODE_DOWN (và SDH) lúc còi đang hú vẫn dùng tiếng cảnh báo cổng như trước."""
        audio, backend = self.make_audio_with(("node_down.mp3", "interface_down.mp3"))

        audio._cmd_queue.put(("warning", TYPE_NODE))

        self.assertTrue(wait_for_play_count(backend, "interface_down.mp3", 3))
        self.assertEqual(backend.paths().count("node_down.mp3"), 0)

    def test_two_warning_sequences_of_different_types_run_side_by_side(self):
        """Hai chuỗi khác loại (cổng + mất giám sát) không huỷ nhau: mỗi chuỗi đủ 3 tiếng."""
        audio, backend = self.make_audio_with(("monitor_lost.mp3", "interface_down.mp3"))

        audio._cmd_queue.put(("warning", TYPE_INTERFACE))
        self.assertTrue(wait_until(lambda: backend.paths().count("interface_down.mp3") >= 1))
        audio._cmd_queue.put(("warning", TYPE_MONITOR_LOST))

        self.assertTrue(wait_for_play_count(backend, "monitor_lost.mp3", 3))
        self.assertTrue(wait_for_play_count(backend, "interface_down.mp3", 3))

    def test_monitor_lost_warning_plays_while_the_siren_howls(self):
        """Còi Node đang hú: chuỗi mất giám sát vẫn đủ 3 tiếng, còi không bị dừng."""
        audio, backend = self.make_audio_with(("monitor_lost.mp3", "node_down.mp3"))

        audio.notify([(TYPE_NODE, "A")], {A})
        self.assertTrue(wait_until(lambda: backend.paths().count("node_down.mp3") == 1))

        audio.notify([(TYPE_MONITOR_LOST, "Giám sát SolarWinds")], {A})

        self.assertTrue(wait_for_play_count(backend, "monitor_lost.mp3", 3))
        self.assertEqual(backend.stops, 0)              # KHÔNG dừng tất cả kênh
        self.assertEqual(backend.siren_stops, 1)        # chỉ dừng còi lúc bật còi
        self.assertEqual(backend.paths().count("node_down.mp3"), 1)


@unittest.skipUnless(sys.platform == "win32", "MCI chỉ có trên Windows")
class WindowsBackendMciTests(unittest.TestCase):
    """Chuỗi lệnh MCI thật (cần Windows) — nhiều alias song song, dọn alias đã phát xong."""

    def setUp(self):
        self.fake = FakeWinMM()
        self._saved = ctypes.windll if hasattr(ctypes, "windll") else None
        # ctypes.windll.winmm → FakeWinMM (backend gọi ctypes.windll.winmm.mciSendStringW)
        setattr(ctypes, "windll", types.SimpleNamespace(winmm=self.fake))
        self.addCleanup(self._restore)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sounds = self.tmp.name
        for name in ("node_down.mp3", "interface_down.mp3", "recovery.mp3"):
            with open(os.path.join(self.sounds, name), "wb") as fh:
                fh.write(b"RIFF")
        self.backend = _WindowsAudioBackend(log=lambda message: None)

    def _restore(self):
        if self._saved is None:
            try:
                delattr(ctypes, "windll")
            except Exception:
                pass
        else:
            setattr(ctypes, "windll", self._saved)

    def path(self, name):
        return os.path.join(self.sounds, name)

    def opens(self):
        return [c for c in self.fake.commands if c.startswith("open ")]

    def aliases_opened(self):
        return [c.rsplit("alias ", 1)[-1] for c in self.opens()]

    def test_mp3_and_wav_both_go_through_mci(self):
        self.backend.play_file(self.path("node_down.mp3"), loop=True, channel="siren")
        with open(self.path("recovery.wav"), "wb") as fh:
            fh.write(b"RIFF")
        self.assertTrue(self.backend.play_file(self.path("recovery.wav"), channel="one_shot"))

        self.assertEqual(self.aliases_opened(), ["alert_siren", "alert_one_shot_1"])

    def test_first_one_shot_opens_its_own_alias(self):
        """Tiếng một-lần ĐẦU TIÊN phải mở được alias (không rơi về winsound)."""
        self.assertTrue(self.backend.play_file(self.path("recovery.mp3"), channel="one_shot"))

        self.assertEqual(self.aliases_opened(), ["alert_one_shot_1"])
        self.assertIn("play alert_one_shot_1 from 0", self.fake.commands)

    def test_siren_and_different_files_use_distinct_aliases_so_they_overlap(self):
        self.backend.play_file(self.path("node_down.mp3"), loop=True, channel="siren")
        self.backend.play_file(self.path("interface_down.mp3"), channel="one_shot")
        self.backend.play_file(self.path("recovery.mp3"), channel="one_shot")

        self.assertEqual(self.aliases_opened(),
                         ["alert_siren", "alert_one_shot_1", "alert_one_shot_2"])
        self.assertIn("play alert_siren from 0 repeat", self.fake.commands)
        # Mở tiếng một-lần KHÔNG được đóng còi hay tiếng một-lần của file khác.
        after_siren = self.fake.commands[self.fake.commands.index("play alert_siren from 0 repeat"):]
        self.assertNotIn("close alert_siren", after_siren)
        after_warning = self.fake.commands[self.fake.commands.index("play alert_one_shot_1 from 0"):]
        self.assertNotIn("close alert_one_shot_1", after_warning)
        self.assertTrue(all(self.fake.playing[a] for a in
                            ("alert_siren", "alert_one_shot_1", "alert_one_shot_2")))

    def test_same_file_restarts_on_its_own_alias(self):
        """Chuỗi 3 tiếng cảnh báo: cùng file ⇒ cùng alias, phát lại từ đầu."""
        for _ in range(3):
            self.backend.play_file(self.path("interface_down.mp3"), channel="one_shot")

        self.assertEqual(self.aliases_opened(), ["alert_one_shot_1"] * 3)
        self.assertEqual(self.fake.commands.count("play alert_one_shot_1 from 0"), 3)

    def test_stop_siren_closes_only_the_siren_alias(self):
        self.backend.play_file(self.path("node_down.mp3"), loop=True, channel="siren")
        self.backend.play_file(self.path("recovery.mp3"), channel="one_shot")
        before = len(self.fake.commands)

        self.backend.stop_siren()

        self.assertEqual(self.fake.commands[before:], ["stop alert_siren", "close alert_siren"])

    def test_stop_file_closes_every_alias(self):
        self.backend.play_file(self.path("node_down.mp3"), loop=True, channel="siren")
        self.backend.play_file(self.path("recovery.mp3"), channel="one_shot")
        self.backend.play_file(self.path("interface_down.mp3"), channel="one_shot")
        before = len(self.fake.commands)

        self.backend.stop_file()

        closed = [c for c in self.fake.commands[before:] if c.startswith("close ")]
        self.assertEqual(sorted(closed), ["close alert_one_shot_1", "close alert_one_shot_2",
                                          "close alert_siren"])

    def test_open_failure_reports_false_for_mci(self):
        self.fake.open_failures.add(self.path("recovery.mp3"))

        self.assertFalse(self.backend._play_mci(self.path("recovery.mp3"), channel="one_shot"))


if __name__ == "__main__":
    unittest.main()
