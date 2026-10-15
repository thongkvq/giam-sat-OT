"""Cảnh báo "MẤT GIÁM SÁT" — app không còn theo dõi được SolarWinds.

Ba tầng được kiểm ở đây:
  1. `filters/event_filter.py`: hai loại MONITOR_LOST / MONITOR_UP (mục tiêu TRẠM,
     MONITOR_UP là loại PHỤC HỒI, đi qua `filter_events` như event đã phân loại).
  2. Bộ canh THUẦN trong `ui_dashboard.py` (`evaluate_monitor_health`) với đồng hồ giả.
  3. Qua giao diện giả (`object.__new__`, như `tests/test_incident_tracker.py`):
     event đi đúng đường `_process_events` → log CSV + nhật ký + khung ghim + âm thanh.
"""

import os
import sys
import tempfile
import types
import unittest
from datetime import datetime

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)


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

import pinned_layout  # noqa: E402
from filters.event_filter import (  # noqa: E402
    EventFilter,
    RECOVERY_TYPES,
    TYPE_MONITOR_LOST,
    TYPE_MONITOR_UP,
    TYPE_NODE,
    TYPE_UP,
)
from filters.incident_tracker import IncidentTracker  # noqa: E402
from storage.incident_logger import IncidentLogger  # noqa: E402
from ui_dashboard import (  # noqa: E402
    UIScadaMonitor,
    _ALERT_AUDIO_TYPES,
    _FILTER_ALL,
    _MONITOR_LOST_GRACE_SECONDS,
    _MONITOR_LOST_NO_ROWS_SECONDS,
    _MONITOR_LOST_REPEAT_SECONDS,
    _MONITOR_NODE_NAME,
    _MONITOR_WATCH_INTERVAL_MS,
    _log_type_label,
    _pinned_incident_style,
    _pinned_status_text,
    evaluate_monitor_health,
)

REASON_RETRY = "lỗi kết nối, đang thử lại"
REASON_LOGIN = "phiên hết hạn, chờ đăng nhập lại"
REASON_NO_ROWS = "không đọc được hàng nào từ trang Events"
REASON_STALE = "vòng quét không phản hồi"


class FakeClock:
    def __init__(self, start=1000.0):
        self.value = float(start)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += float(seconds)
        return self.value


def health(state, now, since=None, reason="", session_expired=False, last_ok=None):
    """`health` của scraper; `last_ok` mặc định là MỚI (vừa quét xong)."""
    return {
        "state": state,
        "state_since": now if since is None else since,
        "reason": reason,
        "session_expired": session_expired,
        "last_ok": now if last_ok is None else last_ok,
        "rows": 0,
        "consecutive_failures": 0,
    }


# ── 1. Bộ canh THUẦN (không cần Tk) ─────────────────────────────────────────

