"""
storage/incident_logger.py
===========================
Ghi sự cố vào file CSV/Excel để lưu trữ nội bộ.
"""

import csv
import os
import re
import threading
from datetime import datetime
from typing import Optional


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


class IncidentLogger:
    """
    Thread-safe logger ghi sự cố ra CSV.
    Hỗ trợ đánh dấu ACK và xuất Excel.
    """

    def __init__(self, csv_path: str = "logs/scada_incidents.csv"):
        self.csv_path = csv_path
        self._lock    = threading.Lock()
        self._write_count = 0
        self._ensure_file()
        self.rotate_logs(days=60) # Tự động dọn dẹp log quá cũ (60 ngày)
        self.trim_to_limit()      # Cắt bớt nếu file đã vượt giới hạn dòng

    # ─── Public API ──────────────────────────────────────────────────────────

    def log_incident(self, event: dict) -> bool:
        """
        Ghi một sự cố mới vào CSV.
        Chỉ ghi: {timestamp, node, event_type, acknowledged}.
        KHÔNG ghi IP, port, message theo tiêu chuẩn ATTT.
        """
        try:
            event_type = event.get("event_type", "")
            is_recovery = event_type == "NODE_UP"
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
            # Cắt bớt định kỳ (ngoài lock vì trim_to_limit tự khóa lại).
            if need_trim:
                self._write_count = 0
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
            rows = self._read_all()
            target_node = self._sanitize_node(node)
            updated = False
            for row in rows:
                if row["timestamp"] == timestamp and row["node"] == target_node and row["acknowledged"] == "No":
                    row["acknowledged"] = "Yes"
                    row["ack_time"]     = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                    row["ack_by"]       = ack_by
                    updated = True
                    break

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
            rows = self._read_all()
            ack_time = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            updated = 0
            for row in rows:
                if row.get("acknowledged") == "No" and row.get("event_type") != "NODE_UP":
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
            rows = self._read_all()
            target_node = self._sanitize_node(node)
            remaining = []
            deleted = False

            for row in rows:
                matches = (
                    row.get("timestamp") == timestamp
                    and row.get("node") == target_node
                    and (not event_type or row.get("event_type") == event_type)
                )
                if matches and not deleted:
                    deleted = True
                    continue
                remaining.append(row)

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
        now = datetime.now()
        # Tạo danh sách các tiền tố ngày có thể có: "14/04/2026" hoặc "4/14/2026"
        prefixes = [
            now.strftime("%d/%m/%Y"), # 14/04/2026
            now.strftime("%m/%d/%Y"), # 04/14/2026
            f"{now.month}/{now.day}/{now.year}", # 4/14/2026 (kiểu rút gọn)
            f"{now.day}/{now.month}/{now.year}", # 14/4/2026
        ]
        
        rows  = self._read_all()
        today_rows = []
        for r in rows:
            ts = r.get("timestamp", "")
            if any(ts.startswith(p) for p in prefixes):
                today_rows.append(r)

        node_events      = [r for r in today_rows if r.get("event_type") == "NODE_DOWN"]
        interface_events = [r for r in today_rows if r.get("event_type") == "INTERFACE_DOWN"]
        unacked          = [
            r for r in today_rows
            if r.get("acknowledged") == "No" and r.get("event_type") != "NODE_UP"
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
            now = datetime.now()
            prefixes = [
                now.strftime("%d/%m/%Y"),
                now.strftime("%m/%d/%Y"),
                f"{now.month}/{now.day}/{now.year}",
                f"{now.day}/{now.month}/{now.year}",
            ]
            rows = self._read_all()
            filtered = [r for r in rows
                        if not any(r.get("timestamp", "").startswith(p) for p in prefixes)]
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
            rows = self._read_all()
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
            rows = self._read_all()
            if not rows: return
            
            cutoff = _time.time() - (days * 86400)
            new_rows = []
            removed_count = 0
            
            for row in rows:
                ts_str = row.get("timestamp", "")
                try:
                    # Thử parse các định dạng ngày phổ biến (VN, US, ISO)
                    dt = None
                    fmts = [
                        "%d/%m/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S", 
                        "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S",
                        "%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d"
                    ]
                    for fmt in fmts:
                        try:
                            dt = datetime.strptime(ts_str.split('.')[0], fmt) # Bỏ qua microseconds nếu có
                            break
                        except: continue
                    
                    if dt and dt.timestamp() > cutoff:
                        new_rows.append(row)
                    else:
                        removed_count += 1
                except:
                    new_rows.append(row) # Nếu không parse được thì giữ lại cho an toàn
            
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

    def _ensure_file(self):
        """Tạo thư mục và file CSV nếu chưa có."""
        os.makedirs(os.path.dirname(self.csv_path), exist_ok=True)
        if not os.path.isfile(self.csv_path):
            with open(self.csv_path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=_CSV_HEADERS)
                writer.writeheader()

    def _read_all(self) -> list[dict]:
        with self._lock:
            try:
                with open(self.csv_path, "r", encoding="utf-8-sig") as f:
                    return list(csv.DictReader(f))
            except Exception:
                return []

    def _write_all(self, rows: list[dict]):
        with self._lock:
            with open(self.csv_path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=_CSV_HEADERS)
                writer.writeheader()
                writer.writerows(rows)
