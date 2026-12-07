"""Cost models. Cost is only ever attributed at namespace level."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class CostStatus(str, Enum):
    OK = "ok"
    NO_DATA = "no_data"          # query succeeded, no row for this resource
    UNAVAILABLE = "unavailable"  # cost disabled or the Cost Management call failed


@dataclass(frozen=True)
class NamespaceCost:
    resource_id: str
    status: CostStatus
    cost_type: str = "actual"
    currency: str | None = None
    monthly_cost: float | None = None      # trailing 30 days (current run-rate)
    historical_cost: float | None = None   # over historical_days (NOT a savings figure)
    historical_days: int | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None
    error: str | None = None
