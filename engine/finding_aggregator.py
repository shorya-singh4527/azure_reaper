"""Builds one finding per namespace; stable IDs prevent duplicates across scans."""
from __future__ import annotations

import hashlib
from datetime import datetime

from models.context import NamespaceContext
from models.cost import CostStatus
from models.finding import (IDLE_TYPE, UNKNOWN_TYPE, ActivityAssessment, ActivityState,
                            AgeAssessment, ConfidenceResult, Finding, Recommendation)
from utils.serialization import to_jsonable
from utils.time_utils import to_iso


def finding_id(resource_id: str, finding_type: str) -> str:
    return hashlib.sha256(f"{resource_id.lower()}|{finding_type}".encode()).hexdigest()[:16]


def build_finding(ctx: NamespaceContext, activity: ActivityAssessment, age: AgeAssessment,
                  confidence: ConfidenceResult, recs: list[Recommendation], owner: str | None,
                  scan_id: str, now: datetime) -> Finding | None:
    """Returns None for ACTIVE namespaces (no finding)."""
    if activity.state is ActivityState.ACTIVE:
        return None
    ns, m, cost = ctx.namespace, ctx.metrics, ctx.cost
    ftype = IDLE_TYPE if activity.state is ActivityState.POTENTIALLY_IDLE else UNKNOWN_TYPE
    reasons = list(activity.reasons)
    if activity.state is ActivityState.POTENTIALLY_IDLE and age.is_old:
        reasons.append(age.reason)
    cost_ok = cost.status is CostStatus.OK
    stamp = to_iso(now)
    return Finding(
        finding_id=finding_id(ns.resource_id, ftype), finding_type=ftype,
        resource_id=ns.resource_id, resource_name=ns.name, resource_group=ns.resource_group,
        subscription_id=ns.subscription_id, location=ns.location, sku=ns.sku_name,
        created_at=to_iso(ns.created_at) if ns.created_at else None,
        event_hub_count=len(ns.event_hubs),
        observation_window_days=m.window_days if m else 0,
        window_start=to_iso(m.window_start) if m else None,
        window_end=to_iso(m.window_end) if m else None,
        first_detected=stamp, last_detected=stamp,
        confidence=confidence.level.value, confidence_explanation=list(confidence.factors),
        reasons=reasons,
        monthly_cost=cost.monthly_cost if cost_ok else None,
        historical_cost=cost.historical_cost if cost_ok else None,
        currency=cost.currency if cost_ok else None,
        cost_type=cost.cost_type, cost_status=cost.status.value, owner=owner,
        activity=activity.metric_summary, entity_states=activity.entity_states,
        recommendations=[{"code": r.code, "priority": r.priority, "action": r.action,
                          "rationale": r.rationale} for r in sorted(recs, key=lambda r: r.priority)],
        scan_id=scan_id, signals=to_jsonable(ctx.signals) if ctx.signals else {})


def dedupe(findings: list[Finding]) -> list[Finding]:
    seen: dict[str, Finding] = {}
    for f in findings:
        seen[f.finding_id] = f
    return list(seen.values())
