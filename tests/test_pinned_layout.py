"""Test cho pinned_layout.py (logic thuần Python, không cần tkinter)."""

import os
import sys
import unittest

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import pinned_layout


def _entry(node, types, time="", status="down"):
    return {
        "node": node,
        "types": set(types),
        "time": time,
        "status": status,
        "display_target": node,
    }


class SortEntriesTest(unittest.TestCase):
    def test_down_truoc_recovered_va_nghiem_trong_len_dau(self):
        interface = _entry("IF-1", {"INTERFACE_DOWN"}, "10/10/2026 10:07:00")
        node = _entry("NODE-1", {"NODE_DOWN"}, "10/10/2026 10:05:00")
        recovered = _entry("NODE-2", {"NODE_DOWN"}, "10/10/2026 10:09:00", status="recovered")
        sdh = _entry("SDH-1", {"SDH_DOWN"}, "")

        ordered = pinned_layout.sort_entries([interface, node, recovered, sdh])

        self.assertEqual(
            [e["node"] for e in ordered],
            ["NODE-1", "SDH-1", "IF-1", "NODE-2"],
        )
        self.assertEqual(ordered[0]["status"], "down")
        self.assertEqual(ordered[-1]["status"], "recovered")


class SummaryTextTest(unittest.TestCase):
    def test_du_ba_nhom(self):
        entries = []
        entries += [_entry("N%d" % i, {"NODE_DOWN"}) for i in range(2)]
        entries += [_entry("S1", {"SDH_STUCK"})]
        entries += [_entry("P%d" % i, {"INTERFACE_DOWN"}) for i in range(9)]

        self.assertEqual(
            pinned_layout.summary_text(entries),
            "ĐANG TỒN TẠI 12 · NODE 2 · SDH 1 · CỔNG 9",
        )

    def test_chi_co_cong_thi_khong_co_chu_node(self):
        entries = [_entry("P1", {"INTERFACE_DOWN"}), _entry("P2", {"INTERFACE_DOWN"})]
        text = pinned_layout.summary_text(entries)
        self.assertNotIn("NODE", text)
        self.assertIn("CỔNG 2", text)

    def test_chi_co_recovered(self):
        entries = [_entry("N1", {"NODE_DOWN"}, status="recovered")]
        self.assertEqual(pinned_layout.summary_text(entries), "ĐÃ PHỤC HỒI")

    def test_rong(self):
        self.assertEqual(pinned_layout.summary_text([]), "")


class ColumnCountTest(unittest.TestCase):
    def test_sau_su_co_mot_cot(self):
        self.assertEqual(pinned_layout.column_count(6, 600), 1)

    def test_bay_su_co_hai_cot(self):
        self.assertEqual(pinned_layout.column_count(7, 600), 2)

    def test_khung_hep_mot_cot(self):
        self.assertEqual(pinned_layout.column_count(20, 400), 1)


class BandColumnsTest(unittest.TestCase):
    def test_man_hinh_1280(self):
        self.assertEqual(pinned_layout.band_columns(1240), 4)

    def test_dai_hep_chi_mot_cot(self):
        self.assertEqual(pinned_layout.band_columns(200), 1)

    def test_qua_rong_thi_chan_o_sau_cot(self):
        self.assertEqual(pinned_layout.band_columns(5000), 6)

    def test_dai_vua(self):
        self.assertEqual(pinned_layout.band_columns(760), 3)


class BandVisibleRowsTest(unittest.TestCase):
    def test_khong_co_su_co_thi_khong_co_hang(self):
        self.assertEqual(pinned_layout.band_visible_rows(0, 4), 0)

    def test_ba_su_co_mot_hang(self):
        self.assertEqual(pinned_layout.band_visible_rows(3, 4), 1)

    def test_nam_su_co_hai_hang(self):
        self.assertEqual(pinned_layout.band_visible_rows(5, 4), 2)

    def test_muoi_lam_su_co_bon_hang(self):
        self.assertEqual(pinned_layout.band_visible_rows(15, 4), 4)

    def test_bon_muoi_su_co_van_toi_da_bon_hang(self):
        self.assertEqual(pinned_layout.band_visible_rows(40, 4), 4)


class ShortTimeTest(unittest.TestCase):
    def test_lay_gio_phut(self):
        self.assertEqual(pinned_layout.short_time("11/10/2026 13:05:09"), "13:05")

    def test_chuoi_rong(self):
        self.assertEqual(pinned_layout.short_time(""), "")


class ShortLabelTest(unittest.TestCase):
    def test_cong(self):
        self.assertEqual(pinned_layout.short_label({"INTERFACE_DOWN"}), "CỔNG")

    def test_node_uu_tien_hon_cong(self):
        self.assertEqual(pinned_layout.short_label({"NODE_DOWN", "INTERFACE_DOWN"}), "NODE")

    def test_sdh_treo(self):
        self.assertEqual(pinned_layout.short_label({"SDH_STUCK"}), "SDH TREO")


class ThumbnailSizeTest(unittest.TestCase):
    def test_vua_khung_va_giu_ti_le(self):
        width, height = pinned_layout.thumbnail_size(500, 240)
        self.assertLessEqual(width, 492)
        self.assertLessEqual(height, 232)
        self.assertAlmostEqual(width / height, 500 / 310, places=2)

    def test_khung_qua_nho_thi_lay_toi_thieu(self):
        self.assertEqual(pinned_layout.thumbnail_size(50, 50), (160, 100))


if __name__ == "__main__":
    unittest.main()
