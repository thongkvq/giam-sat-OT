"""Bốn lỗi thật của scraper SolarWinds (dữ liệu trang 14/10/2026):

1. `_parse_event_time("10/12/2026 5:55 AM")` đọc ngược thành 10 tháng 12 vì thử
   `%d/%m` trước ⇒ quanh ngày 12→13 thứ tự cũ→mới sai, `_latest_event_time` kẹt ở
   một mốc tương lai và `_looks_like_stale_replay` bỏ oan event cổng chập chờn.
2. Hai hàng GIỐNG HỆT nhau trong cùng một phút là HAI event thật (cổng chập chờn)
   nhưng bị `seen` gộp làm một.
3. Dấu vân tay cắt câu ở 60 ký tự: câu cổng dài hơn 60 ký tự chỉ khác từ cuối
   Up/Down nên bị coi là cùng một event.
4. `document.querySelectorAll('tr, ...')` trong `js_script` trả cả `<tr>` bao ngoài
   của bảng lồng nhau ⇒ event rác đổi dấu vân tay mỗi lần trang đổi.

Mọi test đi qua đúng đường warm-up → `_enqueue_new_events` → `_take_pending_events`
(trừ hai test đọc thẳng JS/`_scrape_events`, cũng dùng đúng hàm thật).
"""

import json
import re
import tempfile
import unittest
from datetime import datetime
from unittest import mock

from scraper import solarwinds_scraper as sw
from scraper.solarwinds_scraper import SolarWindsScraper

# Không để test ghi vào logs/scraper_session.log thật của dự án.
sw.BASE_PATH = tempfile.mkdtemp(prefix="scraper_occurrence_test_")

NOW = datetime(2026, 10, 12, 12, 0, 0)          # giờ máy lúc sự cố 12/10/2026
EVENTS_URL = "https://sw.example/Orion/NetPerfMon/Events.aspx"

SW1 = "Bc-SW1.spc-scada.com"
DULONG = "110kV-DuLong-SW.spc-scada.com"
OTHER = "Other-SW.spc-scada.com"

INTERFACE = f"{SW1} - GigabitEthernet1/0/21 · BC-SW-bak"
# Câu cổng thật dài hơn 60 ký tự, chỉ khác nhau ở từ CUỐI: cắt 60 ký tự là giống hệt.
LONG_PREFIX = f"{INTERFACE} Down/Up liên tục, đã kiểm tra cáp quang và SFP, node "
LONG_DOWN = f"{LONG_PREFIX}Down"
LONG_UP = f"{LONG_PREFIX}Up"


def raw(time: str, message: str, node=None) -> dict:
    """Một hàng thô đúng dạng JS đọc từ trang (chưa qua filter).

    Không truyền `node` thì lấy theo đúng JS: thẻ `<a>` trên trang thật bọc cả câu
    nên node == message; không có thẻ `<a>` thì JS cắt phần trước ' - '.
    """
    if node is None:
        parts = message.split(" - ")
        node = parts[0].strip() if len(parts) > 1 else message
    return {"time": time, "node": node, "message": message}


def indexed(rows: list) -> list:
    """Hàng thô kèm `occurrence` — đúng thứ `_scrape_events` trả ra.

    Hàng thứ nhất (CŨ NHẤT) = 1, các hàng giống hệt nhau phía trên (mới hơn) tăng dần.
    """
    out = []
    minimum = {}
    for row in rows:
        minimum[(row["time"], row["message"])] = 0
    for row in reversed(rows):
        key = (row["time"], row["message"])
        minimum[key] += 1
        event = dict(row)
        event["occurrence"] = minimum[key]
        event.setdefault("event_type", "down")
        out.append(event)
    out.reverse()
    return out


class PipelineHarness:
    """Chạy scraper thật qua đúng pipeline `_handle_scrape_result` dùng."""

    def __init__(self):
        self.emitted = []
        self.scraper = SolarWindsScraper(on_events=self.emitted.extend)

    def poll(self, rows: list) -> list:
        self.scraper._last_row_count = len(rows)
        return self.scraper._handle_scrape_result(indexed(rows))

    def times(self) -> list:
        return [ev["time"] for ev in self.emitted]


