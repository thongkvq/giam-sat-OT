"""tests/test_sdh_recovery.py — SDH khôi phục (SDH up) phải được nhận đúng là
SDH UP (tuyến) / SDH SCREEN UP (màn hình ROI) ở MỌI tầng hiển thị - lưu trữ - âm
thanh, và tiếng còi của SDH phải khác tiếng còi Node Down.

Dữ liệu dùng ĐÚNG các dict mà `scraper/vision_monitor.py` phát ra: test tự chạy
chính vision_monitor để THU LẠI event (không tự gán loại sự kiện), rồi cho đi qua
`EventFilter.filter_events` và chuỗi xử lý thật của UI.
"""

import os
import sys
import tempfile
import types
import unittest
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOUNDS_DIR = os.path.join(PROJECT_ROOT, "assets", "sounds")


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

from alerts.audio_alert import (  # noqa: E402
    AudioAlert,
    TYPE_NODE,
    TYPE_SDH_DOWN,
    TYPE_SDH_STUCK,
    TYPE_UP,
)
from alerts.voice_alert import build_announcement  # noqa: E402
from filters.event_filter import EventFilter, normalize_node_key  # noqa: E402
from filters.incident_tracker import IncidentTracker  # noqa: E402
from scraper.vision_monitor import VisionMonitor  # noqa: E402
from storage.incident_logger import IncidentLogger  # noqa: E402
import ui_dashboard  # noqa: E402
from ui_dashboard import (  # noqa: E402
    UIScadaMonitor,
    _FILTER_ALL,
    _log_type_label,
    _pinned_status_text,
)

LINE_A = (300, 200, 100, 100, 500, 300)      # một tuyến trong chế độ OpenCV

NODE_DOWN = "Node CORE-01 is Down"
NODE_UP = "Node CORE-01 is Up"
PORT_DOWN = "CORE-01 - GigabitEthernet1/0/17 · *SW2* Down"
PORT_UP = "CORE-01 - GigabitEthernet1/0/17 · *SW2* Up"


# ── Thu lại ĐÚNG các dict mà vision_monitor phát ra ──────────────────────────
def _one(events, event_type):
    matched = [e for e in events if e["event_type"] == event_type]
    assert len(matched) == 1, f"mong đúng 1 event {event_type}, nhận {events!r}"
    return matched[0]


def sdh_line_pair():
    """(đứt tuyến SDH, khôi phục tuyến SDH) — lấy từ chính vision_monitor."""
    events = []
    monitor = VisionMonitor(on_sdh_event=events.extend)

    monitor._process_detection([LINE_A])
    monitor._process_detection([LINE_A])          # đủ 2 lượt xác nhận → SDH_DOWN
    down = _one(events, "SDH_DOWN")

    events.clear()
    for _ in range(3):                            # vắng đủ 3 lượt → khôi phục
        monitor._process_detection([])
    up = _one(events, TYPE_UP)
    return down, up


def sdh_screen_pair():
    """(treo màn hình ROI, khôi phục màn hình ROI) — lấy từ chính vision_monitor."""
    events = []
    monitor = VisionMonitor(on_sdh_event=events.extend)

    monitor._trigger_stuck_event(30)              # đúng dict SDH_STUCK của máy thật
    down = _one(events, TYPE_SDH_STUCK)

    events.clear()
    monitor._is_stuck = True
    monitor.set_freeze_detection_enabled(False)   # kết thúc cảnh báo đứng hình
    up = _one(events, TYPE_UP)
    return down, up


class FakeAudio:
    def __init__(self):
        self.notify_calls = []
        self.siren_active = False

    def is_muted(self, event_type):
        return False

    def notify(self, events, active):
        self.notify_calls.append((list(events), set(active)))
        self.siren_active = bool(active)

    def sync_active(self, active):
        self.siren_active = bool(active)

    def adopt_silenced(self, active):
        pass

    def kill_switch(self):
        self.siren_active = False


class FakeBackend:
    def __init__(self, play_ok=True):
        self.play_ok = play_ok
        self.plays = []

    def play_file(self, path, loop=False, volume=1.0, channel="one_shot"):
        self.plays.append((path, loop, volume))
        return self.play_ok

    def stop_file(self):
        pass

    def stop_siren(self):
        pass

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

    def set_volume(self, volume):
        pass


class PinEnabled:
    def get(self):
        return True


def make_ui(tmpdir):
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

    def _activate_siren_ui():
        ui._siren_active = True

    def _clear_siren_ui():
        ui._siren_active = False

    ui._activate_siren_ui = _activate_siren_ui
    ui._clear_siren_ui = _clear_siren_ui
    return ui


