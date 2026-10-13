"""tests/test_audio_state.py — trạng thái còi theo sự cố nghiêm trọng (trigger tương thích)."""

import tempfile
import unittest

from alerts.audio_alert import AudioAlert, TYPE_NODE, TYPE_UP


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

        self.audio.trigger(TYPE_NODE, "CORE-02")
        self.assertEqual(self.audio.pending_commands(), [])

        self.audio.trigger(TYPE_UP, "CORE-01")
        self.assertEqual(self.audio.pending_commands(), [])

        self.audio.trigger(TYPE_UP, "CORE-02")
        self.assertEqual(self.audio.pending_commands(), [("stop",), ("chime", TYPE_UP)])

    def test_keep_siren_recovery_only_announces(self):
        self.audio.trigger(TYPE_NODE, "CORE-01")
        self.audio.pending_commands()

        self.audio.trigger(TYPE_UP, "CORE-01", allow_recovery_sound=False)
        self.assertEqual(self.audio.pending_commands(), [])
        self.assertEqual(self.voice.calls[-1], {TYPE_UP: 1})


if __name__ == "__main__":
    unittest.main()