class PageStub:
    """Trang giả cho `_scrape_events`: chỉ trả các hàng thô đã dựng sẵn."""

    def __init__(self, rows):
        self._url = EVENTS_URL
        self.rows = rows
        self.frames = []

    @property
    def main_frame(self):
        return self

    @property
    def url(self):
        return self._url

    def reload(self, **kwargs):
        return None

    def evaluate(self, script):
        if "password" in script:          # dò trang login: đây không phải trang login
            return False
        return [dict(row) for row in self.rows]


class NodeStub:
    """Dựng lại thẻ <tr> giả để chạy đúng `js_script` của scraper bằng JavaScript thật.

    Dùng Node.js (nếu có) chứ không đoán: `js_script` là chuỗi, chỉ có cách chạy nó
    mới biết nó đọc hàng lồng nhau thế nào.
    """

    def __init__(self, rows_xml: str, cell_tag: str = "span"):
        self.rows_html = rows_xml
        self.cell_tag = cell_tag

    @staticmethod
    def available() -> bool:
        import shutil
        return shutil.which("node") is not None

    def _document_javascript(self) -> str:
        """DOM tối thiểu, chỉ đủ cho `js_script` dùng: hàng/cell thật, có hàng lồng nhau."""
        return f"""
const CELL_TAG = {json.dumps(self.cell_tag)};
const asList = (items) => {{ const list = items.slice(); list.item = (i) => list[i]; return list; }};
class FakeCell {{
    constructor(html) {{ this._html = html; this._children = []; }}
    get tagName() {{ return 'TD'; }}
    get innerText() {{ return this._html.replace(/<[^>]*>/g, ''); }}
    getElementsByTagName(tag) {{
        if (tag.toLowerCase() !== CELL_TAG) return asList([]);
        return asList(this._children.filter((c) => c instanceof FakeCell));
    }}
    querySelector(sel) {{
        const link = /<a[^>]*>([\\s\\S]*?)<\\/a>/i.exec(this._html);
        return (sel === 'a' && link) ? {{ innerText: link[1] }} : null;
    }}
}}
class FakeRow {{
    constructor(cells) {{
        this._cells = cells;
        this._children = [];
        cells.forEach((cell) => {{
            if (cell instanceof FakeRow) this._children.push(cell);
        }});
    }}
    get children() {{ return this._cells; }}
    getElementsByTagName(tag) {{
        return tag.toLowerCase() === 'tr' ? asList(this._children) : asList([]);
    }}
    querySelectorAll(sel) {{
        return sel === 'td' ? asList(this._cells.filter((c) => c instanceof FakeCell)) : asList([]);
    }}
}}
// Cell chứa bảng con: những <tr> nằm trong cell này là "hàng bên trong" của cell.
function cell(html, nestedRows) {{
    const c = new FakeCell(html);
    (nestedRows || []).forEach((row) => c._children.push(row));
    return c;
}}
function tr(cells) {{ return new FakeRow(cells); }}
const ROWS = [];
{self.rows_html}
const document = {{
    // querySelectorAll phải trả NodeList (có .forEach/.length) như trình duyệt thật.
    querySelectorAll: (sel) => asList(sel.includes('tr') ? ROWS : []),
    getElementsByTagName: (tag) => asList(tag.toLowerCase() === 'tr' ? ROWS : []),
    querySelector: () => null,
}};
"""

    def run_script(self, script: str):
        import subprocess

        js = (self._document_javascript()
              + f"\nconst __rows = ({script})();\nconsole.log(JSON.stringify(__rows));\n")
        done = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        if done.returncode != 0:
            raise AssertionError(f"node chạy js_script lỗi: {done.stderr.strip()[-400:]}")
        return json.loads(done.stdout.strip().splitlines()[-1])