class EvaluateMonitorHealthTests(unittest.TestCase):
    def test_connected_is_not_lost(self):
        decision = evaluate_monitor_health(health("connected", 1000.0), 1000.0)
        self.assertTrue(decision["known"])
        self.assertFalse(decision["lost"])

    def test_retrying_59_seconds_is_not_lost_yet(self):
        decision = evaluate_monitor_health(
            health("retrying", 1000.0, since=1000.0), 1000.0 + 59
        )
        self.assertFalse(decision["lost"])
        self.assertEqual(decision["bad_since"], 1000.0)

    def test_retrying_60_seconds_is_lost_with_the_connection_reason(self):
        decision = evaluate_monitor_health(
            health("retrying", 1000.0, since=1000.0, reason="net::ERR_CONNECTION_REFUSED"),
            1000.0 + _MONITOR_LOST_GRACE_SECONDS,
        )
        self.assertTrue(decision["lost"])
        self.assertIn(REASON_RETRY, decision["reason"])
        self.assertIn("net::ERR_CONNECTION_REFUSED", decision["reason"])

    def test_expired_session_while_waiting_login_uses_the_session_reason(self):
        decision = evaluate_monitor_health(
            health("waiting_login", 1000.0, since=1000.0, session_expired=True),
            1000.0 + 60,
        )
        self.assertTrue(decision["lost"])
        self.assertIn(REASON_LOGIN, decision["reason"])

    def test_waiting_login_without_expired_session(self):
        decision = evaluate_monitor_health(
            health("waiting_login", 1000.0, since=1000.0), 1000.0 + 60
        )
        self.assertTrue(decision["lost"])
        self.assertIn("chờ đăng nhập", decision["reason"])
        self.assertNotIn("hết hạn", decision["reason"])

    def test_no_rows_599_seconds_is_not_lost(self):
        decision = evaluate_monitor_health(
            health("no_rows", 1000.0, since=1000.0), 1000.0 + 599
        )
        self.assertFalse(decision["lost"])

    def test_no_rows_600_seconds_is_lost(self):
        decision = evaluate_monitor_health(
            health("no_rows", 1000.0, since=1000.0), 1000.0 + _MONITOR_LOST_NO_ROWS_SECONDS
        )
        self.assertTrue(decision["lost"])
        self.assertEqual(decision["reason"], REASON_NO_ROWS)

    def test_bad_states_chained_count_from_leaving_connected(self):
        """retrying 30s rồi waiting_login 30s: đã 60 giây NGOÀI "connected" ⇒ mất."""
        first = evaluate_monitor_health(health("retrying", 1000.0, since=1000.0), 1030.0)
        self.assertFalse(first["lost"])

        second = evaluate_monitor_health(
            health("waiting_login", 1030.0, since=1030.0), 1060.0,
            bad_since=first["bad_since"],
        )
        self.assertTrue(second["lost"])
        self.assertEqual(second["bad_since"], 1000.0)

    def test_connected_with_a_stale_last_ok_is_lost(self):
        now = 5000.0
        decision = evaluate_monitor_health(
            health("connected", now, last_ok=now - (max(120, 6 * 20) + 1)),
            now, poll_interval=20,
        )
        self.assertTrue(decision["lost"])
        self.assertEqual(decision["reason"], REASON_STALE)

    def test_connected_with_a_fresh_last_ok_is_fine_even_for_a_long_poll(self):
        now = 5000.0
        decision = evaluate_monitor_health(
            health("connected", now, last_ok=now - 119), now, poll_interval=20
        )
        self.assertFalse(decision["lost"])

    def test_health_without_the_state_key_is_unknown(self):
        decision = evaluate_monitor_health({"last_ok": 0.0, "rows": 0}, 999999.0)
        self.assertFalse(decision["known"])
        self.assertFalse(decision["lost"])
        self.assertEqual(decision["reason"], "")

    def test_health_is_not_a_dict_is_unknown(self):
        self.assertFalse(evaluate_monitor_health(None, 1000.0)["known"])

    def test_a_single_bad_tick_keeps_the_moment_it_started(self):
        decision = evaluate_monitor_health(health("retrying", 1000.0, since=1000.0), 1005.0)
        self.assertEqual(decision["bad_since"], 1000.0)
        self.assertFalse(decision["lost"])


# ── 2. Bộ lọc: hai loại mới ─────────────────────────────────────────────────

