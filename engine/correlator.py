"""Joins inventory, metrics and cost by ARM resource ID. Never substitutes missing data with zero."""
from __future__ import annotations

from models.context import NamespaceContext
from models.cost import CostStatus, NamespaceCost
from models.metrics import NamespaceMetrics
from models.namespace import Namespace


def correlate(
    namespaces: list[Namespace],
    metrics: dict[str, NamespaceMetrics],
    metrics_errors: dict[str, str],
    costs: dict[str, NamespaceCost] | None,
    cost_error: str | None,
    cost_type: str = "actual",
    signals: dict | None = None,
) -> list[NamespaceContext]:
    contexts = []
    for ns in namespaces:
        key = ns.key
        if costs is None:
            cost = NamespaceCost(ns.resource_id, CostStatus.UNAVAILABLE, cost_type,
                                 error=cost_error or "cost collection disabled or failed")
        else:
            cost = costs.get(key) or NamespaceCost(
                ns.resource_id, CostStatus.NO_DATA, cost_type,
                error="no cost rows returned for this resource")
        contexts.append(NamespaceContext(ns, metrics.get(key), metrics_errors.get(key), cost,
                                        (signals or {}).get(key)))
    return contexts