class ParseEventTimeTests(unittest.TestCase):
    def test_ambiguous_date_prefers_the_reading_closest_to_now(self):
        """10/12/2026 với giờ máy 12/10/2026 phải là 12 tháng 10, không phải 10 tháng 12."""
        self.assertEqual(
            sw._parse_event_time("10/12/2026 5:55 AM", now=NOW),
            datetime(2026, 10, 12, 5, 55),
        )
        self.assertEqual(
            sw._parse_event_time("12/10/2026 5:55 AM", now=NOW),
            datetime(2026, 10, 12, 5, 55),
        )

    def test_day_over_twelve_still_parses_as_day_first(self):
        self.assertEqual(
            sw._parse_event_time("13/10/2026 07:11", now=NOW),
            datetime(2026, 10, 13, 7, 11),
        )

    def test_vietnamese_suffixes_are_kept(self):
        self.assertEqual(
            sw._parse_event_time("14/10/2026 5:55 SA", now=NOW),
            datetime(2026, 10, 14, 5, 55),
        )
        self.assertEqual(
            sw._parse_event_time("14/10/2026 5:55 CH", now=NOW),
            datetime(2026, 10, 14, 17, 55),
        )

    def test_real_orion_day_is_still_month_first(self):
        """Trên SolarWinds thật ngày in kiểu Mỹ: 10/14/2026 là 14 tháng 10."""
        self.assertEqual(
            sw._parse_event_time("10/14/2026 5:55 AM", now=NOW),
            datetime(2026, 10, 14, 5, 55),
        )

    def test_unparsable_time_is_none(self):
        self.assertIsNone(sw._parse_event_time("không rõ", now=NOW))
        self.assertIsNone(sw._parse_event_time("", now=NOW))

    def test_iso_and_date_only_forms_still_parse(self):
        self.assertEqual(
            sw._parse_event_time("2026-10-14 05:55:00", now=NOW),
            datetime(2026, 10, 14, 5, 55),
        )
        self.assertEqual(
            sw._parse_event_time("14/10/2026", now=NOW),
            datetime(2026, 10, 14, 0, 0),
        )

    def test_order_around_the_twelfth_is_oldest_first(self):
        """Trang in 13/10 rồi 12/10 (mới nhất trên cùng): phải đảo thành 12/10 trước."""
        page_order = [
            {"time": "13/10/2026 7:11 AM", "node": SW1, "message": f"Node {SW1} is Down."},
            {"time": "12/10/2026 5:55 AM", "node": SW1, "message": f"Node {SW1} is Down."},
        ]

        ordered = SolarWindsScraper._order_oldest_first(page_order)

        self.assertEqual(
            [ev["time"] for ev in ordered],
            ["12/10/2026 5:55 AM", "13/10/2026 7:11 AM"],
        )


class DuplicateRowInSameMinuteTests(unittest.TestCase):
    def test_second_identical_row_in_the_same_minute_is_emitted_once(self):
        """Warm-up 1 dòng Down 5:41 → lượt sau 2 dòng giống hệt ⇒ phát đúng 1 event."""
        h = PipelineHarness()
        down = [raw("10/14/2026 5:41 AM", f"Node {SW1} is Down.")]

        self.assertEqual(h.poll(down), [])                 # warm-up: không phát
        self.assertFalse(h.scraper._is_first_poll)

        batch = h.poll(down + [dict(down[0])])
        self.assertEqual(len(batch), 1)
        self.assertEqual(h.times(), ["10/14/2026 5:41 AM"])

        # Lượt sau nữa trang vẫn 2 dòng đó: không phát thêm gì.
        self.assertEqual(h.poll(down + [dict(down[0])]), [])
        self.assertEqual(h.times(), ["10/14/2026 5:41 AM"])
        self.assertEqual(len(h.scraper._pending_events), 0)

    def test_single_row_keeps_the_old_fingerprint(self):
        """Hàng thứ nhất giữ dấu vân tay như cũ để không phát lại event đã thấy."""
        once = indexed([raw("10/14/2026 5:41 AM", f"Node {SW1} is Down.", node=SW1)])
        twice = indexed([raw("10/14/2026 5:41 AM", f"Node {SW1} is Down.", node=SW1),
                         raw("10/14/2026 5:41 AM", f"Node {SW1} is Down.", node=SW1)])

        self.assertEqual([ev["occurrence"] for ev in twice], [2, 1])

        self.assertEqual(
            SolarWindsScraper._event_fingerprint(once[0]),
            f"10/14/2026 5:41 AM|{SW1}|Node {SW1} is Down.",
        )
        self.assertEqual(
            SolarWindsScraper._event_fingerprint(twice[1]),   # hàng CŨ NHẤT = hàng thứ nhất
            f"10/14/2026 5:41 AM|{SW1}|Node {SW1} is Down.",
        )
        self.assertNotEqual(
            SolarWindsScraper._event_fingerprint(twice[0]),
            SolarWindsScraper._event_fingerprint(twice[1]),
        )

    def test_a_third_identical_row_is_emitted_too(self):
        """Cổng chập chờn 3 lần trong cùng một phút: mỗi lần là một event thật."""
        h = PipelineHarness()
        down = raw("10/14/2026 5:41 AM", f"Node {SW1} is Down.")

        h.poll([dict(down)])
        self.assertEqual(len(h.poll([dict(down), dict(down)])), 1)
        self.assertEqual(len(h.poll([dict(down), dict(down), dict(down)])), 1)
        self.assertEqual(len(h.scraper._pending_events), 0)

    def test_raw_duplicate_rows_survive_scrape_dedup(self):
        """`seen` trong `_scrape_events` không được gộp hai hàng giống hệt."""
        scraper = SolarWindsScraper()
        page = PageStub([
            raw("10/14/2026 5:41 AM", f"Node {SW1} is Down."),
            raw("10/14/2026 5:41 AM", f"Node {SW1} is Down."),
        ])

        events = scraper._scrape_events(page, EVENTS_URL)

        self.assertEqual(len(events), 2)
        self.assertEqual(sorted(ev["occurrence"] for ev in events), [1, 2])


