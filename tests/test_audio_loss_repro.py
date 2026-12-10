"""tests/test_audio_loss_repro.py — TÁI HIỆN các đường làm MẤT âm báo (bản 2.1).

Mỗi test ở đây mô tả MỘT kịch bản cụ thể khiến một event THẬT đi qua được tới giao
diện (hoặc bị chặn ngay ở scraper) mà KHÔNG phát ra tiếng nào, và FAIL trên mã hiện
tại. Kịch bản bác bỏ được chỉ ghi trong báo cáo, không có test.

Bốn kịch bản (xem docstring từng test để biết chuỗi event đầu vào):

1. `TimeMarkerSwallowsRealEventsTests.test_repeated_down_of_a_station_is_swallowed_...`
   (a) Một hàng ngày/tháng MƠ HỒ bị `_parse_event_time` hiểu thành TƯƠNG LAI ⇒
   `_latest_event_time` vọt lên và KHÔNG bao giờ được hạ xuống ⇒ lần rớt LẠI thật
   của cùng trạm bị `_looks_like_stale_replay` coi là "bản in lại" và bỏ.
2. `...test_real_recovery_rows_are_swallowed_...`
   (a) Cùng mốc giờ tương lai đó ⇒ `_looks_like_past_insertion` bỏ MỌI câu PHỤC HỒI
   thật của cả phiên (không chuông phục hồi, sự cố không bao giờ đóng).
3. `UiLosesAudioAfterTheScraperDropsTheRecoveryTests...`
   (a)+(b) Câu Up bị bỏ ở scraper ⇒ bộ đếm sự cố lặp vẫn nhớ trạng thái "down" ⇒
   lần rớt LẠI thật trong vòng 120 giây bị coi là dòng lặp ⇒ giao diện KHÔNG gửi gì
   cho bộ phát âm thanh (không còi), dù khung cảnh báo đã mở lại.
4. `SoundTestButtonSilencesAnOpenIncidentTests...`
   (c) `stop_siren()` (nút THỬ CÒI / THỬ GIỌNG NÓI) tắt còi của sự cố THẬT đang mở
   mà không đồng bộ lại danh sách sự cố ⇒ sự cố vẫn mở nhưng còi im.

Đồng hồ tiêm được, backend giả, `start_worker=False`: không chạm Windows, không mở
trình duyệt, không ghi log vào thư mục thật của dự án.
"""

import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta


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

from alerts.audio_alert import AudioAlert, TYPE_NODE  # noqa: E402
from filters.event_filter import EventFilter, normalize_node_key  # noqa: E402
from filters.incident_tracker import IncidentTracker  # noqa: E402
from scraper import solarwinds_scraper as sw  # noqa: E402
from scraper.solarwinds_scraper import SolarWindsScraper  # noqa: E402
from storage.incident_logger import IncidentLogger  # noqa: E402
from ui_dashboard import UIScadaMonitor, _FILTER_ALL  # noqa: E402

# Không để test ghi vào logs/scraper_session.log thật của dự án.
sw.BASE_PATH = tempfile.mkdtemp(prefix="audio_loss_repro_")

OTHER = "Other-SW.spc-scada.com"
FLAP = "Flap-SW.spc-scada.com"

REPLAY_LOG_PREFIX = "Bỏ qua event cũ hiện lại với giờ lệch:"
PAST_INSERT_LOG_PREFIX = "Bỏ qua event cũ chen vào quá khứ:"


def iso(when: datetime) -> str:
    """Mốc giờ KHÔNG mơ hồ (ISO) — loại nhiễu ngày/tháng khỏi kịch bản."""
    return when.strftime("%Y-%m-%d %H:%M:%S")


def node_row(message: str, stamp: str, node: str = None) -> dict:
    """Một hàng event đúng dạng trang SolarWinds trả về sau khi qua bộ lọc.

    Trên trang thật thẻ `<a>` bọc CẢ câu nên `node` == `message`; loại sự cố lấy
    từ chính bộ lọc thật (`EventFilter.classify`), không phải chuỗi tự chế.
    """
    return {
        "time": stamp,
        "node": node if node is not None else message,
        "message": message,
        "event_type": EventFilter.classify(message),
    }


def down_row(station: str, stamp: str) -> dict:
    return node_row(f"Node {station} is Down.", stamp)


def up_row(station: str, stamp: str) -> dict:
    return node_row(f"Node {station} is Up.", stamp)


