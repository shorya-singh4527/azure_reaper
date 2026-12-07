"""Builders for the representative namespace scenarios (active, idle, missing metrics, ...)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from config.loader import Policies
from models.context import NamespaceContext
from models.cost import CostStatus, NamespaceCost
from models.metrics import MetricResult, MetricStatus, NamespaceMetrics
from models.namespace import EventHub, Namespace
from models.signals import NamespaceSignals

NOW = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)
SUB = "11111111-2222-3333-4444-555555555555"
ALL = ("IncomingMessages", "OutgoingMessages", "IncomingBytes", "OutgoingBytes",
       "ConnectionsOpened", "ActiveConnections", "Size")
AGG = {"ActiveConnections": "Maximum", "Size": "Maximum"}


def ns(name="dev-eh-01", created_days_ago=1800, sku="Standard", hubs=("hub-a",), tags=None,
       capacity=1) -> Namespace:
    rid = f"/subscriptions/{SUB}/resourceGroups/rg-dev/providers/Microsoft.EventHub/namespaces/{name}"
    return Namespace(
        name=name, resource_id=rid, subscription_id=SUB, resource_group="rg-dev", location="eastus",
        sku_name=sku, sku_tier=sku, capacity=capacity, auto_inflate=False, max_throughput_units=0,
        provisioning_state="Succeeded",
        created_at=(NOW - timedelta(days=created_days_ago)) if created_days_ago is not None else None,
        tags=tags or {}, event_hubs=tuple(
            EventHub(h, f"{rid}/eventhubs/{h}", rid, 4, "Delete, 168h", 168, "Active") for h in hubs))


def metric(name, value=0.0, status=MetricStatus.OK) -> MetricResult:
    ok = status is MetricStatus.OK
    return MetricResult(name, status, AGG.get(name, "Total"), "Count", value if ok else None,
                        30 if ok else 0, 30)


def metrics_for(namespace: Namespace, overrides=None, days=30, statuses=None) -> NamespaceMetrics:
    overrides, statuses = overrides or {}, statuses or {}
    results = {n: metric(n, overrides.get(n, 0.0), statuses.get(n, MetricStatus.OK)) for n in ALL}
    return NamespaceMetrics(namespace.resource_id, NOW - timedelta(days=days), NOW, days, results)


def cost_for(namespace: Namespace, monthly=35.0, hist=700.0, status=CostStatus.OK) -> NamespaceCost:
    if status is not CostStatus.OK:
        return NamespaceCost(namespace.resource_id, status, error="n/a")
    return NamespaceCost(namespace.resource_id, CostStatus.OK, "actual", "USD", monthly, hist, 360)


def signals_for(namespace: Namespace, geo_dr=(), capture=(), pe=0, locks=(), writes=0) -> NamespaceSignals:
    return NamespaceSignals(namespace.resource_id, tuple(geo_dr), tuple(capture), pe, tuple(locks), writes,
                            None, 90)


_DEFAULT = object()


def ctx(namespace=None, overrides=None, statuses=None, days=30, cost=None, metrics_none=False,
        signals=_DEFAULT):
    namespace = namespace or ns()
    sg = signals_for(namespace) if signals is _DEFAULT else signals
    m = None if metrics_none else metrics_for(namespace, overrides, days, statuses)
    return NamespaceContext(namespace, m, "boom" if metrics_none else None,
                            cost or cost_for(namespace), sg)


POLICIES = Policies()