class FlappingInterfaceTests(unittest.TestCase):
    """Chuỗi thật 14/10/2026: Down 5:41 → Up 5:43 → Down 5:43 → Up 5:44."""

    def test_every_flap_is_emitted_in_order(self):
        h = PipelineHarness()
        h.poll([raw("10/14/2026 5:41 AM", f"Node {OTHER} is Down.")])   # warm-up

        polls = [
            ("10/14/2026 5:41 AM", f"Node {SW1} is Down."),
            ("10/14/2026 5:43 AM", f"Node {SW1} is Up."),
            ("10/14/2026 5:43 AM", f"Node {SW1} is Down."),
            ("10/14/2026 5:44 AM", f"Node {SW1} is Up."),
        ]
        for stamp, message in polls:
            batch = h.poll([raw(stamp, message)])
            self.assertEqual([ev["time"] for ev in batch], [stamp], message)

        self.assertEqual(h.times(), [stamp for stamp, _ in polls])

    def test_long_interface_messages_differing_only_at_the_tail_are_both_emitted(self):
        """Hai câu > 60 ký tự chỉ khác từ cuối Up/Down cùng phút: không được gộp."""
        h = PipelineHarness()
        h.poll([raw("10/14/2026 5:41 AM", f"Node {OTHER} is Down.")])   # warm-up

        first = h.poll([raw("10/14/2026 5:43 AM", LONG_DOWN)])
        second = h.poll([raw("10/14/2026 5:43 AM", LONG_UP)])

        self.assertGreater(len(LONG_DOWN), 60)
        self.assertEqual(LONG_DOWN[:60], LONG_UP[:60])            # cắt 60 ký tự là giống hệt
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(h.times(), ["10/14/2026 5:43 AM", "10/14/2026 5:43 AM"])
        self.assertNotEqual(
            SolarWindsScraper._event_fingerprint(first[0]),
            SolarWindsScraper._event_fingerprint(second[0]),
        )

    def test_time_index_uses_the_whole_message(self):
        """`_event_time_key` không được cắt câu ở 60 ký tự."""
        down = {"time": "10/14/2026 5:43 AM", "node": SW1, "message": LONG_DOWN}
        up = {"time": "10/14/2026 5:43 AM", "node": SW1, "message": LONG_UP}

        self.assertNotEqual(
            SolarWindsScraper._event_time_key(down),
            SolarWindsScraper._event_time_key(up),
        )