def future_ambiguous_stamp(now: datetime = None):
    """Chuỗi ngày Mỹ mà `_parse_event_time` hiểu SAI thành TƯƠNG LAI.

    Điều kiện (đúng như `_resolve_ambiguity`): nghĩa THẬT (tháng/ngày, kiểu Mỹ) đã
    ở QUÁ KHỨ, còn cách hiểu ngày/tháng (đọc TRƯỚC trong `_DATE_FORMATS`) rơi vào
    TƯƠNG LAI và GẦN mốc hiện tại hơn hẳn — nên cách hiểu tương lai được chọn.
    Chọn ứng viên có nghĩa THẬT gần nhất (hàng cũ trên trang, không phải hàng nửa
    năm trước). Trả về (chuỗi, giờ bị hiểu sai).
    """
    now = now or datetime.now()
    best = None
    for month in range(1, 13):
        for day in range(1, 13):
            if month == day:
                continue
            real = datetime(now.year, month, day, 7, 11)      # nghĩa THẬT (m/d)
            if real >= now:
                continue
            value = f"{month}/{day}/{now.year} 7:11 AM"
            misread = sw._parse_event_time(value, now)
            if misread is None or misread <= now:
                continue
            forward = (misread - now).total_seconds()
            backward = (now - real).total_seconds()
            # Phải GẦN hơn hẳn (lệch 1 ngày để không sát nút) và không quá xa.
            if forward + 86400 > backward or forward > 60 * 86400:
                continue
            if best is None or real > best[2]:
                best = (value, misread, real)
    if best is None:
        return None, None
    return best[0], best[1]


class ScraperHarness:
    """Chạy scraper thật qua đúng pipeline của `_handle_scrape_result`."""

    def __init__(self):
        self.emitted = []
        self.logged = []
        self.scraper = SolarWindsScraper(on_events=self.emitted.extend)
        real_log = self.scraper._session_log

        def spy(message):
            self.logged.append(message)
            real_log(message)

        self.scraper._session_log = spy

    def poll(self, rows: list) -> list:
        # `_handle_scrape_result` dựa vào _last_row_count để biết trang có dữ liệu.
        self.scraper._last_row_count = len(rows)
        return self.scraper._handle_scrape_result(list(rows))

    @property
    def replay_skips(self) -> list:
        return [m for m in self.logged if m.startswith(REPLAY_LOG_PREFIX)]

    @property
    def past_insertion_skips(self) -> list:
        return [m for m in self.logged if m.startswith(PAST_INSERT_LOG_PREFIX)]


class _PinEnabled:
    def get(self):
        return True


class FakeClock:
    def __init__(self, start: float = 0.0):
        self.value = float(start)

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float):
        self.value += float(seconds)


class FakeAudio:
    """Bộ phát âm thanh giả: ghi lại từng lượt `notify` và từng dòng log chẩn đoán."""

    def __init__(self):
        self.notify_calls = []      # (events, active)
        self.logs = []
        self.beep_calls = 0
        self.siren_active = False

    def is_muted(self, event_type):
        return False

    def notify(self, events, active):
        self.notify_calls.append((list(events), set(active)))
        self.siren_active = bool(active)

    def beep_warning(self, event_type=None):
        self.beep_calls += 1

    def sync_active(self, active):
        self.siren_active = bool(active)

    def adopt_silenced(self, active):
        pass

    def kill_switch(self):
        self.siren_active = False

    def _log(self, message):
        self.logs.append(message)


def make_ui(tmpdir, clock=None):
    """Giao diện thật (không vẽ): đủ thuộc tính cho `_process_events`."""
    ui = object.__new__(UIScadaMonitor)
    ui._pinned_incidents = {}
    ui._pinned_remove_jobs = {}
    ui._pin_active_var = _PinEnabled()
    ui._pinned_refresh_suspended = False
    ui._active_critical_alerts = set()
    ui._audio = FakeAudio()
    ui._siren_active = False
    ui._incidents = []
    ui._display_filter = _FILTER_ALL
    ui._incident_tracker = IncidentTracker(
        repeat_window_seconds=120, clock=clock or FakeClock()
    )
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


