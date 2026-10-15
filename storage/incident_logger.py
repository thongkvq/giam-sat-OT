"""
storage/incident_logger.py
===========================
Ghi sự cố vào file CSV/Excel để lưu trữ nội bộ.
"""

import csv
import os
import re
import tempfile
import threading
from datetime import datetime
from typing import Optional

from filters.event_filter import (
    TYPE_SDH_SCREEN_UP,
    TYPE_SDH_UP,
    TYPE_UP,
    EventFilter,
    normalize_node_key,
)


_CSV_HEADERS = [
    "timestamp", "node", "event_type",
    "acknowledged", "ack_time", "ack_by"
]

# Giới hạn cứng số dòng lưu trong CSV để file không phình to vô hạn khi chạy
# dài ngày. Khi vượt ngưỡng, chỉ giữ lại _MAX_ROWS bản ghi mới nhất.
_MAX_ROWS = 20000
# Kiểm tra/cắt bớt sau mỗi _TRIM_EVERY lần ghi để không phải đọc lại cả file
# trên từng sự kiện (tránh chậm khi log lớn).
_TRIM_EVERY = 200

# Regex lọc IP và port khỏi tên trạm trước khi ghi log
_RE_IP   = re.compile(r'\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b')
_RE_PORT = re.compile(r':\d{2,5}\b')

# Hậu tố giờ kiểu Việt Nam ở cuối chuỗi: SA = sáng (AM), CH = chiều (PM).
# Chỉ khớp khi là một từ riêng (có khoảng trắng phía trước) ở cuối chuỗi.
_RE_VN_MERIDIEM = re.compile(r'\s+(SA|CH)$', re.IGNORECASE)

# Các định dạng timestamp chấp nhận được, xét theo thứ tự ưu tiên.
# Ưu tiên ngày-trước-tháng (kiểu VN) trước tháng-trước-ngày (kiểu US).
_TIMESTAMP_FORMATS = (
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y %I:%M:%S %p",
    "%d/%m/%Y %I:%M %p",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %I:%M %p",
    "%Y-%m-%d %H:%M:%S",
    "%d-%m-%Y %H:%M:%S",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%Y-%m-%d",
)

# Kích thước tối thiểu của một file CSV chỉ có dòng header (kèm BOM + CRLF).
_HEADER_BYTES = len(",".join(_CSV_HEADERS).encode("utf-8-sig")) + 2


def _parse_timestamp(ts: str) -> Optional[datetime]:
    """
    Parse timestamp ở nhiều định dạng khác nhau (nội bộ VN, SolarWinds, ISO).

    Trước khi parse: cắt khoảng trắng, bỏ phần micro giây (sau dấu '.'),
    đổi hậu tố 'SA' -> 'AM' và 'CH' -> 'PM' (không phân biệt hoa thường,
    chỉ khi là một từ riêng ở cuối chuỗi).

    Trả về datetime nếu parse được, None nếu không khớp định dạng nào.
    """
    if not isinstance(ts, str):
        return None
    text = ts.strip()
    if not text:
        return None
    # Bỏ micro giây: '30/07/2026 10:05:33.123456' -> '30/07/2026 10:05:33'
    text = text.split('.')[0].strip()
    if not text:
        return None
    # SA/CH -> AM/PM
    text = _RE_VN_MERIDIEM.sub(
        lambda m: " AM" if m.group(1).upper() == "SA" else " PM",
        text,
    )
    for fmt in _TIMESTAMP_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