class MonitorEventTypeTests(unittest.TestCase):
    def test_monitor_up_is_a_recovery_type(self):
        self.assertIn(TYPE_MONITOR_UP, RECOVERY_TYPES)
        self.assertTrue(EventFilter.is_recovery_type(TYPE_MONITOR_UP))
        self.assertFalse(EventFilter.is_recovery_type(TYPE_MONITOR_LOST))

    def test_recovery_and_voice_kind_return_monitor_up_unchanged(self):
        event = {"node": _MONITOR_NODE_NAME, "event_type": TYPE_MONITOR_UP,
                 "message": "Giám sát SolarWinds đã trở lại sau 2 phút"}
        self.assertEqual(EventFilter.recovery_kind(event), TYPE_MONITOR_UP)
        self.assertEqual(EventFilter.voice_kind(event), TYPE_MONITOR_UP)

    def test_describe_target_of_monitor_events_is_the_fixed_station(self):
        lost = {"node": _MONITOR_NODE_NAME, "event_type": TYPE_MONITOR_LOST,
                "message": "Mất giám sát SolarWinds: vòng quét không phản hồi"}
        meta = EventFilter.describe_target(lost)
        self.assertEqual(meta["node"], _MONITOR_NODE_NAME)
        self.assertEqual(meta["display_target"], _MONITOR_NODE_NAME)
        self.assertEqual(meta["target_type"], "node")
        self.assertEqual(meta["interface"], "")
        self.assertFalse(meta["is_neighbor"])
        self.assertEqual(meta["raw_line"], lost["message"])

        up = {"node": _MONITOR_NODE_NAME, "event_type": TYPE_MONITOR_UP,
              "message": "Giám sát SolarWinds đã trở lại sau 2 phút"}
        self.assertEqual(EventFilter.describe_target(up)["target_type"], "node")
        self.assertEqual(
            EventFilter.target_key(lost), EventFilter.target_key(up)
        )

    def test_filter_events_lets_classified_monitor_events_through(self):
        raw = [
            {"time": "10/10/2026 10:00:00", "node": _MONITOR_NODE_NAME,
             "message": "Mất giám sát SolarWinds: vòng quét không phản hồi",
             "event_type": TYPE_MONITOR_LOST},
            {"time": "10/10/2026 10:05:00", "node": _MONITOR_NODE_NAME,
             "message": "Giám sát SolarWinds đã trở lại sau 5 phút",
             "event_type": TYPE_MONITOR_UP},
        ]
        filtered = EventFilter.filter_events(raw)
        self.assertEqual([ev["event_type"] for ev in filtered],
                         [TYPE_MONITOR_LOST, TYPE_MONITOR_UP])
        self.assertEqual([ev["node"] for ev in filtered], [_MONITOR_NODE_NAME] * 2)

    def test_incident_tracker_always_reports_monitor_events(self):
        tracker = IncidentTracker(repeat_window_seconds=120, clock=lambda: 0.0)
        for _ in range(3):
            self.assertTrue(tracker.observe(
                {"node": _MONITOR_NODE_NAME, "event_type": TYPE_MONITOR_LOST,
                 "message": "Mất giám sát SolarWinds: vòng quét không phản hồi"}))
            self.assertTrue(tracker.observe(
                {"node": _MONITOR_NODE_NAME, "event_type": TYPE_MONITOR_UP,
                 "message": "Giám sát SolarWinds đã trở lại sau 2 phút"}))
        self.assertEqual(len(tracker), 0)


# ── 3. Nhãn hiển thị ────────────────────────────────────────────────────────

class MonitorLabelTests(unittest.TestCase):
    def test_journal_labels(self):
        self.assertEqual(_log_type_label({"event_type": TYPE_MONITOR_LOST}), "MẤT GIÁM SÁT")
        self.assertEqual(_log_type_label({"event_type": TYPE_MONITOR_UP}), "GIÁM SÁT LẠI")

    def test_pinned_short_and_recovery_labels(self):
        self.assertEqual(pinned_layout.short_label({TYPE_MONITOR_LOST}), "MẤT GIÁM SÁT")
        self.assertEqual(pinned_layout.recovery_label({TYPE_MONITOR_LOST}), "GIÁM SÁT LẠI")

    def test_pinned_style_does_not_fall_back_to_node_down(self):
        _icon, label, _color = _pinned_incident_style({"types": {TYPE_MONITOR_LOST}})
        self.assertEqual(label, "MẤT GIÁM SÁT")

    def test_pinned_status_text_down_and_recovered(self):
        entry = {"node": _MONITOR_NODE_NAME, "types": {TYPE_MONITOR_LOST},
                 "time": "10/10/2026 10:00:00", "status": "down",
                 "display_target": _MONITOR_NODE_NAME}
        self.assertIn("MẤT GIÁM SÁT", _pinned_status_text(entry, 360))
        self.assertIn("MẤT GIÁM SÁT", _pinned_status_text(entry, 600))

        entry["status"] = "recovered"
        self.assertIn("GIÁM SÁT LẠI", _pinned_status_text(entry, 360))
        self.assertIn("GIÁM SÁT LẠI", _pinned_status_text(entry, 600))
        self.assertNotIn("NODE DOWN", _pinned_status_text(entry, 600))

    def test_alert_audio_settings_have_a_monitor_row(self):
        self.assertIn((TYPE_MONITOR_LOST, "MẤT GIÁM SÁT"), _ALERT_AUDIO_TYPES)


# ── 4. Qua giao diện giả ────────────────────────────────────────────────────