class TimeMarkerSwallowsRealEventsTests(unittest.TestCase):
    """(a) Mốc giờ bị một hàng ngày/tháng mơ hồ đẩy lên TƯƠNG LAI và không bao giờ hạ.

    `_latest_event_time` chỉ được gán ở HAI chỗ: `start()` (dòng 427 ⇒ None) và
    `_note_latest_event_time` (dòng 1377-1378, CHỈ tăng). Đăng nhập lại / dựng lại
    trình duyệt / hết phiên đều KHÔNG xoá nó (chú thích dòng 423-424: chỉ mục phụ
    có cùng vòng đời với PHIÊN, chỉ xoá trong `start()`).
    """

    def test_repeated_down_of_a_station_is_swallowed_when_the_time_marker_is_in_the_future(self):
        """Hai lần rớt THẬT của cùng trạm, có câu Up ở giữa (Down → Up → Down, 60 giây).

        ĐỐI CHỨNG: mốc giờ bình thường ⇒ cả ba hàng đều được phát.
        TÁI HIỆN: warm-up có một hàng `9/11/2026 7:11 AM` (nghĩa thật 11/09, nhưng
        bị hiểu thành 09/11 ⇒ TƯƠNG LAI ~25 ngày) ⇒ mốc giờ vọt lên tương lai; chuỗi
        Down → Up → Down lại vẫn phải được phát ĐỦ, không hàng nào bị quy tắc chống
        phát lại nuốt mất.

        Kỳ vọng đã đổi ở task-33: câu Up được thêm vào giữa hai lần Down. Quy tắc mới
        của scraper (`_NODE_DOWN_DUPLICATE_WINDOW_MINUTES`) gộp lần Down thứ hai với
        lần đầu khi CÙNG node, lệch ≤ 5 phút và KHÔNG có Up ở giữa — đúng quy tắc
        "một node đang Down không thể Down lại khi chưa có Up". Có Up ở giữa thì lần
        Down sau là rớt lại THẬT và phải luôn được báo, nên test này giữ đúng hình
        dạng đó thay vì khẳng định hành vi cũ (hai Down liền nhau không Up vẫn phát).
        """
        stamp, misread = future_ambiguous_stamp()
        self.assertIsNotNone(stamp, "không dựng được hàng ngày/tháng mơ hồ cho hôm nay")
        now = datetime.now()
        first = iso(now)
        recovered = iso(now + timedelta(seconds=30))
        second = iso(now + timedelta(seconds=60))

        # ── ĐỐI CHỨNG: mốc giờ đúng ⇒ Down, Up, Down lại đều được phát ──
        ok = ScraperHarness()
        ok.poll([down_row(OTHER, iso(now - timedelta(minutes=15)))])
        self.assertEqual([ev["time"] for ev in ok.poll([down_row(FLAP, first)])], [first])
        self.assertEqual([ev["time"] for ev in ok.poll([up_row(FLAP, recovered)])], [recovered])
        self.assertEqual([ev["time"] for ev in ok.poll([down_row(FLAP, second)])], [second])
        self.assertEqual(ok.replay_skips, [])

        # ── TÁI HIỆN ──
        h = ScraperHarness()
        h.poll([down_row(OTHER, stamp)])             # warm-up: hàng mơ hồ vào chỉ mục
        self.assertGreater(
            h.scraper._latest_event_time, datetime.now(),
            "hàng ngày/tháng mơ hồ phải bị hiểu thành TƯƠNG LAI thì mới tái hiện được",
        )
        self.assertEqual(h.scraper._latest_event_time, misread)
        self.assertEqual([ev["time"] for ev in h.poll([down_row(FLAP, first)])], [first])
        self.assertEqual([ev["time"] for ev in h.poll([up_row(FLAP, recovered)])], [recovered])

        batch = h.poll([down_row(FLAP, second)])
        self.assertEqual(
            [ev["time"] for ev in batch], [second],
            "lần rớt LẠI (thật) của cùng trạm bị bỏ như 'bản in lại' — mất tiếng cảnh báo",
        )

    def test_real_recovery_rows_are_swallowed_when_the_time_marker_is_in_the_future(self):
        """Câu PHỤC HỒI thật bị bỏ vì mốc của lượt TRƯỚC đang ở tương lai.

        ĐỐI CHỨNG: mốc giờ bình thường ⇒ câu "Node … is Up." được phát (có chuông).
        TÁI HIỆN: mốc tương lai ⇒ `_looks_like_past_insertion` (dòng 1429-1457) thấy
        `previous - when ≥ 10 phút` nên bỏ MỌI câu phục hồi của phiên: không chuông
        phục hồi và sự cố đang mở không bao giờ được đóng.
        """
        stamp, _misread = future_ambiguous_stamp()
        self.assertIsNotNone(stamp, "không dựng được hàng ngày/tháng mơ hồ cho hôm nay")
        now = datetime.now()
        up_stamp = iso(now + timedelta(seconds=30))

        # ── ĐỐI CHỨNG ──
        ok = ScraperHarness()
        ok.poll([down_row(OTHER, iso(now - timedelta(minutes=15)))])
        self.assertEqual([ev["time"] for ev in ok.poll([up_row(FLAP, up_stamp)])], [up_stamp])
        self.assertEqual(ok.past_insertion_skips, [])

        # ── TÁI HIỆN ──
        h = ScraperHarness()
        h.poll([down_row(OTHER, stamp)])
        self.assertGreater(h.scraper._latest_event_time, datetime.now())

        batch = h.poll([up_row(FLAP, up_stamp)])
        self.assertEqual(
            [ev["time"] for ev in batch], [up_stamp],
            "câu phục hồi THẬT bị bỏ như 'event cũ chen vào quá khứ' — không chuông, "
            "sự cố không đóng",
        )


