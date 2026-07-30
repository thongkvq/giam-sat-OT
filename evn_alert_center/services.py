"""Backend adapter layer for the event-log-first dashboard."""
from __future__ import annotations

import csv
import os
import random
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

from alerts.audio_alert import AudioAlert, TYPE_INTERFACE, TYPE_NODE, TYPE_SDH_DOWN, TYPE_SDH_STUCK, TYPE_UP
from filters.event_filter import EventFilter
from scraper.solarwinds_scraper import SolarWindsScraper
from scraper.vision_monitor import VisionMonitor
from storage.incident_logger import IncidentLogger

from .models import AckStatus, EventSource, Severity, UnifiedEvent


EVENT_TYPE_LABELS = {
    TYPE_NODE: "Node Down",
    TYPE_INTERFACE: "Interface Down",
    TYPE_UP: "Restored",
    TYPE_SDH_DOWN: "SDH Line Alarm",
    TYPE_SDH_STUCK: "ROI Frozen",
    "MANUAL_EMERGENCY": "Manual Emergency",
    "SYSTEM_STATUS": "System Status",
}


class EventService:
    """Owns monitoring backends and exposes one normalized event stream to the UI."""

    def __init__(self, base_dir: str | Path | None = None, use_mock: bool = True):
        self.base_dir = Path(base_dir or Path.cwd())
        self.use_mock = use_mock
        self.events: list[UnifiedEvent] = []
        self.system_logs: list[dict[str, str]] = []
        self.selected_event_id = ""
        self.monitoring = False
        self.live_paused = False
        self.last_update = datetime.now()
        self.status_text = "Offline"
        self._lock = threading.RLock()
        self._logger = IncidentLogger(str(self.base_dir / "logs" / "scada_incidents.csv"))
        sounds_dir = self.base_dir / "assets" / "sounds"
        self._audio = AudioAlert(sounds_dir=str(sounds_dir))
        self._scraper = SolarWindsScraper(config=self._solarwinds_config(), on_events=self.add_raw_events, on_status_change=self._status_changed)
        self._vision = VisionMonitor(on_sdh_event=self.add_raw_events, detection_mode="opencv", poll_interval=5)
        if use_mock:
            self.seed_demo_events()

    def _solarwinds_config(self) -> dict[str, object]:
        return {
            "url": os.environ.get("SOLARWINDS_URL", "https://172.31.1.14"),
            "user": os.environ.get("SOLARWINDS_USER", ""),
            "password": os.environ.get("SOLARWINDS_PASS", ""),
            "poll_interval": int(os.environ.get("POLL_INTERVAL_SECONDS", "30")),
            "login_mode": os.environ.get("LOGIN_MODE", "manual"),
        }

    def start(self) -> None:
        self.monitoring = True
        self.status_text = "Online"
        self._log("Info", "Monitoring started")
        if not self.use_mock:
            self._scraper.start()
            if self._vision.monitor_region:
                self._vision.start()

    def stop(self) -> None:
        self.monitoring = False
        self.status_text = "Offline"
        self._scraper.stop()
        self._vision.stop()
        self._audio.kill_switch()
        self._log("Warning", "Monitoring stopped")

    def _status_changed(self, status: str) -> None:
        self.status_text = status
        self.add_event(UnifiedEvent(source=EventSource.SOLARWINDS, severity=Severity.INFO, event_type="CONNECTION", message=status, status="closed"))

    def add_raw_events(self, raw_events: list[dict] | dict) -> None:
        raw_list = raw_events if isinstance(raw_events, list) else [raw_events]
        filtered = EventFilter.filter_events(raw_list)
        for raw in filtered or raw_list:
            event = self.normalize_event(raw)
            self.add_event(event)

    def add_event(self, event: UnifiedEvent) -> None:
        with self._lock:
            self.events.insert(0, event)
            self.events = self.events[:1000]
            self.last_update = datetime.now()
            self._logger.log_incident({"time": event.timestamp.strftime("%d/%m/%Y %H:%M:%S"), "node": event.target, "event_type": event.event_type})
        if event.severity in {Severity.CRITICAL, Severity.MAJOR, Severity.RESTORED}:
            self._audio.trigger(event.event_type, event.target)

    def normalize_event(self, raw: dict) -> UnifiedEvent:
        event_type = raw.get("event_type") or "SYSTEM_STATUS"
        source = EventSource.VISION if str(event_type).startswith("SDH") else EventSource.SOLARWINDS
        if raw.get("source"):
            source = self._parse_source(str(raw.get("source")))
        severity = self._severity_for(event_type, raw.get("severity"))
        timestamp = self._parse_time(raw.get("time") or raw.get("timestamp"))
        node = raw.get("node") or raw.get("site") or ""
        roi = raw.get("roi") or ("SDH ROI" if source == EventSource.VISION else "")
        return UnifiedEvent(
            timestamp=timestamp,
            source=source,
            severity=severity,
            region=raw.get("region") or "EVN OT",
            site=raw.get("site") or node,
            node=node,
            roi=roi,
            event_type=event_type,
            message=raw.get("message") or raw.get("details") or EVENT_TYPE_LABELS.get(event_type, event_type),
            raw_payload=dict(raw),
            snapshot_path=raw.get("snapshot_path", ""),
            status="restored" if severity == Severity.RESTORED else raw.get("status", "active"),
            detail_url=raw.get("url") or raw.get("detail_url") or "",
        )

    def _parse_source(self, value: str) -> EventSource:
        lower = value.lower()
        if "vision" in lower or "sdh" in lower:
            return EventSource.VISION
        if "test" in lower:
            return EventSource.TEST
        if "manual" in lower:
            return EventSource.MANUAL
        if "solar" in lower:
            return EventSource.SOLARWINDS
        return EventSource.SYSTEM

    def _severity_for(self, event_type: str, raw_severity: object = None) -> Severity:
        text = f"{event_type} {raw_severity or ''}".lower()
        if "up" in text or "restore" in text or "phuc" in text:
            return Severity.RESTORED
        if "node" in text or "sdh_down" in text or "emergency" in text:
            return Severity.CRITICAL
        if "interface" in text or "stuck" in text or "major" in text:
            return Severity.MAJOR
        if "warning" in text or "minor" in text:
            return Severity.WARNING
        if "info" in text or "connection" in text:
            return Severity.INFO
        return Severity.UNKNOWN

    def _parse_time(self, value: object) -> datetime:
        if isinstance(value, datetime):
            return value
        text = str(value or "").strip()
        for fmt in ("%d/%m/%Y %H:%M:%S", "%m/%d/%Y %I:%M:%S %p", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                pass
        return datetime.now()

    def get_filtered(self, filters: dict[str, object]) -> list[UnifiedEvent]:
        with self._lock:
            items = list(self.events)
        query = str(filters.get("query") or "").lower()
        source = str(filters.get("source") or "All")
        severity = str(filters.get("severity") or "All")
        ack = str(filters.get("ack") or "All")
        event_type = str(filters.get("event_type") or "All")
        active_only = bool(filters.get("active_only", False))
        tab = str(filters.get("tab") or "All")
        if query:
            items = [e for e in items if query in " ".join([e.site, e.node, e.roi, e.message, e.region]).lower()]
        if source != "All":
            items = [e for e in items if e.source.value == source]
        if severity != "All":
            items = [e for e in items if e.severity.value == severity]
        if ack == "Unacknowledged":
            items = [e for e in items if e.ack_status == AckStatus.UNACKED]
        elif ack == "Acknowledged":
            items = [e for e in items if e.ack_status == AckStatus.ACKED]
        if event_type != "All":
            items = [e for e in items if e.event_type == event_type]
        if active_only:
            items = [e for e in items if e.status == "active"]
        if tab == "Unacknowledged":
            items = [e for e in items if e.ack_status == AckStatus.UNACKED]
        elif tab in {"SolarWinds", "Vision SDH"}:
            items = [e for e in items if e.source.value == tab]
        elif tab == "Node Down":
            items = [e for e in items if e.event_type == TYPE_NODE]
        elif tab == "Interface Down":
            items = [e for e in items if e.event_type == TYPE_INTERFACE]
        elif tab == "Restored":
            items = [e for e in items if e.severity == Severity.RESTORED]
        return items

    def kpis(self) -> dict[str, int]:
        with self._lock:
            items = list(self.events)
        return {
            "active": sum(e.status == "active" for e in items),
            "unacked": sum(e.ack_status == AckStatus.UNACKED for e in items),
            "solarwinds": sum(e.source == EventSource.SOLARWINDS for e in items),
            "vision": sum(e.source == EventSource.VISION for e in items),
            "node_down": sum(e.event_type == TYPE_NODE for e in items),
            "interface_down": sum(e.event_type == TYPE_INTERFACE for e in items),
            "restored": sum(e.severity == Severity.RESTORED for e in items),
            "critical_major": sum(e.severity in {Severity.CRITICAL, Severity.MAJOR} for e in items),
        }

    def ack_event(self, event_id: str, by: str = "Operator") -> None:
        with self._lock:
            for event in self.events:
                if event.id == event_id:
                    event.ack(by)
                    self._logger.acknowledge_incident(event.timestamp.strftime("%d/%m/%Y %H:%M:%S"), event.target, by)
                    break
        self._audio.kill_switch()

    def ack_all(self, event_ids: Iterable[str] | None = None) -> None:
        target_ids = set(event_ids or [])
        with self._lock:
            for event in self.events:
                if not target_ids or event.id in target_ids:
                    event.ack()
        self._audio.kill_switch()

    def clear_displayed(self, event_ids: Iterable[str]) -> None:
        ids = set(event_ids)
        with self._lock:
            self.events = [e for e in self.events if e.id not in ids]

    def export_csv(self, events: Iterable[UnifiedEvent]) -> str:
        path = self.base_dir / "logs" / f"event_export_{datetime.now():%Y%m%d_%H%M%S}.csv"
        path.parent.mkdir(exist_ok=True)
        rows = [e.to_dict() for e in events]
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["id"])
            writer.writeheader()
            writer.writerows(rows)
        return str(path)

    def generate_mock_event(self, source: EventSource | None = None, scenario: str | None = None) -> UnifiedEvent:
        if scenario:
            raw = EventFilter.build_test_event(scenario)
            event_type = raw["event_type"]
            source = source or EventSource.SOLARWINDS
            if scenario.startswith("sdh"):
                source = EventSource.VISION
            node = raw.get("node", "")
            message = raw.get("message", EVENT_TYPE_LABELS.get(event_type, event_type))
            return UnifiedEvent(
                source=source,
                severity=self._severity_for(event_type),
                site=node,
                node=node,
                roi=raw.get("roi", "ROI-03" if source == EventSource.VISION else ""),
                event_type=event_type,
                message=message,
            )

        source = source or random.choice([EventSource.SOLARWINDS, EventSource.VISION, EventSource.TEST, EventSource.MANUAL])
        if source == EventSource.SOLARWINDS:
            event_type = random.choice([TYPE_NODE, TYPE_INTERFACE, TYPE_UP])
            node = random.choice(["EVN-HCM-CORE-01", "Da Nang OT SW-12", "Hue-RTU-Aggregation", "QuangNinh-FW-02"])
            message = f"{EVENT_TYPE_LABELS[event_type]} detected on {node}"
        elif source == EventSource.VISION:
            event_type = random.choice([TYPE_SDH_DOWN, TYPE_SDH_STUCK])
            node = "Vision SDH Console"
            message = random.choice(["Dangling/falling SDH line detected in ROI", "ROI image unchanged, possible SDH screen freeze"])
        elif source == EventSource.MANUAL:
            event_type = "MANUAL_EMERGENCY"
            node = "NOC Console"
            message = "Manual emergency alarm generated by operator"
        else:
            event_type = "SYSTEM_STATUS"
            node = "Local Runtime"
            message = "System test event generated"
        return UnifiedEvent(source=source, severity=self._severity_for(event_type), site=node, node=node, roi="ROI-03" if source == EventSource.VISION else "", event_type=event_type, message=message)

    def seed_demo_events(self) -> None:
        base = datetime.now()
        for idx in range(18):
            event = self.generate_mock_event()
            event.timestamp = base - timedelta(minutes=idx * 3)
            event.is_new = idx < 3
            if idx % 5 == 0:
                event.ack()
            self.events.append(event)
        self.last_update = datetime.now()

    def _log(self, level: str, message: str) -> None:
        self.system_logs.insert(0, {"time": datetime.now().strftime("%H:%M:%S"), "level": level, "message": message})
        self.system_logs = self.system_logs[:500]