@unittest.skipUnless(NodeStub.available(), "không có node để chạy js_script")
class NestedTableJavascriptTests(unittest.TestCase):
    """`js_script` phải bỏ qua hàng bao ngoài và chỉ lấy ô con trực tiếp."""

    @classmethod
    def setUpClass(cls):
        with open(sw.__file__, encoding="utf-8") as source:
            script = re.search(r'js_script = r?"""(.*?)"""', source.read(), re.S)
        if not script:
            raise AssertionError("không tìm thấy js_script trong solarwinds_scraper.py")
        cls.script = script.group(1)

    def test_outer_row_with_nested_table_is_ignored(self):
        """Hàng bao ngoài (ô gộp chữ của mọi hàng con) không được sinh event rác."""
        rows_xml = """
const INNER = [
    tr([cell('10/14/2026 5:50 AM'),
        cell('110kV-DuLong-SW.spc-scada.com has stopped responding')]),
];
// Hàng bao ngoài: ô đầu gộp chữ của CẢ bảng con (dài hơn 30 ký tự, có chứa ngày).
ROWS.push(tr([cell('10/14/2026 5:50 AM 110kV-DuLong-SW.spc-scada.com has stopped ' +
                   'responding (Request Timed Out) 110kV-DuLong-SW.spc-scada.com is Down.',
                   INNER)]));
ROWS.push(INNER[0]);
ROWS.push(tr([cell('10/14/2026 5:43 AM'),
              cell('Node 110kV-DuLong-SW.spc-scada.com is Down.')]));
ROWS.push(tr([cell('10/14/2026 5:41 AM'),
              cell('<a>Bc-SW1.spc-scada.com - GigabitEthernet1/0/21</a> Down')]));
ROWS.push(tr([cell('10/14/2026 5:40 AM'), cell('ngắn')]));   // câu quá ngắn
"""
        results = NodeStub(rows_xml).run_script(self.script)

        # Hàng bao ngoài và hàng câu quá ngắn bị bỏ: chỉ còn 3 hàng lá hợp lệ.
        self.assertEqual(len(results), 3)
        self.assertEqual([r["message"] for r in results],
                         [f"{DULONG} has stopped responding",
                          f"Node {DULONG} is Down.",
                          f"{SW1} - GigabitEthernet1/0/21 Down"])
        self.assertEqual([r["time"] for r in results],
                         ["10/14/2026 5:50 AM", "10/14/2026 5:43 AM", "10/14/2026 5:41 AM"])
        # node lấy từ thẻ <a> đầu tiên trong ô thông báo (giữ nguyên cách cũ).
        self.assertEqual(results[2]["node"], f"{SW1} - GigabitEthernet1/0/21")

    def test_time_cell_must_be_short_and_start_with_a_date(self):
        """Ô gộp chữ của cả bảng con không được nhận làm ô giờ."""
        merged = ("10/14/2026 5:50 AM 110kV-DuLong-SW.spc-scada.com has stopped responding "
                  "(Request Timed Out) 110kV-DuLong-SW.spc-scada.com is Down.")
        self.assertGreater(len(merged), 30)
        rows_xml = f"""
ROWS.push(tr([cell({json.dumps(merged)}), cell('Node 110kV-DuLong-SW.spc-scada.com is Down.')]));
"""
        results = NodeStub(rows_xml).run_script(self.script)

        self.assertEqual(results, [])

    def test_whitespace_and_newlines_are_collapsed(self):
        message = "  Node   110kV-DuLong-SW.spc-scada.com\n   is  Down.\n"
        node = "Bc-SW1.spc-scada.com -\n   GigabitEthernet1/0/21"
        rows_xml = f"""
ROWS.push(tr([cell('  10/14/2026 5:43 AM '),
              cell('<a>' + {json.dumps(node)} + '</a> ' + {json.dumps(message)})]));
"""
        results = NodeStub(rows_xml).run_script(self.script)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["time"], "10/14/2026 5:43 AM")
        self.assertEqual(results[0]["message"], f"{SW1} - GigabitEthernet1/0/21 Node {DULONG} is Down.")
        self.assertEqual(results[0]["node"], f"{SW1} - GigabitEthernet1/0/21")


if __name__ == "__main__":
    unittest.main()