class UiLosesAudioAfterTheScraperDropsTheRecoveryTests(unittest.TestCase):
    """(a)+(b) Câu Up bị bỏ ở scraper ⇒ bộ đếm sự cố lặp nuốt luôn lần rớt LẠI.

    `IncidentTracker` chỉ đúng khi MỌI câu Up tới được giao diện: nó nhớ
    (trạng thái, thời điểm ĐƯỢC BÁO) của mỗi mục tiêu trong cửa sổ 120 giây. Câu Up
    bị bỏ ở tầng scraper ⇒ bộ đếm vẫn giữ trạng thái "down" ⇒ lần Down kế tiếp trong
    vòng 120 giây là "dòng lặp" ⇒ `report_events` rỗng ⇒ `_process_events` KHÔNG gọi
    `_notify_audio` (dòng 2303: chỉ gọi khi `report_events` khác rỗng) ⇒ bộ phát âm
    thanh không hề biết sự cố mới đang mở.
    """

    def _run_sequence(self, ui, scraper, clock, warmup_row, flap_lines, start):
        """Chuỗi Down → Up → Down(kiểu khác) đúng thứ tự thời gian cũ → mới."""
        down_line, up_line, timeout_line = flap_lines
        scraper.poll([warmup_row])
        batch = scraper.poll([node_row(down_line, iso(start))])
        ui._process_events(batch)
        first_calls = len(ui._audio.notify_calls)

        up_batch = scraper.poll([node_row(up_line, iso(start + timedelta(seconds=30)))])
        ui._process_events(up_batch)

        clock.advance(60)
        late_batch = scraper.poll(
            [node_row(timeout_line, iso(start + timedelta(seconds=90)))]
        )
        ui._process_events(late_batch)
        return first_calls, up_batch, late_batch

    def test_lost_recovery_makes_the_next_real_down_silent_in_the_ui(self):
        now = datetime.now()
        down_line = f"Node {FLAP} is Down."
        up_line = f"Node {FLAP} is Up."
        # Câu THỨ HAI của cùng sự cố trạm (SolarWinds gửi câu timeout riêng): cùng
        # khoá mục tiêu nhưng KHÁC câu ⇒ không có "bản sinh đôi" ở tầng scraper.
        timeout_line = f"{FLAP} has stopped responding (Request Timed Out)"
        key = (TYPE_NODE, normalize_node_key(down_line))

        # ── ĐỐI CHỨNG: mốc giờ đúng ⇒ Up tới giao diện ⇒ lần rớt lại VẪN kêu ──
        tmp_ok = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_ok.cleanup)
        clock_ok = FakeClock()
        ui_ok = make_ui(tmp_ok.name, clock_ok)
        scraper_ok = ScraperHarness()
        first_calls, up_batch, late_batch = self._run_sequence(
            ui_ok, scraper_ok, clock_ok,
            down_row(OTHER, iso(now - timedelta(minutes=15))),
            (down_line, up_line, timeout_line), now,
        )
        self.assertEqual(len(up_batch), 1, "đối chứng: câu Up phải tới được giao diện")
        self.assertEqual(first_calls, 1)
        self.assertEqual(len(ui_ok._audio.notify_calls), 3)

        # ── TÁI HIỆN: mốc giờ bị đẩy lên tương lai ⇒ câu Up bị bỏ ở scraper ──
        stamp, _misread = future_ambiguous_stamp()
        self.assertIsNotNone(stamp, "không dựng được hàng ngày/tháng mơ hồ cho hôm nay")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        clock = FakeClock()
        ui = make_ui(tmp.name, clock)
        scraper = ScraperHarness()
        first_calls, up_batch, late_batch = self._run_sequence(
            ui, scraper, clock,
            down_row(OTHER, stamp), (down_line, up_line, timeout_line), now,
        )

        # Đã sửa (task-31): mốc giờ tương lai không còn làm scraper bỏ câu Up thật…
        self.assertEqual(len(up_batch), 1, "câu Up thật phải tới được giao diện")
        # …nên lần rớt LẠI vẫn mở cảnh báo và VẪN được gửi cho bộ phát âm thanh,
        # giống hệt đối chứng: Down, Up, Down lại = 3 lượt notify.
        self.assertIn(key, ui._active_critical_alerts)
        self.assertEqual(first_calls, 1)
        self.assertEqual(
            len(ui._audio.notify_calls), 3,
            "lần rớt LẠI thật phải được báo cho bộ phát âm thanh",
        )


