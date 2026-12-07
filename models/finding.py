"""Assessment and finding models."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ActivityState(str, Enum):
    ACTIVE = "active"
    POTENTIALLY_IDLE = "potentially_idle"
    UNKNOWN = "unknown"


class Confidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ActivityAssessment:
    state: ActivityState
    reasons: tuple[str, ...]
    retained_data: bool | None = None            # None => could not be determined
    assumed_zero_metrics: tuple[str, ...] = ()   # NO_DATA treated as zero by policy
    unknown_metrics: tuple[str, ...] = ()
    metric_summary: dict[str, dict[str, Any]] = field(default_factory=dict)
    entity_states: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AgeAssessment:
    age_days: int | None
    is_old: bool
    reason: str


@dataclass(frozen=True)
class ConfidenceResult:
    level: Confidence
    factors: tuple[str, ...]


@dataclass(frozen=True)
class Recommendation:
    code: str
    priority: int          # 1 = first thing to do
    action: str
    rationale: str


@dataclass
class Finding:
    finding_id: str
    finding_type: str
    resource_id: str
    resource_name: str
    resource_group: str
    subscription_id: str
    location: str
    sku: str | None
    created_at: str | None
    event_hub_count: int
    observation_window_days: int
    window_start: str | None
    window_end: str | None
    first_detected: str
    last_detected: str
    confidence: str
    confidence_explanation: list[str]
    reasons: list[str]
    monthly_cost: float | None
    historical_cost: float | None
    currency: str | None
    cost_type: str | None
    cost_status: str
    owner: str | None
    activity: dict[str, Any]
    entity_states: dict[str, str]
    recommendations: list[dict[str, Any]]
    status: str = "pending_review"       # pending_review | suppressed | resolved
    scan_id: str = ""
    note: str | None = None
    resolved_at: str | None = None
    signals: dict[str, Any] = field(default_factory=dict)

    @property
    def is_carried(self) -> bool:
        return (self.note or "").startswith("carried forward")

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Finding":
        names = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})


IDLE_TYPE = "potentially_idle_eventhub"
UNKNOWN_TYPE = "activity_unknown_eventhub"
