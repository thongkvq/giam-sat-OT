"""tests/test_audio_state.py — trạng thái còi theo sự cố nghiêm trọng (trigger tương thích)."""

import tempfile
import unittest

from alerts.audio_alert import (
    AudioAlert,
    TYPE_MONITOR_LOST,
    TYPE_MONITOR_UP,
    TYPE_NODE,
    TYPE_UP,
)


class FakeBackend:
    def __init__(self):
        self.plays = []
        self.stops = 0

    def play_file(self, path, loop=False, volume=1.0):
        self.plays.append((path, loop))
        return True

    def stop_file(self):
        self.stops += 1

    def beep(self, freq, ms):
        pass

    def purge(self):
        pass


class FakeVoice:
    def __init__(self):
        self.enabled = True
        self.calls = []

    def announce_counts(self, counts):
        self.calls.append(dict(counts))

    def restart(self):
        pass

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)

    def set_rate(self, rate):
        pass


class AudioStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.backend = FakeBackend()
        self.voice = FakeVoice()
        self.audio = AudioAlert(
            sounds_dir=self.tmp.name,
            backend=self.backend,
            voice=self.voice,
            start_worker=False,
        )

    def test_recovery_only_stops_after_last_critical_node(self):
        self.audio.trigger(TYPE_NODE, "CORE-01")
        self.assertEqual(self.audio.pending_commands(), [("siren", TYPE_NODE)])

        # Còi ĐANG hú cho CORE-01 nên lượt NODE_DOWN của CORE-02 không sinh lệnh còi
        # nào; chính sách "thà kêu thừa còn hơn im" thêm ĐÚNG MỘT chuỗi 3 tiếng cảnh
        # báo (trước đây lượt này im hoàn toàn).
        self.audio.trigger(TYPE_NODE, "CORE-02")
        self.assertEqual(self.audio.pending_commands(), [("warning", TYPE_NODE)])

        self.audio.trigger(TYPE_UP, "CORE-01")
        self.assertEqual(self.audio.pending_commands(), [("chime", TYPE_UP)])

        self.audio.trigger(TYPE_UP, "CORE-02")
        self.assertEqual(self.audio.pending_commands(), [("stop_siren",), ("chime", TYPE_UP)])

    def test_keep_siren_recovery_only_announces(self):
        self.audio.trigger(TYPE_NODE, "CORE-01")
        self.audio.pending_commands()

        self.audio.trigger(TYPE_UP, "CORE-01", allow_recovery_sound=False)
        self.assertEqual(self.audio.pending_commands(), [])
        self.assertEqual(self.voice.calls[-1], {TYPE_UP: 1})

    def test_monitor_lost_warns_without_touching_the_siren(self):
        self.audio.trigger(TYPE_NODE, "CORE-01")
        self.assertEqual(self.audio.pending_commands(), [("siren", TYPE_NODE)])

        self.audio.trigger(TYPE_MONITOR_LOST, "Giám sát SolarWinds")

        self.assertEqual(self.audio.pending_commands(), [("warning", TYPE_MONITOR_LOST)])
        self.assertEqual(self.voice.calls[-1], {TYPE_MONITOR_LOST: 1})
        self.assertTrue(self.audio.siren_active)          # còi Node vẫn hú
        self.assertEqual(self.audio._silenced, set())

    def test_monitor_up_is_a_recovery_chime_and_keeps_the_node_siren(self):
        self.audio.trigger(TYPE_NODE, "CORE-01")
        self.audio.pending_commands()

        self.audio.trigger(TYPE_MONITOR_UP, "Giám sát SolarWinds")

        self.assertEqual(self.audio.pending_commands(), [("chime", TYPE_MONITOR_UP)])
        self.assertEqual(self.voice.calls[-1], {TYPE_MONITOR_UP: 1})
        self.assertTrue(self.audio.siren_active)


if __name__ == "__main__":
    unittest.main()