def feed(ui, event):
    """Đi đúng đường thật: EventFilter.filter_events → UIScadaMonitor._process_events."""
    filtered = EventFilter.filter_events([dict(event)])
    assert filtered, f"event bị lọc mất: {event!r}"
    ui._process_events(filtered)
    return filtered[0]


def feed_message(ui, time, node, message=None):
    return feed(ui, {"time": time, "node": node, "message": node if message is None else message})


class SdhRecoveryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ui = make_ui(self._tmp.name)
        self.line_down, self.line_up = sdh_line_pair()
        self.screen_down, self.screen_up = sdh_screen_pair()

    def csv_rows(self):
        return self.ui._logger.read_incidents(limit=200)

    # ── 1. Cột LOẠI của nhật ký ─────────────────────────────────────────────
    def test_sdh_line_recovery_is_labelled_sdh_up_in_log_column(self):
        ui = self.ui
        self.assertEqual(_log_type_label(self.line_down), "SDH_DOWN")
        feed(ui, self.line_down)
        shown = feed(ui, self.line_up)

        self.assertEqual(_log_type_label(shown), "SDH UP")
        self.assertNotEqual(_log_type_label(self.line_down), "NODE DOWN")

    def test_sdh_screen_recovery_is_labelled_sdh_screen_up_in_log_column(self):
        ui = self.ui
        feed(ui, self.screen_down)
        shown = feed(ui, self.screen_up)

        self.assertEqual(_log_type_label(shown), "SDH SCREEN UP")
        self.assertEqual(_log_type_label(self.screen_down), "SDH TREO")
        self.assertNotIn("NODE UP", {_log_type_label(self.screen_down), _log_type_label(shown)})

    def test_real_node_and_port_recovery_labels_stay_node_up_and_intf_up(self):
        ui = self.ui
        node_up = feed_message(ui, "13/10/2026 09:20:00", NODE_UP)
        port_up = feed_message(ui, "13/10/2026 09:21:00", PORT_UP)

        self.assertEqual(_log_type_label(node_up), "NODE UP")
        self.assertEqual(_log_type_label(port_up), "INTF UP")

    # ── 2. Khung ghim ───────────────────────────────────────────────────────
    def test_pinned_frame_shows_sdh_up_and_sdh_screen_up(self):
        ui = self.ui
        feed(ui, self.line_down)
        feed(ui, self.screen_down)
        feed(ui, self.line_up)
        feed(ui, self.screen_up)

        line_entry = ui._pinned_incidents[normalize_node_key(self.line_down["node"])]
        screen_entry = ui._pinned_incidents[normalize_node_key(self.screen_down["node"])]

        self.assertEqual(line_entry["status"], "recovered")
        self.assertEqual(screen_entry["status"], "recovered")
        self.assertTrue(_pinned_status_text(line_entry, 360).startswith("SDH UP"))
        self.assertTrue(_pinned_status_text(screen_entry, 360).startswith("SDH SCREEN UP"))
        self.assertNotIn("NODE", _pinned_status_text(screen_entry, 360))
        self.assertTrue(_pinned_status_text(line_entry, 700).endswith("SDH UP"))

    # ── 3. CSV / Excel ──────────────────────────────────────────────────────
    def test_csv_stores_sdh_recovery_as_sdh_up(self):
        ui = self.ui
        feed(ui, self.line_down)
        feed(ui, self.line_up)
        feed(ui, self.screen_down)
        feed(ui, self.screen_up)

        rows = self.csv_rows()
        self.assertEqual(
            [row["event_type"] for row in rows],
            ["SDH_DOWN", "SDH_UP", "SDH_STUCK", "SDH_SCREEN_UP"],
        )
        for row in rows[1::2]:
            self.assertEqual(row["acknowledged"], "Yes", "dòng phục hồi phải tự ACK")

    def test_excel_export_keeps_sdh_recovery_types(self):
        try:
            import openpyxl  # noqa: F401
        except ImportError:
            self.skipTest("máy không có openpyxl")
        ui = self.ui
        feed(ui, self.line_down)
        feed(ui, self.line_up)

        path = ui._logger.export_excel(os.path.join(self._tmp.name, "incidents.xlsx"))
        self.assertTrue(path)
        import openpyxl
        ws = openpyxl.load_workbook(path).active
        types = [row[2] for row in ws.iter_rows(min_row=2, values_only=True)]
        self.assertEqual(types, ["SDH_DOWN", "SDH_UP"])

    # ── 4. Câu đọc + chuông + log chẩn đoán âm thanh ────────────────────────
    def test_recovery_voice_says_sdh_up(self):
        self.assertEqual(EventFilter.voice_kind(self.line_up), "SDH_UP")
        self.assertEqual(EventFilter.voice_kind(self.screen_up), "SDH_SCREEN_UP")
        self.assertEqual(build_announcement({"SDH_UP": 1}), "S D H up.")
        self.assertEqual(build_announcement({"SDH_SCREEN_UP": 1}), "S D H screen restored.")

    def test_sdh_recovery_chime_and_audio_log_name_sdh_up(self):
        backend = FakeBackend()
        voice = FakeVoice()
        audio = AudioAlert(sounds_dir=SOUNDS_DIR, backend=backend, voice=voice, start_worker=False)
        audio.log_file = os.path.join(self._tmp.name, "audio_diagnostic.log")

        audio.notify(
            [(TYPE_UP, self.line_up["node"], EventFilter.voice_kind(self.line_up))],
            (),
        )

        self.assertEqual(audio.pending_commands(), [("chime", "SDH_UP")])
        self.assertEqual(voice.calls[-1], {"SDH_UP": 1})
        with open(audio.log_file, "r", encoding="utf-8") as fh:
            diag = fh.read()
        self.assertIn("SDH_UP", diag)
        self.assertNotIn("NODE_UP", diag)

    def test_sdh_siren_sounds_different_from_node_down(self):
        audio = AudioAlert(sounds_dir=SOUNDS_DIR, backend=FakeBackend(),
                           voice=FakeVoice(), start_worker=False)
        sdh_line = audio._sound_for(TYPE_SDH_DOWN)
        sdh_screen = audio._sound_for(TYPE_SDH_STUCK)
        node = audio._sound_for(TYPE_NODE)

        self.assertIsNotNone(sdh_line)
        self.assertIsNotNone(sdh_screen)
        self.assertEqual(len({sdh_line, sdh_screen, node}), 3)

        for event_type, expected in ((TYPE_SDH_DOWN, "sdh_down.mp3"),
                                     (TYPE_SDH_STUCK, "sdh_stuck.mp3"),
                                     (TYPE_NODE, "node_down.mp3")):
            backend = FakeBackend()
            player = AudioAlert(sounds_dir=SOUNDS_DIR, backend=backend,
                                voice=FakeVoice(), start_worker=False)
            player._run_command(("siren", event_type))
            self.assertEqual(os.path.basename(backend.plays[-1][0]), expected)

    def test_every_recovery_chime_plays_the_recovery_sound_once(self):
        """Lỗi bản 20261013b: chuông INTERFACE_UP / SDH_UP phát node_down.mp3 (16 giây)."""
        for kind in ("NODE_UP", "INTERFACE_UP", "SDH_UP", "SDH_SCREEN_UP"):
            with self.subTest(kind=kind):
                backend = FakeBackend()
                audio = AudioAlert(sounds_dir=SOUNDS_DIR, backend=backend,
                                   voice=FakeVoice(), start_worker=False)
                audio.log_file = os.path.join(self._tmp.name, "audio_diagnostic.log")

                audio.notify([(TYPE_UP, "CaiBe-SW", kind)], ())
                commands = audio.pending_commands()
                self.assertEqual(commands, [("chime", kind)])
                audio._run_command(commands[0])

                path, loop, _volume = backend.plays[-1]
                self.assertEqual(os.path.basename(path), "recovery.mp3")
                self.assertFalse(loop)

    # ── 5. Đóng đúng cảnh báo ───────────────────────────────────────────────
    def test_sdh_up_closes_its_sdh_alert_pin_and_siren(self):
        ui = self.ui
        feed(ui, self.line_down)
        self.assertEqual(ui._active_critical_alerts,
                         {("SDH_DOWN", normalize_node_key(self.line_down["node"]))})
        self.assertTrue(ui._audio.siren_active)

        feed(ui, self.line_up)

        self.assertEqual(ui._active_critical_alerts, set())
        self.assertFalse(ui._audio.siren_active)
        self.assertTrue(all(e["status"] == "recovered" for e in ui._pinned_incidents.values()))

    def test_sdh_up_does_not_close_the_node_alarm(self):
        ui = self.ui
        feed_message(ui, "13/10/2026 09:10:00", NODE_DOWN)
        feed(ui, self.line_down)
        self.assertEqual(len(ui._active_critical_alerts), 2)

        feed(ui, self.line_up)

        self.assertEqual(ui._active_critical_alerts,
                         {("NODE_DOWN", normalize_node_key("CORE-01"))})
        self.assertTrue(ui._audio.siren_active)
        self.assertEqual(ui._pinned_incidents[normalize_node_key("CORE-01")]["status"], "down")

    def test_node_up_does_not_close_the_sdh_alarm(self):
        ui = self.ui
        feed(ui, self.line_down)
        feed_message(ui, "13/10/2026 09:20:00", NODE_UP)

        self.assertEqual(ui._active_critical_alerts,
                         {("SDH_DOWN", normalize_node_key(self.line_down["node"]))})
        self.assertEqual(ui._pinned_incidents[normalize_node_key(self.line_down["node"])]["status"],
                         "down")

    def test_port_up_does_not_touch_the_sdh_alarm(self):
        ui = self.ui
        feed(ui, self.line_down)
        feed_message(ui, "13/10/2026 09:12:00", PORT_DOWN)
        feed_message(ui, "13/10/2026 09:14:00", PORT_UP)

        self.assertEqual(ui._active_critical_alerts,
                         {("SDH_DOWN", normalize_node_key(self.line_down["node"]))})
        self.assertEqual(ui._pinned_incidents[normalize_node_key(self.line_down["node"])]["status"],
                         "down")

    # ── 6. Nạp lại từ CSV (message rỗng) rồi SDH up thật đến ────────────────
    def test_sdh_down_reloaded_from_csv_is_cleared_by_later_sdh_up(self):
        ui = self.ui
        ui._logger.log_incident(dict(self.line_down))      # như _process_events đã ghi
        ui._load_recent_incidents()

        key = normalize_node_key(self.line_down["node"])
        self.assertEqual(ui._active_critical_alerts, {("SDH_DOWN", key)})
        self.assertEqual(ui._pinned_incidents[key]["status"], "down")

        feed(ui, self.line_up)

        self.assertEqual(ui._active_critical_alerts, set())
        self.assertEqual(ui._pinned_incidents[key]["status"], "recovered")

    def test_legacy_csv_sdh_recovery_row_reads_as_sdh_up(self):
        ui = self.ui
        rows = [
            {"timestamp": "13/10/2026 09:12:00", "node": "Tuyến Truyền Dẫn (SDH)",
             "event_type": "SDH_DOWN", "acknowledged": "No", "ack_time": "", "ack_by": ""},
            {"timestamp": "13/10/2026 09:20:00", "node": "Tuyến Truyền Dẫn (SDH)",
             "event_type": "NODE_UP", "acknowledged": "Yes",
             "ack_time": "13/10/2026 09:20:00", "ack_by": "System/Recovery"},
        ]
        ui._logger._write_all(rows)

        ui._load_recent_incidents()

        loaded_up = [ev for ev in ui._incidents if ev["time"] == "13/10/2026 09:20:00"]
        self.assertEqual(len(loaded_up), 1)
        self.assertEqual(_log_type_label(loaded_up[0]), "SDH UP")
        self.assertEqual(ui._active_critical_alerts, set())
        self.assertNotIn("NODE UP", _log_type_label(loaded_up[0]))

    def test_legacy_csv_node_recovery_row_still_reads_as_node_up(self):
        ui = self.ui
        ui._logger._write_all([
            {"timestamp": "13/10/2026 09:10:00", "node": "Node CORE-01 is Down",
             "event_type": "NODE_DOWN", "acknowledged": "No", "ack_time": "", "ack_by": ""},
            {"timestamp": "13/10/2026 09:20:00", "node": "Node CORE-01 is Up",
             "event_type": "NODE_UP", "acknowledged": "Yes",
             "ack_time": "13/10/2026 09:20:00", "ack_by": "System/Recovery"},
        ])

        ui._load_recent_incidents()

        loaded_up = [ev for ev in ui._incidents if ev["time"] == "13/10/2026 09:20:00"][0]
        self.assertEqual(_log_type_label(loaded_up), "NODE UP")
        self.assertEqual(ui._active_critical_alerts, set())

    # ── 7. Loại trong bộ nhớ phải trùng loại đã ghi ra CSV ──────────────────
    def test_sdh_up_row_can_be_deleted_by_its_own_type(self):
        ui = self.ui
        feed(ui, self.line_down)
        shown = feed(ui, self.line_up)
        self.assertEqual(shown["event_type"], "SDH_UP")

        with mock.patch.object(ui_dashboard.messagebox, "askyesno",
                               lambda *a, **k: True, create=True):
            ui._delete_event(shown)

        self.assertEqual([row["event_type"] for row in self.csv_rows()], ["SDH_DOWN"])
        self.assertNotIn(shown, ui._incidents)

    def test_solarwinds_node_with_sdh_in_its_name_stays_a_node(self):
        """Trạm SolarWinds có chữ "SDH" trong tên là node mạng, không phải Vision SDH."""
        up = {"time": "10/13/2026 9:14 AM",
              "node": "Node TC1-SDH-SW1.spc-scada.com is Up.",
              "message": "Node TC1-SDH-SW1.spc-scada.com is Up."}
        filtered = EventFilter.filter_events([up])
        self.assertEqual([ev["event_type"] for ev in filtered], ["NODE_UP"])
        self.assertEqual(EventFilter.voice_kind(filtered[0]), "NODE_UP")


if __name__ == "__main__":
    unittest.main()
