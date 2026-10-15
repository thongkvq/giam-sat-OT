import sys
import types
import unittest


def _ensure_gui_modules():
    """Máy chạy test không có tkinter/customtkinter: cắm stub tối thiểu để import
    được ui_dashboard (chỉ dùng cho lớp UIScadaMonitor, không vẽ gì)."""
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

from filters.event_filter import TYPE_INTERFACE, TYPE_NODE, TYPE_UP  # noqa: E402
from ui_dashboard import UIScadaMonitor  # noqa: E402

# Câu cổng KHÔNG có phần mô tả điểm cuối (" · <điểm cuối>") nên mục tiêu hiển thị
# là NGUYÊN DÒNG, không cắt.
GI01_DOWN = "Interface Gi0/1 on Node CORE-01 is Down"
GI01_UP = "Interface Gi0/1 on Node CORE-01 is Up"
GI02_DOWN = "Interface Gi0/2 on Node CORE-01 is Down"


class FakeAudio:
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


class AlarmStateTests(unittest.TestCase):
    def make_ui(self):
        ui = object.__new__(UIScadaMonitor)
        ui._active_critical_alerts = set()
        ui._audio = FakeAudio()
        ui._siren_active = False
        ui.clear_calls = 0
        ui.activate_calls = 0

        def activate():
            ui.activate_calls += 1
            ui._siren_active = True

        def clear():
            ui.clear_calls += 1
            ui._siren_active = False

        ui._activate_siren_ui = activate
        ui._clear_siren_ui = clear
        return ui

    def test_recovery_does_not_interrupt_another_active_node(self):
        ui = self.make_ui()
        ui._active_critical_alerts.add(ui._alarm_key(TYPE_NODE, "CORE-01"))
        ui._active_critical_alerts.add(ui._alarm_key(TYPE_NODE, "CORE-02"))
        ui._siren_active = True
        ui._audio.siren_active = True

        ui._resolve_alarm_node("CORE-01")
        ui._play_sound_windows(TYPE_UP, "CORE-01")

        self.assertEqual(len(ui._active_critical_alerts), 1)
        self.assertEqual(len(ui._audio.notify_calls), 1)
        events, active = ui._audio.notify_calls[0]
        self.assertEqual(events, [(TYPE_UP, "CORE-01")])
        self.assertEqual(len(active), 1)
        self.assertTrue(ui._siren_active)
        self.assertEqual(ui.clear_calls, 0)

    def test_last_recovery_can_play_recovery_sound(self):
        ui = self.make_ui()
        ui._active_critical_alerts.add(ui._alarm_key(TYPE_NODE, "CORE-01"))
        ui._siren_active = True
        ui._audio.siren_active = True

        ui._resolve_alarm_node("CORE-01")
        ui._play_sound_windows(TYPE_UP, "CORE-01")

        self.assertEqual(ui._active_critical_alerts, set())
        self.assertEqual(len(ui._audio.notify_calls), 1)
        events, active = ui._audio.notify_calls[0]
        self.assertEqual(events, [(TYPE_UP, "CORE-01")])
        self.assertEqual(active, set())
        self.assertFalse(ui._siren_active)
        self.assertEqual(ui.clear_calls, 1)

    def test_single_ack_keeps_siren_until_last_alert(self):
        ui = self.make_ui()
        first = ui._alarm_key(TYPE_NODE, "CORE-01")
        second = ui._alarm_key(TYPE_NODE, "CORE-02")
        ui._active_critical_alerts.update({first, second})

        # Hai node Down → còi hú.
        ui._notify_audio([(TYPE_NODE, "CORE-01"), (TYPE_NODE, "CORE-02")])
        self.assertTrue(ui._siren_active)
        activate_calls = ui.activate_calls

        # Xác nhận node thứ nhất: còi phải giữ nguyên.
        ui._active_critical_alerts.discard(first)
        ui._audio.sync_active(set(ui._active_critical_alerts))
        ui._sync_siren_ui()

        self.assertTrue(ui._siren_active)
        self.assertEqual(ui.clear_calls, 0)
        self.assertEqual(ui.activate_calls, activate_calls)

        # Xác nhận node cuối: hết sự cố kêu được → tắt chỉ báo còi.
        ui._active_critical_alerts.discard(second)
        ui._audio.sync_active(set(ui._active_critical_alerts))
        ui._sync_siren_ui()

        self.assertFalse(ui._siren_active)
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
            "message": GI01_DOWN,
        }
        second_down = {
            "node": "CORE-01",
            "event_type": TYPE_INTERFACE,
            "message": GI02_DOWN,
        }
        ui._upsert_pinned_event(first_down)
        ui._upsert_pinned_event(second_down)

        self.assertEqual(len(ui._pinned_incidents), 2)
        ui._mark_pinned_recovered(
            {
                "node": "CORE-01",
                "event_type": TYPE_UP,
                "message": GI01_UP,
            }
        )

        # Dòng hiển thị của mục ghim đã phục hồi đi theo chính event PHỤC HỒI.
        statuses = {entry["display_target"]: entry["status"] for entry in ui._pinned_incidents.values()}
        self.assertEqual(statuses[GI01_UP], "recovered")
        self.assertEqual(statuses[GI02_DOWN], "down")

        deleted_key = next(
            key for key, entry in ui._pinned_incidents.items()
            if entry["display_target"] == GI02_DOWN
        )
        ui._pinned_remove_jobs[deleted_key] = "remove-job"
        cancelled = []
        ui.after_cancel = cancelled.append
        ui._delete_pinned_event(deleted_key)

        self.assertNotIn(deleted_key, ui._pinned_incidents)
        self.assertEqual(cancelled, ["remove-job"])


if __name__ == "__main__":
    unittest.main()
