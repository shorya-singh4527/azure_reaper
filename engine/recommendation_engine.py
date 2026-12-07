"""Structured recommendations. Nothing here deletes or modifies anything."""
from __future__ import annotations

from models.context import NamespaceContext
from models.cost import CostStatus
from models.finding import (ActivityAssessment, ActivityState, AgeAssessment, Confidence,
                            ConfidenceResult, Recommendation)


def recommend(ctx: NamespaceContext, activity: ActivityAssessment, age: AgeAssessment,
              confidence: ConfidenceResult, owner: str | None) -> list[Recommendation]:
    recs: list[Recommendation] = []
    if activity.state is ActivityState.UNKNOWN:
        return [Recommendation(
            "INVESTIGATE_METRICS_GAP", 1,
            "Investigate why activity metrics are incomplete and re-run the scan",
            "Activity could not be established; the namespace must not be treated as idle.")]
    if activity.state is not ActivityState.POTENTIALLY_IDLE:
        return recs
    ns = ctx.namespace
    recs.append(Recommendation(
        "VALIDATE_OWNER", 1,
        f"Contact {owner} to validate ownership" if owner else
        "Identify the owning team (no ownership tag) and validate ownership",
        "Inactivity over the window is a signal, not proof of abandonment."))
    recs.append(Recommendation(
        "CHECK_INTERMITTENT_WORKLOADS", 2,
        "Check for scheduled, disaster-recovery or infrequent integrations using this namespace",
        "Such workloads can be idle for longer than the observation window."))
    if activity.retained_data is not False:
        recs.append(Recommendation(
            "REVIEW_RETAINED_DATA", 3,
            "Review retained messages and consumer dependencies before any change",
            "Retained data (Size) is present or could not be determined."))
    sig = ctx.signals
    if sig is not None:
        if sig.geo_dr_partners:
            recs.append(Recommendation(
                "REVIEW_DR_PAIRING", 2, "Verify Geo-DR role with the owner before touching either namespace",
                "Disaster-recovery namespaces are expected to be idle; partner: " + ", ".join(sig.geo_dr_partners)))
        if sig.capture_hubs:
            recs.append(Recommendation(
                "REVIEW_CAPTURE", 3, "Review Capture destinations and downstream consumers",
                "Capture is enabled on: " + ", ".join(sig.capture_hubs)))
        if sig.private_endpoint_count:
            recs.append(Recommendation(
                "REVIEW_PRIVATE_ENDPOINTS", 3, "Identify the services connected through private endpoints",
                f"{sig.private_endpoint_count} private endpoint connection(s) imply a network dependency."))
        if sig.locks:
            recs.append(Recommendation(
                "REVIEW_LOCK", 3, "Find out who placed the resource lock and why",
                "Lock level(s): " + ", ".join(sig.locks) + ". A lock signals deliberate protection."))
    if (ns.capacity or 0) > 1 or ns.auto_inflate:
        recs.append(Recommendation(
            "REVIEW_THROUGHPUT_UNITS", 4,
            "Review namespace-level throughput unit allocation and auto-inflate settings",
            "Throughput units are billed per namespace, not per Event Hub."))
    if ctx.cost.status is CostStatus.OK:
        recs.append(Recommendation(
            "VALIDATE_COST", 5, "Validate actual monthly cost in Cost Management",
            "Resource-level attribution can lag 24-48h; shown figures are projections of past spend."))
    else:
        recs.append(Recommendation(
            "VALIDATE_COST", 5, "Cost is unavailable: look up namespace cost manually",
            f"Cost status: {ctx.cost.status.value}."))
    clean = sig is not None and not sig.present and not sig.incomplete
    if confidence.level is Confidence.HIGH and age.is_old and clean:
        recs.append(Recommendation(
            "CONSIDER_DECOMMISSION", 6,
            "Consider decommissioning after explicit owner approval",
            "High-confidence inactivity on an old namespace; deletion is never automated."))
    return recs
