"""Explainable confidence in the *inactivity* finding (not in the safety of deleting anything)."""
from __future__ import annotations

from dataclasses import dataclass

from models.context import NamespaceContext
from models.cost import CostStatus
from models.finding import ActivityAssessment, ActivityState, AgeAssessment, Confidence, ConfidenceResult


@dataclass(frozen=True)
class ConfidenceConfig:
    min_window_days: int = 30


def evaluate_confidence(ctx: NamespaceContext, activity: ActivityAssessment, age: AgeAssessment,
                        owner: str | None, cfg: ConfidenceConfig) -> ConfidenceResult:
    if activity.state is ActivityState.UNKNOWN:
        return ConfidenceResult(Confidence.UNKNOWN,
                                ("Metrics unavailable or collection incomplete: " + "; ".join(activity.reasons),))
    if activity.state is ActivityState.ACTIVE:
        return ConfidenceResult(Confidence.UNKNOWN, ("Namespace shows activity; no inactivity finding",))

    penalties: list[str] = []
    positives: list[str] = ["Complete metrics for all required signals"]
    window = ctx.metrics.window_days if ctx.metrics else 0
    short_window = window < cfg.min_window_days
    if short_window:
        penalties.append(f"Observation window ({window}d) is shorter than {cfg.min_window_days}d")
    else:
        positives.append(f"{window}-day observation window")
    positives.append("No incoming/outgoing messages or bytes and no connection activity")
    if activity.assumed_zero_metrics:
        penalties.append("Zero derived from 'no data' on: " + ", ".join(activity.assumed_zero_metrics))
        positives[0] = "Metrics queries succeeded"
    if activity.retained_data is None:
        penalties.append("Retained data (Size) could not be determined")
    elif activity.retained_data:
        penalties.append("Namespace still holds retained data (Size > 0)")
    else:
        positives.append("No retained data")
    if age.age_days is None:
        penalties.append("Namespace age unknown")
    elif not age.is_old:
        penalties.append(age.reason)
    else:
        positives.append(age.reason)
    sku = (ctx.namespace.sku_name or "").lower()
    if sku != "standard":
        penalties.append(f"SKU '{ctx.namespace.sku_name}' not validated against Standard-tier semantics")

    sig = ctx.signals
    deps: list[str] = []
    if sig is None:
        deps.append("dependency checks were not run")
    else:
        deps += sig.present
        if sig.incomplete:
            deps.append("could not check: " + ", ".join(sig.incomplete))
    if deps:  # one combined penalty, so several signals never stack
        penalties.append("Possible dependencies or protection: " + "; ".join(deps))
    else:
        positives.append("No Geo-DR pairing, Capture, private endpoints or locks found")
    if window >= 90:
        positives.append("Window covers a full quarter (catches quarterly workloads)")

    notes = [f"Cost data: {ctx.cost.status.value}" + ("" if ctx.cost.status is CostStatus.OK else " (does not change confidence)"),
             f"Ownership tag: {owner}" if owner else "No ownership tag found (does not change confidence)"]
    if sig is not None and sig.control_plane_writes:
        notes.append(f"{sig.control_plane_writes} control-plane write(s) in the last {sig.window_days} days "
                     "(informational; IaC pipelines also write)")
    if short_window or len(penalties) >= 2:
        level = Confidence.LOW
    elif len(penalties) == 1:
        level = Confidence.MEDIUM
    else:
        level = Confidence.HIGH
    factors = tuple([f"+ {p}" for p in positives] + [f"- {p}" for p in penalties] + notes)
    return ConfidenceResult(level, factors)
