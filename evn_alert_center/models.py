"""Unified event models for the EVN OT Alert Center."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4


class EventSource(str, Enum):
    SOLARWINDS = "SolarWinds"
    VISION = "Vision SDH"
    SYSTEM = "System"
    TEST = "Test"
    MANUAL = "Manual"


class Severity(str, Enum):
    CRITICAL = "Critical"
    MAJOR = "Major"
    MINOR = "Minor"
    WARNING = "Warning"
    INFO = "Info"
    RESTORED = "Restored"
    UNKNOWN = "Unknown"


class AckStatus(str, Enum):
    UNACKED = "Unacknowledged"
    ACKED = "Acknowledged"


@dataclass
class UnifiedEvent:
    id: str = field(default_factory=lambda: uuid4().hex[:12])
    timestamp: datetime = field(default_factory=datetime.now)
    source: EventSource = EventSource.SYSTEM
    severity: Severity = Severity.INFO
    region: str = "EVN OT"
    site: str = ""
    node: str = ""
    roi: str = ""
    event_type: str = "SYSTEM"
    message: str = ""
    ack_status: AckStatus = AckStatus.UNACKED
    acknowledged_by: str = ""
    acknowledged_at: datetime | None = None
    raw_payload: dict[str, Any] = field(default_factory=dict)
    snapshot_path: str = ""
    status: str = "active"
    detail_url: str = ""
    note: str = ""
    is_new: bool = True

    @property
    def target(self) -> str:
        return self.site or self.node or self.roi or "-"

    def ack(self, by: str = "Operator") -> None:
        self.ack_status = AckStatus.ACKED
        self.acknowledged_by = by
        self.acknowledged_at = datetime.now()

    def to_row(self) -> dict[str, str]:
        return {
            "id": self.id,
            "time": self.timestamp.strftime("%H:%M:%S"),
            "source": self.source.value,
            "severity": self.severity.value,
            "region": self.region,
            "target": self.target,
            "event_type": self.event_type,
            "message": self.message,
            "ack_status": self.ack_status.value,
            "action": "ACK" if self.ack_status == AckStatus.UNACKED else "Done",
        }

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["timestamp"] = self.timestamp.isoformat()
        data["source"] = self.source.value
        data["severity"] = self.severity.value
        data["ack_status"] = self.ack_status.value
        data["acknowledged_at"] = self.acknowledged_at.isoformat() if self.acknowledged_at else ""
        return data
