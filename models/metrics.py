"""Metric models. Zero, missing, unsupported and failed are distinct states."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class MetricStatus(str, Enum):
    OK = "ok"                   # >= 1 data point returned; value may legitimately be 0
    NO_DATA = "no_data"         # query succeeded but returned no values
    UNSUPPORTED = "unsupported"  # metric not advertised by metric definitions for this resource
    ERROR = "error"             # query failed


@dataclass(frozen=True)
class MetricResult:
    name: str
    status: MetricStatus
    aggregation: str
    unit: str | None = None
    value: float | None = None      # window total for 'Total'; window peak for 'Maximum'
    points_with_data: int = 0
    points_expected: int = 0
    error: str | None = None


@dataclass(frozen=True)
class NamespaceMetrics:
    resource_id: str
    window_start: datetime
    window_end: datetime
    window_days: int
    metrics: dict[str, MetricResult] = field(default_factory=dict)
    entity_metrics: dict[str, dict[str, MetricResult]] = field(default_factory=dict)
    errors: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return bool(self.metrics) and all(m.status is MetricStatus.OK for m in self.metrics.values())
