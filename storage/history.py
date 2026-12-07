"""Historical comparison. A failed/incomplete scan can never resolve a previous finding."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from models.finding import IDLE_TYPE, Finding
from utils.time_utils import to_iso

_COST_EPS = 0.005


@dataclass
class Comparison:
    baseline_available: bool = False
    baseline_date: str | None = None
    note: str | None = None
    new: list[str] = field(default_factory=list)
    persistent: list[str] = field(default_factory=list)
    resolved: list[dict[str, Any]] = field(default_factory=list)
    carried_forward: list[dict[str, Any]] = field(default_factory=list)
    cost_changes: list[dict[str, Any]] = field(default_factory=list)
    activity_changes: list[dict[str, Any]] = field(default_factory=list)
    review_required: list[str] = field(default_factory=list)


def _activity_signature(activity: dict[str, Any]) -> dict[str, Any]:
    return {k: v.get("value") for k, v in (activity or {}).items() if isinstance(v, dict)}


def reconcile(
    current: list[Finding],
    previous: list[dict[str, Any]] | None,
    *,
    inventory_ok: bool,
    inventory_keys: set[str],
    states: dict[str, str],
    now: datetime,
    baseline_date: str | None = None,
    note: str | None = None,
) -> tuple[list[Finding], Comparison]:
    """Merge the current scan with the previous baseline.

    states: lowercase resource id -> activity state value for namespaces evaluated this scan.
    A previous finding is resolved only if the inventory was complete AND the resource is gone
    or positively observed ACTIVE (or now excluded). Otherwise it is carried forward.
    """
    cmp = Comparison(baseline_available=previous is not None, baseline_date=baseline_date, note=note)
    result = list(current)
    prev_open = {f["finding_id"]: f for f in (previous or []) if f.get("status") != "resolved"}
    stamp = to_iso(now)

    for f in current:
        prev = prev_open.get(f.finding_id)
        if prev is None:
            cmp.new.append(f.finding_id)
            continue
        f.first_detected = prev.get("first_detected", f.first_detected)
        cmp.persistent.append(f.finding_id)
        old_cost, new_cost = prev.get("monthly_cost"), f.monthly_cost
        if old_cost is not None and new_cost is not None and abs(old_cost - new_cost) > _COST_EPS:
            cmp.cost_changes.append({"finding_id": f.finding_id, "resource_name": f.resource_name,
                                     "previous": old_cost, "current": new_cost, "currency": f.currency})
        before, after = _activity_signature(prev.get("activity", {})), _activity_signature(f.activity)
        diff = {k: (before.get(k), after.get(k)) for k in after if before.get(k) != after.get(k)}
        if diff:
            cmp.activity_changes.append({"finding_id": f.finding_id, "resource_name": f.resource_name,
                                         "changes": {k: {"previous": a, "current": b} for k, (a, b) in diff.items()}})

    current_ids = {f.finding_id for f in current}
    for fid, prev in prev_open.items():
        if fid in current_ids:
            continue
        old = Finding.from_dict(prev)
        rid = old.resource_id.lower()
        reason = None
        if inventory_ok:
            if rid not in inventory_keys:
                reason = "namespace no longer present in inventory"
            elif states.get(rid) == "active":
                reason = "activity observed in the latest scan"
            elif states.get(rid) == "excluded":
                reason = "namespace is now excluded by policy"
        if reason:
            old.status, old.resolved_at, old.note = "resolved", stamp, reason
            cmp.resolved.append({"finding_id": fid, "resource_name": old.resource_name, "reason": reason,
                                 "monthly_cost": old.monthly_cost, "currency": old.currency})
        else:
            old.note = ("carried forward: scan incomplete" if not inventory_ok
                        else "carried forward: current scan could not confirm resolution")
            cmp.carried_forward.append({"finding_id": fid, "resource_name": old.resource_name,
                                        "reason": old.note})
        result.append(old)

    cmp.review_required = [f.finding_id for f in result
                           if f.status == "pending_review" and f.finding_type == IDLE_TYPE]
    return result, cmp
