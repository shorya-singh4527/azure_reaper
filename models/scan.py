"""Scan execution tracking."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class CollectorStatus:
    name: str
    status: str                    # success | partial | failed | skipped
    duration_s: float = 0.0
    items: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class ScanRecord:
    scan_id: str
    started_at: datetime
    subscription_id: str
    mode: str
    tool_version: str
    status: str = "running"        # running | completed | partial | failed
    finished_at: datetime | None = None
    duration_s: float | None = None
    lookback_days: int = 0
    collectors: list[CollectorStatus] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    subscription_name: str | None = None
    reports: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
