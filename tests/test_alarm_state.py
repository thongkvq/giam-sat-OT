import unittest

from filters.event_filter import TYPE_INTERFACE, TYPE_NODE, TYPE_UP
from ui_dashboard import UIScadaMonitor


class FakeAudio:
    def __init__(self):
        self.triggered = []

    def is_muted(self, event_type):
        return False

    def trigger(self, event_type, node="", allow_recovery_sound=True):
        self.triggered.append((event_type, node))


class AlarmStateTests(unittest.TestCase):
    def make_ui(self):
        ui = object.__new__(UIScadaMonitor)
        ui._active_critical_alerts = set()
        ui._audio = FakeAudio()
        ui.clear_calls = 0
        ui._activate_siren_ui = lambda: None
        ui._clear_siren_ui = lambda: setattr(ui, "clear_calls", ui.clear_calls + 1)
        return ui

    def test_recovery_does_not_interrupt_another_active_node(self):
        ui = self.make_ui()
        ui._active_critical_alerts.add(ui._alarm_key(TYPE_NODE, "CORE-01"))
        ui._active_critical_alerts.add(ui._alarm_key(TYPE_NODE, "CORE-02"))

        ui._resolve_alarm_node("CORE-01")
        ui._play_sound_windows(TYPE_UP, "CORE-01")

        self.assertEqual(len(ui._active_critical_alerts), 1)
        self.assertEqual(ui._audio.triggered, [(TYPE_UP, "CORE-01")])
        self.assertEqual(ui.clear_calls, 0)

    def test_last_recovery_can_play_recovery_sound(self):
        ui = self.make_ui()
        ui._active_critical_alerts.add(ui._alarm_key(TYPE_NODE, "CORE-01"))

        ui._resolve_alarm_node("CORE-01")
        ui._play_sound_windows(TYPE_UP, "CORE-01")

        self.assertEqual(ui._active_critical_alerts, set())
        self.assertEqual(ui._audio.triggered, [(TYPE_UP, "CORE-01")])
        self.assertEqual(ui.clear_calls, 1)

    def test_interface_pins_are_separate_and_recover_independently(self):
        class PinEnabled:
            def get(self):
                return True

        ui = object.__new__(UIScadaMonitor)
        ui._pin_active_var = PinEnabled()
        ui._pinned_incidents = {}
        ui._pinned_remove_jobs = {}
        ui._refresh_pinned_view = lambda: None
        ui.after = lambda _delay, _callback: "remove-job"

        first_down = {
            "node": "CORE-01",
            "event_type": TYPE_INTERFACE,
            "message": "Interface Gi0/1 on Node CORE-01 is Down",
        }
        second_down = {
            "node": "CORE-01",
            "event_type": TYPE_INTERFACE,
            "message": "Interface Gi0/2 on Node CORE-01 is Down",
        }
        ui._upsert_pinned_event(first_down)
        ui._upsert_pinned_event(second_down)

        self.assertEqual(len(ui._pinned_incidents), 2)
        ui._mark_pinned_recovered(
            {
                "node": "CORE-01",
                "event_type": TYPE_UP,
                "message": "Interface Gi0/1 on Node CORE-01 is Up",
            }
        )

        statuses = {entry["display_target"]: entry["status"] for entry in ui._pinned_incidents.values()}
        self.assertEqual(statuses["CORE-01 / Gi0/1"], "recovered")
        self.assertEqual(statuses["CORE-01 / Gi0/2"], "down")

        deleted_key = next(
            key for key, entry in ui._pinned_incidents.items()
            if entry["display_target"] == "CORE-01 / Gi0/2"
        )
        ui._pinned_remove_jobs[deleted_key] = "remove-job"
        cancelled = []
        ui.after_cancel = cancelled.append
        ui._delete_pinned_event(deleted_key)

        self.assertNotIn(deleted_key, ui._pinned_incidents)
        self.assertEqual(cancelled, ["remove-job"])


if __name__ == "__main__":
    unittest.main()
