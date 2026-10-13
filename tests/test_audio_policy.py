"""tests/test_audio_policy.py — chính sách phát âm thanh (thuần logic, backend giả)."""

import os
import shutil
import tempfile
import unittest

from alerts.audio_alert import (
    AudioAlert,
    TYPE_INTERFACE,
    TYPE_NODE,
    TYPE_SDH_DOWN,
    TYPE_SDH_STUCK,
    TYPE_UP,
)
from alerts.voice_alert import VoiceAlert, build_announcement

A = (TYPE_NODE, "core-01")
B = (TYPE_NODE, "core-02")
C = (TYPE_NODE, "core-03")


class FakeBackend:
    """Backend giả — không chạm API Windows."""

    def __init__(self, play_ok: bool = True):
        self.play_ok = play_ok
        self.plays = []      # (path, loop, volume)
        self.beeps = []      # (freq, ms)
        self.stops = 0
        self.purges = 0

    def play_file(self, path, loop=False, volume=1.0):
        self.plays.append((path, loop, volume))
        return self.play_ok

    def stop_file(self):
        self.stops += 1

    def beep(self, freq, ms):
        self.beeps.append((freq, ms))

    def purge(self):
        self.purges += 1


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

    # ── 2 ──
    def test_interface_warning_respects_min_gap(self):
        clock = FakeClock()
        audio = self.make_audio(clock=clock)

        audio.notify([(TYPE_INTERFACE, "SW-1")], ())
        self.assertEqual(audio.pending_commands(), [("warning", TYPE_INTERFACE)])

        clock.advance(5.0)
        audio.notify([(TYPE_INTERFACE, "SW-2")], ())
        self.assertEqual(audio.pending_commands(), [])

        clock.advance(4.0)   # tổng 9s > 8s
        audio.notify([(TYPE_INTERFACE, "SW-3")], ())
        self.assertEqual(audio.pending_commands(), [("warning", TYPE_INTERFACE)])

    # ── 3 ──
    def test_critical_events_start_single_siren_and_no_warning(self):
        audio = self.make_audio()
        events = [(TYPE_NODE, "A"), (TYPE_NODE, "B"), (TYPE_INTERFACE, "X")]

        audio.notify(events, {A, B})

        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

    # ── 4 ──
    def test_sync_active_then_last_recovery_stops_then_chimes(self):
        audio = self.make_audio()
        audio.notify([(TYPE_NODE, "A"), (TYPE_NODE, "B")], {A, B})
        self.assertEqual(audio.pending_commands(), [("siren", TYPE_NODE)])

        audio.sync_active({B})
        self.assertEqual(audio.pending_commands(), [])

        audio.notify([(TYPE_UP, "B")], ())
        self.assertEqual(audio.pending_commands(), [("stop",), ("chime", TYPE_UP)])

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
        self.assertEqual(audio.pending_commands(), [("stop",)])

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
    def test_warning_sequence_plays_three_times_and_aborts_on_stop(self):
        audio = self.make_audio(with_files=("interface_down.mp3",))
        audio._warning_gap = 0

        audio._run_command(("warning", TYPE_INTERFACE))
        self.assertEqual(len(self.backend.plays), 3)

        backend = FakeBackend()
        audio2 = self.make_audio(backend=backend, with_files=("interface_down.mp3",))
        audio2._warning_gap = 0
        audio2._cmd_queue.put(("stop",))

        audio2._run_command(("warning", TYPE_INTERFACE))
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


if __name__ == "__main__":
    unittest.main()
