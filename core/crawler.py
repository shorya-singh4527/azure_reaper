"""Crawler plugin contract. Event Hubs is the first implementation; others register in the orchestrator."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from collectors.arm_client import ArmClient
from config.loader import Policies, Settings
from models.context import NamespaceContext
from models.finding import Finding
from models.scan import CollectorStatus


@dataclass(frozen=True)
class CrawlContext:
    client: ArmClient
    settings: Settings
    policies: Policies
    scan_id: str
    now: datetime


@dataclass
class CrawlResult:
    crawler: str
    inventory_ok: bool = False
    collectors: list[CollectorStatus] = field(default_factory=list)
    contexts: list[NamespaceContext] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)        # one row per namespace, all states
    findings: list[Finding] = field(default_factory=list)
    states: dict[str, str] = field(default_factory=dict)            # lowercase resource id -> state
    errors: list[str] = field(default_factory=list)

    @property
    def partial(self) -> bool:
        return (not self.inventory_ok or any(c.status in ("failed", "partial") for c in self.collectors)
                or any(r["state"] == "unknown" for r in self.rows))


class Crawler(Protocol):
    name: str

    def run(self, ctx: CrawlContext) -> CrawlResult: ...