class FakeAudio:
    def __init__(self):
        self.notify_calls = []
        self.siren_active = False

    def is_muted(self, event_type):
        return False

    def notify(self, events, active):
        self.notify_calls.append((list(events), set(active)))
        self.siren_active = bool(active)

    def beep_warning(self, event_type=None):
        pass

    def sync_active(self, active):
        self.siren_active = bool(active)

    def adopt_silenced(self, active):
        pass

    def kill_switch(self):
        self.siren_active = False


class PinEnabled:
    def get(self):
        return True


class _RecordingLogger:
    """Bọc `IncidentLogger`: ACK không ghi file (tránh luồng nền đua với dọn tmp)."""

    def __init__(self, inner):
        self.inner = inner
        self.acked = []

    def acknowledge_incident(self, timestamp, node, ack_by="Operator"):
        self.acked.append((timestamp, node))
        return True

    def read_incidents(self, limit=200, unacked_only=False):
        return self.inner.read_incidents(limit=limit, unacked_only=unacked_only)


class FakeScraper:
    def __init__(self, poll_interval=20):
        self.config = {"poll_interval": poll_interval}
        self.running = True
        self.health = health("connected", 0.0)

    def is_running(self):
        return self.running

    def get_health(self):
        return dict(self.health)

    def set_health(self, value):
        self.health = dict(value)

    def stop(self):
        self.running = False


def make_ui(tmpdir, scraper=None, logger=None):
    ui = object.__new__(UIScadaMonitor)
    ui._pinned_incidents = {}
    ui._pinned_remove_jobs = {}
    ui._pin_active_var = PinEnabled()
    ui._pinned_refresh_suspended = False
    ui._active_critical_alerts = set()
    ui._audio = FakeAudio()
    ui._siren_active = False
    ui._incidents = []
    ui._display_rows = []
    ui._display_filter = _FILTER_ALL
    ui._incident_tracker = IncidentTracker()
    ui._logger = logger or IncidentLogger(csv_path=os.path.join(tmpdir, "scada_incidents.csv"))
    ui._scraper = scraper or FakeScraper()
    ui._monitor_lost_open = None
    ui._monitor_bad_since = None
    ui._monitor_clock = None
    ui.after = lambda _delay, _callback: "job"
    ui.after_cancel = lambda _job: None
    ui._refresh_pinned_view = lambda: None
    ui._rebuild_filtered_view = lambda: None
    ui._render_row = lambda ev, insert_top=False: None
    ui._update_event_footer = lambda: None
    ui._refresh_stats = lambda: None
    ui._activate_siren_ui = lambda: setattr(ui, "_siren_active", True)
    ui._clear_siren_ui = lambda: setattr(ui, "_siren_active", False)
    return ui


class MonitorLostUiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ui = make_ui(tmp.name)
        self.clock = FakeClock(1000.0)
        self.ui._monitor_clock = self.clock

    # ── helpers ─────────────────────────────────────────────────────────────
    def _tick(self):
        self.ui._check_monitor_health()

    def _set(self, state, since=None, **kwargs):
        self.ui._scraper.set_health(health(state, self.clock.value, since=since, **kwargs))

    def _journal(self):
        return [ev for ev in self.ui._incidents if ev.get("event_type") in
                (TYPE_MONITOR_LOST, TYPE_MONITOR_UP)]

    def _log_rows(self, event_type):
        return [row for row in self.ui._logger.read_incidents(limit=200)
                if row.get("event_type") == event_type]

    def _sent(self):
        return [item for call in self.ui._audio.notify_calls for item in call[0]]

    def _raise_loss(self, at=1060.0):
        """Đưa bộ canh vào trạng thái ĐANG mất giám sát (retrying đủ 60 giây)."""
        self._set("retrying", since=1000.0, reason="net::ERR_CONNECTION_REFUSED")
        while self.clock.value < at:
            self.clock.advance(min(30, at - self.clock.value))
            self._tick()

    # ── phát hiện ───────────────────────────────────────────────────────────
    def test_loss_needs_the_full_grace_period(self):
        self._set("retrying", since=1000.0, reason="net::ERR_CONNECTION_REFUSED")
        self.clock.advance(59)
        self._tick()
        self.assertEqual(self._journal(), [])
        self.assertEqual(self.ui._audio.notify_calls, [])

        self.clock.advance(1)
        self._tick()

        # Đúng MỘT dòng nhật ký, MỘT dòng log, MỘT lượt âm thanh MONITOR_LOST.
        journal = self._journal()
        self.assertEqual(len(journal), 1)
        self.assertEqual(journal[0]["node"], _MONITOR_NODE_NAME)
        self.assertEqual(journal[0]["event_type"], TYPE_MONITOR_LOST)
        self.assertEqual(
            journal[0]["message"],
            f"Mất giám sát SolarWinds: {REASON_RETRY} (net::ERR_CONNECTION_REFUSED)",
        )
        self.assertIsNotNone(
            datetime.strptime(journal[0]["time"], "%d/%m/%Y %H:%M:%S")
        )

        rows = self._log_rows(TYPE_MONITOR_LOST)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["acknowledged"], "No")
        self.assertEqual(rows[0]["node"], _MONITOR_NODE_NAME)

        self.assertEqual(
            self.ui._audio.notify_calls[-1][0],
            [(TYPE_MONITOR_LOST, _MONITOR_NODE_NAME, TYPE_MONITOR_LOST)],
        )

        # Vào khung SỰ CỐ ĐANG DIỄN RA như một sự cố đang mở, KHÔNG hú còi lặp.
        key = EventFilter.target_key({"event_type": TYPE_MONITOR_LOST,
                                      "node": _MONITOR_NODE_NAME})
        self.assertEqual(self.ui._pinned_incidents[key]["status"], "down")
        self.assertEqual(self.ui._active_critical_alerts, set())
        self.assertFalse(self.ui._audio.siren_active)

    def test_no_rows_needs_ten_minutes(self):
        self._set("no_rows", since=1000.0)
        self.clock.advance(599)
        self._tick()
        self.assertEqual(self._journal(), [])

        self.clock.advance(1)
        self._tick()
        self.assertEqual(len(self._journal()), 1)
        self.assertEqual(
            self._journal()[0]["message"], f"Mất giám sát SolarWinds: {REASON_NO_ROWS}"
        )

    def test_expired_session_reason(self):
        self._set("waiting_login", since=1000.0, session_expired=True)
        self.clock.advance(60)
        self._tick()
        self.assertEqual(
            self._journal()[0]["message"], f"Mất giám sát SolarWinds: {REASON_LOGIN}"
        )

    def test_connected_but_stale_is_a_frozen_scan(self):
        self._set("connected", last_ok=self.clock.value - 121)
        self._tick()
        self.assertEqual(len(self._journal()), 1)
        self.assertIn(REASON_STALE, self._journal()[0]["message"])

    # ── nhắc lại ────────────────────────────────────────────────────────────
    def test_repeat_sound_every_two_minutes_without_new_log_lines(self):
        self._raise_loss()
        calls_after_detection = len(self.ui._audio.notify_calls)

        self.clock.advance(_MONITOR_LOST_REPEAT_SECONDS)
        self._tick()

        self.assertEqual(len(self.ui._audio.notify_calls), calls_after_detection + 1)
        self.assertEqual(
            self.ui._audio.notify_calls[-1][0],
            [(TYPE_MONITOR_LOST, _MONITOR_NODE_NAME, TYPE_MONITOR_LOST)],
        )
        self.assertEqual(len(self._journal()), 1)
        self.assertEqual(len(self._log_rows(TYPE_MONITOR_LOST)), 1)

    def test_repeats_do_not_fire_before_the_window(self):
        self._raise_loss()
        calls = len(self.ui._audio.notify_calls)
        self.clock.advance(_MONITOR_LOST_REPEAT_SECONDS - 1)
        self._tick()
        self.assertEqual(len(self.ui._audio.notify_calls), calls)

    def test_kill_switch_stops_the_reminders_for_this_round(self):
        self._raise_loss()
        calls = len(self.ui._audio.notify_calls)

        self.ui._kill_all_alerts()
        self.clock.advance(_MONITOR_LOST_REPEAT_SECONDS * 2)
        self._tick()

        self.assertEqual(len(self.ui._audio.notify_calls), calls)
        self.assertEqual(len(self._journal()), 1)

    def test_ack_of_the_journal_line_stops_the_reminders(self):
        self._raise_loss()
        calls = len(self.ui._audio.notify_calls)
        lost_event = self._journal()[0]
        # ACK ghi CSV ở luồng nền; ở đây chỉ quan tâm việc NGỪNG NHẮC LẠI tiếng.
        self.ui._logger = _RecordingLogger(self.ui._logger)

        self.ui._ack_event(None, lost_event)
        self.clock.advance(_MONITOR_LOST_REPEAT_SECONDS * 2)
        self._tick()

        self.assertEqual(len(self.ui._audio.notify_calls), calls)
        self.assertTrue(self.ui._monitor_lost_open["silenced"])

    # ── phục hồi ────────────────────────────────────────────────────────────
    def test_recovery_after_the_loss_writes_monitor_up_and_sounds(self):
        self._raise_loss(at=1060.0)
        self.clock.advance(60)                       # 1120: mất 120 giây
        self._set("connected")
        self._tick()

        journal = self._journal()                    # mới nhất đứng đầu
        self.assertEqual([ev["event_type"] for ev in reversed(journal)],
                         [TYPE_MONITOR_LOST, TYPE_MONITOR_UP])
        self.assertEqual(
            journal[0]["message"], "Giám sát SolarWinds đã trở lại sau 2 phút"
        )
        self.assertEqual(
            self.ui._audio.notify_calls[-1][0],
            [(TYPE_MONITOR_UP, _MONITOR_NODE_NAME, TYPE_MONITOR_UP)],
        )
        rows = self._log_rows(TYPE_MONITOR_UP)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["acknowledged"], "Yes")

        key = EventFilter.target_key({"event_type": TYPE_MONITOR_UP,
                                      "node": _MONITOR_NODE_NAME})
        self.assertEqual(self.ui._pinned_incidents[key]["status"], "recovered")

    def test_recovery_message_counts_the_minutes_of_the_loss(self):
        self._raise_loss(at=1060.0)
        self.clock.advance(300)                      # mất 360 giây
        self._set("connected")
        self._tick()
        self.assertEqual(
            self._journal()[0]["message"], "Giám sát SolarWinds đã trở lại sau 6 phút"
        )

    def test_a_second_loss_is_a_new_round(self):
        self._raise_loss(at=1060.0)
        self.clock.advance(60)
        self._set("connected")
        self._tick()

        self.clock.advance(10)
        self._set("retrying", since=self.clock.value, reason="")
        self.clock.advance(_MONITOR_LOST_GRACE_SECONDS)
        self._tick()

        journal = self._journal()                    # mới nhất đứng đầu
        self.assertEqual([ev["event_type"] for ev in reversed(journal)],
                         [TYPE_MONITOR_LOST, TYPE_MONITOR_UP, TYPE_MONITOR_LOST])
        self.assertEqual(
            self.ui._audio.notify_calls[-1][0],
            [(TYPE_MONITOR_LOST, _MONITOR_NODE_NAME, TYPE_MONITOR_LOST)],
        )
        self.assertEqual(len(self._log_rows(TYPE_MONITOR_LOST)), 2)

    # ── dừng giám sát / không biết ──────────────────────────────────────────
    def test_stopping_the_monitor_ends_the_alert_without_a_recovery_sound(self):
        self._raise_loss()
        calls = len(self.ui._audio.notify_calls)

        self.ui._scraper.running = False
        self._tick()
        self.clock.advance(_MONITOR_LOST_REPEAT_SECONDS * 3)
        self._tick()

        self.assertEqual([ev["event_type"] for ev in self._journal()],
                         [TYPE_MONITOR_LOST])
        self.assertEqual(len(self.ui._audio.notify_calls), calls)
        self.assertIsNone(self.ui._monitor_lost_open)

    def test_nothing_happens_while_the_scraper_is_not_running(self):
        self.ui._scraper.running = False
        self._set("retrying", since=1000.0)
        self.clock.advance(_MONITOR_LOST_NO_ROWS_SECONDS * 2)
        self._tick()
        self.assertEqual(self._journal(), [])
        self.assertEqual(self.ui._audio.notify_calls, [])

    def test_an_unknown_health_is_never_reported(self):
        self.ui._scraper.set_health({"last_ok": 0.0, "rows": 0})
        self.clock.advance(5000)
        self._tick()
        self.assertEqual(self._journal(), [])
        self.assertEqual(self.ui._audio.notify_calls, [])

    def test_an_unknown_health_does_not_close_an_open_loss_either(self):
        self._raise_loss()
        self.ui._scraper.set_health({"last_ok": 0.0, "rows": 0})
        self.clock.advance(600)
        self._tick()
        self.assertEqual([ev["event_type"] for ev in self._journal()],
                         [TYPE_MONITOR_LOST])
        self.assertIsNotNone(self.ui._monitor_lost_open)

    def test_the_watch_loop_stays_scheduled_when_the_health_read_fails(self):
        scheduled = []

        def after(delay, callback):
            scheduled.append((delay, callback))
            return "job"

        class BrokenScraper:
            config = {"poll_interval": 20}

            def is_running(self):
                return True

            def get_health(self):
                raise RuntimeError("scraper hỏng")

        self.ui._scraper = BrokenScraper()
        self.ui.after = after

        self.ui._monitor_watch_loop()

        self.assertEqual(len(scheduled), 1)
        self.assertEqual(scheduled[0][0], _MONITOR_WATCH_INTERVAL_MS)
        self.assertEqual(scheduled[0][1], self.ui._monitor_watch_loop)