class FakeAudioBackend:
    """Backend giả cho `AudioAlert` — không chạm API Windows."""

    def __init__(self):
        self.plays = []
        self.stops = 0
        self.siren_stops = 0

    def play_file(self, path, loop=False, volume=1.0, channel="one_shot"):
        self.plays.append((path, loop, volume, channel))
        return True

    def stop_file(self):
        self.stops += 1

    def stop_siren(self):
        self.siren_stops += 1

    def beep(self, freq, ms):
        pass

    def purge(self):
        pass


class FakeVoice:
    def announce_counts(self, counts):
        pass

    def restart(self):
        pass


def run_all_commands(audio):
    """Thi hành hết hàng đợi như luồng AudioPlayer thật (test không mở luồng)."""
    for cmd in audio.pending_commands():
        audio._run_command(cmd)


class SoundTestButtonSilencesAnOpenIncidentTests(unittest.TestCase):
    """(c) `stop_siren()` cắt MỌI tiếng (kể cả còi của sự cố thật) mà không đồng bộ
    lại danh sách sự cố còn tồn tại.

    `stop_siren()` = `stop_all_sounds()` (dòng 995-997): xếp lệnh `("stop",)` và đặt
    `_siren_type = None`. `_test_siren_sound` (ui_dashboard 3167-3169) và
    `_test_voice_sound` (3177-3184) chỉ gọi `after(3000, self._audio.stop_siren)`,
    KHÔNG gọi `sync_active(...)` như `_end_sound_test` (3203-3209). Vì `_notify_audio`
    chỉ chạy khi có event MỚI, còi của sự cố đang mở không bao giờ được dựng lại cho
    tới khi có event kế tiếp.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.incident = (TYPE_NODE, normalize_node_key("core-01"))

    def make_engine(self):
        audio = AudioAlert(
            sounds_dir=self.tmp,
            backend=FakeAudioBackend(),
            voice=FakeVoice(),
            start_worker=False,
        )
        audio.log_file = os.path.join(self.tmp, "audio_diagnostic.log")
        audio.notify([(TYPE_NODE, "core-01")], {self.incident})
        run_all_commands(audio)                       # còi của sự cố thật đang hú
        self.assertTrue(audio.siren_active)
        self.assertEqual(audio.pending_commands(), [])
        return audio

    def test_stop_siren_from_the_test_button_leaves_an_open_incident_silent(self):
        # ── ĐỐI CHỨNG: `_end_sound_test` (stop_siren + sync_active) trả còi lại ──
        good = self.make_engine()
        good.start_siren(TYPE_NODE)                   # nút "nghe thử loại cảnh báo"
        good.stop_siren()
        good.sync_active({self.incident})             # _end_sound_test: dòng 3207
        run_all_commands(good)
        self.assertTrue(good.siren_active)

        # ── TÁI HIỆN: nút THỬ CÒI / THỬ GIỌNG NÓI không đồng bộ lại ──
        bad = self.make_engine()
        bad.start_siren(TYPE_NODE)                    # ui_dashboard: dòng 3168/3190
        bad.stop_siren()                              # after(3000, stop_siren): 3169
        run_all_commands(bad)                         # luồng phát thi hành ("stop",)

        self.assertIn(self.incident, bad._active)     # sự cố THẬT vẫn đang mở
        self.assertTrue(
            bad.siren_active,
            "còi của sự cố đang mở đã bị nút THỬ CÒI tắt và KHÔNG có lệnh nào dựng "
            "lại (chỉ khi có event mới thì notify mới chạy)",
        )


if __name__ == "__main__":
    unittest.main()