class IncidentLogger:
    """
    Thread-safe logger ghi sự cố ra CSV.
    Hỗ trợ đánh dấu ACK và xuất Excel.
    """

    def __init__(self, csv_path: str = "logs/scada_incidents.csv"):
        self.csv_path = csv_path
        # RLock: các hàm đọc→sửa→ghi giữ khoá suốt chu trình, và chúng gọi
        # lại các helper cũng lấy khoá (_read_all/_write_all) nên phải reentrant.
        self._lock    = threading.RLock()
        self._write_count = 0
        self._last_read_ok = True
        self._ensure_file()
        self.rotate_logs(days=60) # Tự động dọn dẹp log quá cũ (60 ngày)
        self.trim_to_limit()      # Cắt bớt nếu file đã vượt giới hạn dòng

    # ─── Public API ──────────────────────────────────────────────────────────

    def log_incident(self, event: dict) -> bool:
        """
        Ghi một sự cố mới vào CSV.
        Chỉ ghi: {timestamp, node, event_type, acknowledged}.
        KHÔNG ghi IP, port, message theo tiêu chuẩn ATTT.

        Phục hồi SDH được ghi đúng loại riêng SDH_UP / SDH_SCREEN_UP (thay vì
        NODE_UP chung) để cột LOẠI của nhật ký, file CSV/Excel và câu đọc không
        lẫn tuyến SDH / màn hình ROI với một trạm mạng. Event đi qua
        `EventFilter.filter_events` đã mang sẵn loại riêng; phép đổi ở đây là bảo
        đảm cho nơi gọi thẳng `log_incident` mà không qua bộ lọc.
        Dòng CSV CŨ ghi NODE_UP vẫn đọc đúng là SDH UP vì
        `ui_dashboard._incident_from_log_row` phân loại lại theo tên trạm khi nạp.
        """
        try:
            event_type = event.get("event_type", "")
            if event_type == TYPE_UP:
                kind = EventFilter.recovery_kind(event)
                if kind in (TYPE_SDH_UP, TYPE_SDH_SCREEN_UP):
                    event_type = kind
            is_recovery = EventFilter.is_recovery_type(event_type)
            row = {
                "timestamp":    event.get("time", datetime.now().strftime("%d/%m/%Y %H:%M:%S")),
                "node":         self._sanitize_node(event.get("node", "")),
                "event_type":   event_type,
                "acknowledged": "Yes" if is_recovery else "No",
                "ack_time":     datetime.now().strftime("%d/%m/%Y %H:%M:%S") if is_recovery else "",
                "ack_by":       "System/Recovery" if is_recovery else "",
            }
            with self._lock:
                with open(self.csv_path, "a", newline="", encoding="utf-8-sig") as f:
                    writer = csv.DictWriter(f, fieldnames=_CSV_HEADERS)
                    writer.writerow(row)
                self._write_count += 1
                need_trim = self._write_count >= _TRIM_EVERY
                if need_trim:
                    self._write_count = 0   # đặt lại trong khoá
            # Cắt bớt định kỳ (ngoài lock vì trim_to_limit tự khóa lại).
            if need_trim:
                self.trim_to_limit()
            return True
        except Exception as e:
            print(f"[Logger] Lỗi ghi incident: {e}")
            return False

    def acknowledge_incident(self, timestamp: str, node: str, ack_by: str = "Operator") -> bool:
        """
        Đánh dấu một sự cố đã được xác nhận (ACK).
        Tìm theo timestamp + node, cập nhật cột acknowledged.
        """
        try:
            with self._lock:
                rows, ok = self._read_for_update()
                if not ok:
                    return False
                index = self._find_row(
                    rows, timestamp, node,
                    lambda row: row.get("acknowledged") == "No",
                )
                updated = index is not None
                if updated:
                    row = rows[index]
                    row["acknowledged"] = "Yes"
                    row["ack_time"]     = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                    row["ack_by"]       = ack_by

                if updated:
                    self._write_all(rows)
                return updated
        except Exception as e:
            print(f"[Logger] Lỗi ACK incident: {e}")
            return False

    def read_incidents(self, limit: int = 200, unacked_only: bool = False) -> list[dict]:
        """
        Đọc các sự cố gần nhất.
        limit: số dòng tối đa (lấy từ cuối)
        unacked_only: chỉ lấy chưa ACK
        """
        rows = self._read_all()
        if unacked_only:
            rows = [r for r in rows if r.get("acknowledged") == "No"]
        return rows[-limit:]

    def acknowledge_all_incidents(self, ack_by: str = "Operator") -> int:
        """ACK toàn bộ sự cố chưa xác nhận trong file và trả về số dòng đã đổi."""
        try:
            with self._lock:
                rows, ok = self._read_for_update()
                if not ok:
                    return 0
                ack_time = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                updated = 0
                for row in rows:
                    if (row.get("acknowledged") == "No"
                            and not EventFilter.is_recovery_type(row.get("event_type", ""))):
                        row["acknowledged"] = "Yes"
                        row["ack_time"] = ack_time
                        row["ack_by"] = ack_by
                        updated += 1
                if updated:
                    self._write_all(rows)
                return updated
        except Exception as e:
            print(f"[Logger] Lỗi ACK tất cả incident: {e}")
            return 0

    def delete_incident(self, timestamp: str, node: str, event_type: str = "") -> bool:
        """Xóa một incident khỏi CSV theo timestamp + node + event_type."""
        try:
            with self._lock:
                rows, ok = self._read_for_update()
                if not ok:
                    return False
                index = self._find_row(
                    rows, timestamp, node,
                    lambda row: not event_type or row.get("event_type") == event_type,
                )
                deleted = index is not None
                remaining = [row for i, row in enumerate(rows) if i != index]

                if deleted:
                    self._write_all(remaining)
                return deleted
        except Exception as e:
            print(f"[Logger] Lỗi xóa incident: {e}")
            return False

    def export_excel(self, output_path: Optional[str] = None) -> str:
        """Xuất tất cả incidents ra file Excel."""
        try:
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment

            if not output_path:
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                output_path = os.path.join(
                    os.path.dirname(self.csv_path),
                    f"scada_incidents_{ts}.xlsx"
                )

            rows  = self._read_all()
            wb    = openpyxl.Workbook()
            ws    = wb.active
            ws.title = "SCADA Incidents"

            # Header
            header_font = Font(bold=True, color="FFFFFF", size=11)
            header_fill = PatternFill("solid", fgColor="1a1a2e")
            for col_idx, header in enumerate(_CSV_HEADERS, 1):
                cell = ws.cell(row=1, column=col_idx, value=header.upper())
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = Alignment(horizontal="center")

            # Data
            for row_idx, row in enumerate(rows, 2):
                for col_idx, key in enumerate(_CSV_HEADERS, 1):
                    cell = ws.cell(row=row_idx, column=col_idx, value=row.get(key, ""))
                    # Tô màu dòng NODE_DOWN đỏ nhạt
                    if row.get("event_type") == "NODE_DOWN":
                        cell.fill = PatternFill("solid", fgColor="FFD7D7")
                    elif row.get("event_type") == "INTERFACE_DOWN":
                        cell.fill = PatternFill("solid", fgColor="FFF3CD")

            # Auto-width
            for col in ws.columns:
                max_len = max((len(str(c.value or "")) for c in col), default=10)
                ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 60)

            wb.save(output_path)
            return output_path
        except Exception as e:
            print(f"[Logger] Lỗi xuất Excel: {e}")
            return ""

    def get_stats_today(self) -> dict:
        """Thống kê sự cố trong ngày hôm nay (Hỗ trợ đa định dạng ngày)."""
        today = datetime.now().date()
        rows  = self._read_all()
        today_rows = []
        for r in rows:
            dt = _parse_timestamp(r.get("timestamp", ""))
            # Dòng không parse được KHÔNG tính là hôm nay (không bị reset xoá).
            if dt is not None and dt.date() == today:
                today_rows.append(r)

        node_events      = [r for r in today_rows if r.get("event_type") == "NODE_DOWN"]
        interface_events = [r for r in today_rows if r.get("event_type") == "INTERFACE_DOWN"]
        unacked          = [
            r for r in today_rows
            if r.get("acknowledged") == "No"
            and not EventFilter.is_recovery_type(r.get("event_type", ""))
        ]
        return {
            "total":     len(today_rows),
            "node_down": len(node_events),
            "if_down":   len(interface_events),
            "unacked":   len(unacked),
        }

    def reset_today_stats(self) -> bool:
        """
        Xóa mềm (soft-delete) toàn bộ bản ghi của ngày hôm nay khỏi CSV.
        Mục đích: reset bộ đếm UI về 0 mà không mất log của ngày khác.
        """
        try:
            with self._lock:
                today = datetime.now().date()
                rows, ok = self._read_for_update()
                if not ok:
                    return False
                filtered = []
                for r in rows:
                    dt = _parse_timestamp(r.get("timestamp", ""))
                    if dt is not None and dt.date() == today:
                        continue    # bản ghi của hôm nay -> bỏ
                    filtered.append(r)  # ngày khác / không parse được -> giữ
                self._write_all(filtered)
                return True
        except Exception as e:
            print(f"[Logger] Lỗi reset stats: {e}")
            return False

    def trim_to_limit(self, max_rows: int = _MAX_ROWS) -> int:
        """Giữ lại tối đa max_rows bản ghi mới nhất, xóa phần cũ dư ra.

        Trả về số dòng đã xóa. Đây là hàng rào cứng chống file CSV phình to
        vô hạn khi ứng dụng chạy liên tục nhiều tháng.
        """
        try:
            with self._lock:
                rows, ok = self._read_for_update()
                if not ok:
                    return 0
                if len(rows) <= max_rows:
                    return 0
                removed = len(rows) - max_rows
                self._write_all(rows[-max_rows:])  # Các dòng mới nằm ở cuối file.
                print(f"[Logger] Đã cắt bớt {removed} bản ghi cũ (giới hạn {max_rows} dòng).")
                return removed
        except Exception as e:
            print(f"[Logger] Lỗi cắt giới hạn log: {e}")
            return 0

    def rotate_logs(self, days: int = 60):
        """Xóa các bản ghi cũ hơn số ngày quy định để bảo vệ SSD và hiệu năng."""
        try:
            import time as _time
            with self._lock:
                rows, ok = self._read_for_update()
                if not ok:
                    return
                if not rows: return

                cutoff = _time.time() - (days * 86400)
                new_rows = []
                removed_count = 0

                for row in rows:
                    dt = _parse_timestamp(row.get("timestamp", ""))
                    if dt is None:
                        # Không đọc được thời gian -> GIỮ LẠI (an toàn dữ liệu).
                        new_rows.append(row)
                        continue
                    if dt.timestamp() > cutoff:
                        new_rows.append(row)
                    else:
                        removed_count += 1

                if removed_count > 0:
                    self._write_all(new_rows)
                    print(f"[Logger] Đã dọn dẹp {removed_count} bản ghi cũ (> {days} ngày).")
        except Exception as e:
            print(f"[Logger] Lỗi xoay vòng log: {e}")

    # ─── Internal ────────────────────────────────────────────────────────────

    @staticmethod
    def _sanitize_node(node: str) -> str:
        """
        Làm sạch tên trạm: xóa địa chỉ IP và port số trước khi ghi log.
        Ví dụ: 'Node 172.31.1.5:8080 Down' → 'Node  Down'
        """
        sanitized = _RE_IP.sub("", node)
        sanitized = _RE_PORT.sub("", sanitized)
        return sanitized.strip()

    def _find_row(self, rows, timestamp: str, node: str, extra):
        """
        Vị trí dòng log ứng với (thời điểm, trạm) và điều kiện `extra`; None nếu không có.
        Ưu tiên dòng có tên TRÙNG KHÍT; chỉ khi không có mới so theo khoá trạm đã chuẩn hoá
        (cho dòng cũ/tên đã rút gọn). Nhờ vậy nhiều dòng cùng trạm cùng phút không bị nhầm.
        """
        target_node = self._sanitize_node(node)
        target_key = self.node_key(node)
        fallback = None
        for index, row in enumerate(rows):
            if row.get("timestamp") != timestamp or not extra(row):
                continue
            if row.get("node") == target_node:
                return index
            if fallback is None and self.node_key(row.get("node", "")) == target_key:
                fallback = index
        return fallback

    @staticmethod
    def node_key(node: str) -> str:
        """Khoá tên trạm để đối chiếu/ghép cặp Down–Up — DÙNG CHUNG với ghim sự
        cố, cảnh báo đang tồn tại trên UI và bộ phát âm thanh
        (`filters.event_filter.normalize_node_key`).

        Log CSV vẫn ghi tên trạm thô như cũ; chỉ phần ĐỐI CHIẾU dùng khoá này,
        nhờ đó bản ghi cũ (node còn cả câu kèm chữ Up/Down) vẫn khớp được.
        """
        return normalize_node_key(IncidentLogger._sanitize_node(node or ""))

    def _ensure_file(self):
        """Tạo thư mục và file CSV nếu chưa có."""
        os.makedirs(os.path.dirname(self.csv_path), exist_ok=True)
        if not os.path.isfile(self.csv_path):
            with open(self.csv_path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=_CSV_HEADERS)
                writer.writeheader()

    def _read_all(self) -> list[dict]:
        """Đọc toàn bộ CSV. Trả [] khi file chưa có HOẶC đọc lỗi."""
        with self._lock:
            rows, ok = self._read_all_strict()
            self._last_read_ok = ok
            return rows

    def _read_all_strict(self) -> tuple[list[dict], bool]:
        """Trả về (rows, ok). ok=False khi file đang có mà mở/parse lỗi."""
        try:
            if not os.path.isfile(self.csv_path):
                return [], True
            with open(self.csv_path, "r", encoding="utf-8-sig", newline="") as f:
                return list(csv.DictReader(f)), True
        except Exception:
            return [], False

    def _read_for_update(self) -> tuple[list[dict], bool]:
        """
        Đọc dữ liệu cho chu trình đọc → sửa → ghi.
        ok=False nghĩa là KHÔNG được ghi đè (đọc lỗi / đọc hụt), tránh biến
        file CSV thành rỗng và mất toàn bộ dữ liệu.
        """
        rows = self._read_all()
        ok = self._last_read_ok
        if ok and not rows and self._file_has_data():
            ok = False  # file có dữ liệu nhưng đọc ra rỗng -> coi như đọc lỗi
        return rows, ok

    def _file_has_data(self) -> bool:
        """True nếu file CSV có nhiều hơn một dòng header."""
        try:
            if not os.path.isfile(self.csv_path):
                return False
            return os.path.getsize(self.csv_path) > _HEADER_BYTES + 5
        except OSError:
            return True  # không kiểm tra được -> coi như có dữ liệu (không ghi đè)

    def _write_all(self, rows: list[dict]):
        """Ghi nguyên tử: ghi ra file tạm cùng thư mục rồi os.replace."""
        with self._lock:
            directory = os.path.dirname(self.csv_path) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".incidents-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as f:
                    writer = csv.DictWriter(f, fieldnames=_CSV_HEADERS)
                    writer.writeheader()
                    writer.writerows(rows)
                os.replace(tmp_path, self.csv_path)
            except Exception:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                raise