class MonitorLogReloadTests(unittest.TestCase):
    """Đợt mất giám sát CŨ trong log KHÔNG được nạp lại thành sự cố đang mở."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.csv_path = os.path.join(tmp.name, "scada_incidents.csv")
        logger = IncidentLogger(csv_path=self.csv_path)
        logger.log_incident({
            "time": "10/10/2026 10:00:00", "node": _MONITOR_NODE_NAME,
            "event_type": TYPE_MONITOR_LOST,
            "message": "Mất giám sát SolarWinds: lỗi kết nối, đang thử lại",
        })
        logger.log_incident({
            "time": "10/10/2026 10:02:00", "node": "TRAM-01",
            "event_type": TYPE_NODE, "message": "Node TRAM-01 is Down",
        })
        self.ui = make_ui(os.path.dirname(self.csv_path), logger=logger)

    def test_the_old_monitor_loss_is_not_reopened(self):
        self.ui._load_recent_incidents()

        monitor_key = EventFilter.target_key(
            {"event_type": TYPE_MONITOR_LOST, "node": _MONITOR_NODE_NAME}
        )
        self.assertNotIn(monitor_key, self.ui._pinned_incidents)
        # Không có cảnh báo MẤT GIÁM SÁT nào được mở lại (sự cố TRẠM bình thường
        # vẫn được nạp như cũ).
        self.assertEqual(
            {key for key in self.ui._active_critical_alerts if key[0] == TYPE_MONITOR_LOST},
            set(),
        )
        self.assertEqual(
            self.ui._active_critical_alerts, {(TYPE_NODE, "tram-01")}
        )
        # Sự cố TRẠM bình thường vẫn được nạp như cũ.
        self.assertEqual(
            self.ui._pinned_incidents["tram-01"]["status"], "down"
        )
        # Dòng cũ vẫn nằm trong nhật ký (lịch sử), không log/nhật ký mới nào sinh ra.
        self.assertTrue(any(ev.get("event_type") == TYPE_MONITOR_LOST
                            for ev in self.ui._incidents))
        rows = [row for row in self.ui._logger.read_incidents(limit=50)
                if row.get("event_type") == TYPE_MONITOR_LOST]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["acknowledged"], "No")


class NodeDownBehaviourUnchangedTests(unittest.TestCase):
    """Event SolarWinds thường không đổi hành vi khi thêm hai loại mới."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ui = make_ui(tmp.name)

    def test_node_down_and_recovery_keep_their_types_and_labels(self):
        down = "Node TRAM-01 is Down."
        up = "Node TRAM-01 is Up."
        raw = [
            {"time": "10/10/2026 10:00:00", "node": down, "message": down},
            {"time": "10/10/2026 10:05:00", "node": up, "message": up},
        ]
        filtered = EventFilter.filter_events(raw)
        self.assertEqual([ev["event_type"] for ev in filtered], [TYPE_NODE, TYPE_UP])
        self.assertEqual(_log_type_label(filtered[0]), "NODE DOWN")
        self.assertEqual(_log_type_label(filtered[1]), "NODE UP")
        self.ui._process_events(filtered)
        self.assertEqual(self.ui._active_critical_alerts, set())
        self.assertEqual([item[0] for item in
                          [i for call in self.ui._audio.notify_calls for i in call[0]]],
                         [TYPE_NODE, TYPE_UP])


if __name__ == "__main__":
    unittest.main()
