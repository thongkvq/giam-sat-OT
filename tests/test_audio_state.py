import unittest

from alerts.audio_alert import AudioAlert, TYPE_NODE, TYPE_UP


class AudioStateTests(unittest.TestCase):
    def make_audio(self):
        audio = object.__new__(AudioAlert)
        audio._active_critical_alerts = set()
        audio._voice = None
        audio.stops = 0
        audio.is_muted = lambda event_type: False
        audio.start_siren = lambda event_type: None
        audio.beep_warning = lambda event_type: None
        audio.play_success_chime = lambda event_type: None
        audio._log = lambda message: None

        def stop_all():
            audio.stops += 1
            audio._active_critical_alerts.clear()

        audio.stop_all_sounds = stop_all
        return audio

    def test_recovery_only_stops_after_last_critical_node(self):
        audio = self.make_audio()
        audio.trigger(TYPE_NODE, "CORE-01")
        audio.trigger(TYPE_NODE, "CORE-02")

        audio.trigger(TYPE_UP, "CORE-01")
        self.assertEqual(audio.stops, 0)

        audio.trigger(TYPE_UP, "CORE-02")
        self.assertEqual(audio.stops, 1)


if __name__ == "__main__":
    unittest.main()

