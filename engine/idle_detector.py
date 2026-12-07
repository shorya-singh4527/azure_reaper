"""Idle Activity Detector: ACTIVE / POTENTIALLY_IDLE / UNKNOWN with explainable reasons."""
from __future__ import annotations

from dataclasses import dataclass

from models.context import NamespaceContext
from models.finding import ActivityAssessment, ActivityState
from models.metrics import MetricResult, MetricStatus

CONNECTION_METRICS = ("ActiveConnections", "ConnectionsOpened")
TRAFFIC_METRICS = ("IncomingMessages", "OutgoingMessages", "IncomingBytes", "OutgoingBytes",
                   "ConnectionsOpened", "ActiveConnections")
ENTITY_TRAFFIC = ("IncomingMessages", "OutgoingMessages", "IncomingBytes", "OutgoingBytes")


@dataclass(frozen=True)
class IdleDetectorConfig:
    required_metrics: tuple[str, ...]
    no_data_counts_as_zero: bool = False
    connection_activity_threshold: float = 0.0


def _summary(r: MetricResult) -> dict:
    return {"status": r.status.value, "value": r.value, "unit": r.unit,
            "aggregation": r.aggregation, "points": r.points_with_data}


def entity_states(ctx: NamespaceContext) -> dict[str, str]:
    """Per-Event Hub activity: active | idle | unknown (never assumes missing == idle)."""
    out: dict[str, str] = {}
    em = ctx.metrics.entity_metrics if ctx.metrics else {}
    for hub in ctx.namespace.event_hubs:
        series = em.get(hub.name.lower())
        if not series:
            out[hub.name] = "unknown"
            continue
        results = [series.get(m) for m in ENTITY_TRAFFIC]
        if any(r and r.status is MetricStatus.OK and (r.value or 0) > 0 for r in results):
            out[hub.name] = "active"
        elif all(r and r.status is MetricStatus.OK for r in results):
            out[hub.name] = "idle"
        else:
            out[hub.name] = "unknown"
    return out


def detect_idle(ctx: NamespaceContext, cfg: IdleDetectorConfig) -> ActivityAssessment:
    m = ctx.metrics
    if m is None:
        return ActivityAssessment(
            ActivityState.UNKNOWN,
            (f"Metric collection failed: {ctx.metrics_error or 'no metrics returned'}",))
    days = m.window_days
    active: list[str] = []
    zero: list[str] = []
    unknown: list[str] = []
    assumed: list[str] = []

    for name in TRAFFIC_METRICS:  # any positive reading proves activity, even if others are missing
        r = m.metrics.get(name)
        if r and r.status is MetricStatus.OK:
            threshold = cfg.connection_activity_threshold if name in CONNECTION_METRICS else 0
            if (r.value or 0) > threshold:
                active.append(f"{name} = {r.value:g} in the last {days} days")

    for name in cfg.required_metrics:
        r = m.metrics.get(name)
        if r is None or r.status in (MetricStatus.ERROR, MetricStatus.UNSUPPORTED):
            unknown.append(name)
        elif r.status is MetricStatus.NO_DATA:
            if cfg.no_data_counts_as_zero:
                assumed.append(name)
                zero.append(f"No {name} data returned in the last {days} days (treated as zero by policy)")
            else:
                unknown.append(name)
        elif not any(a.startswith(name + " ") for a in active):
            zero.append(f"{name} was zero in the last {days} days")

    size = m.metrics.get("Size")
    retained: bool | None = None
    if size and size.status is MetricStatus.OK:
        retained = (size.value or 0) > 0

    summary = {n: _summary(r) for n, r in m.metrics.items()}
    ent = entity_states(ctx)
    if active:
        state, reasons = ActivityState.ACTIVE, active
    elif unknown:
        state = ActivityState.UNKNOWN
        reasons = [f"Required metrics unavailable or incomplete: {', '.join(unknown)}"]
    else:
        state, reasons = ActivityState.POTENTIALLY_IDLE, zero
    return ActivityAssessment(state, tuple(reasons), retained, tuple(assumed), tuple(unknown),
                              summary, ent)
