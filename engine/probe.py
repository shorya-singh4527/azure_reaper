"""Diagnostic probe: shows exactly what Azure returns for ONE namespace and how Reaper would classify it.

Read-only. Use it first, to validate metric names/dimensions, idle-namespace behaviour, cost rows and
dependency checks against your real subscription before trusting a scan.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from collectors.arm_client import ARM, ArmClient
from collectors.eventhub_cost import EventHubCostCollector
from collectors.eventhub_inventory import EventHubInventoryCollector
from collectors.eventhub_metrics import (API, ENTITY_METRICS, METRIC_AGGREGATION, EventHubMetricsCollector,
                                         _query_url)
from collectors.eventhub_signals import EventHubSignalsCollector
from config.loader import Settings
from models.metrics import MetricStatus
from storage.file_store import FileStore
from utils.serialization import to_jsonable
from utils.time_utils import observation_window, utcnow


def _try(fn):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - probe reports failures instead of hiding them
        return {"_error": f"{type(exc).__name__}: {exc}"}


def run_probe(client: ArmClient, settings: Settings, target: str, store: FileStore,
              now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    inv = EventHubInventoryCollector(client, settings.subscription_id)
    rows = inv.discover_rows()
    row = next((r for r in rows if target.lower() in (r["name"].lower(), r["id"].lower())), None)
    if row is None:
        raise LookupError(f"namespace '{target}' not found. Found: {', '.join(sorted(r['name'] for r in rows)) or 'none'}")
    ns = inv.build_namespace(row)
    start, end = observation_window(settings.lookback_days, now)
    rid = ns.resource_id

    raw: dict[str, Any] = {
        "metric_definitions": _try(lambda: client.get_json(
            f"{ARM}{rid}/providers/microsoft.insights/metricDefinitions?api-version={API}")),
        "metric_queries": {},
    }
    for agg in ("Total", "Maximum"):
        names = [n for n, a in METRIC_AGGREGATION.items() if a == agg]
        raw["metric_queries"][f"{agg}_namespace"] = _try(
            lambda names=names, agg=agg: client.get_json(_query_url(rid, names, agg, start, end, False)))
    ent = [n for n in ENTITY_METRICS if METRIC_AGGREGATION[n] == "Total"]
    raw["metric_queries"]["Total_by_EntityName"] = _try(
        lambda: client.get_json(_query_url(rid, ent, "Total", start, end, True)))

    nm = EventHubMetricsCollector(client, settings.lookback_days).collect_namespace(ns, now)
    sig = EventHubSignalsCollector(client, settings.subscription_id, settings.lookback_days).collect(ns, now)
    cost_all = _try(lambda: EventHubCostCollector(client, settings.subscription_id, settings.cost_type,
                                                  settings.cost_history_days).collect(now))
    cost = cost_all.get(ns.key) if isinstance(cost_all, dict) and "_error" not in cost_all else None

    hints: list[str] = []
    statuses = {n: m.status for n, m in nm.metrics.items()}
    if any(s is MetricStatus.NO_DATA for s in statuses.values()):
        hints.append("Some metrics returned NO DATA (query succeeded, no values). Reaper reports UNKNOWN for these. If this "
                     "namespace is truly idle and Azure returns empty series for idle namespaces, set "
                     "idle.no_data_counts_as_zero: true in policies.yaml (confidence is reduced).")
    if any(s is MetricStatus.UNSUPPORTED for s in statuses.values()):
        hints.append("Unsupported metrics (not in metricDefinitions): " + ", ".join(
            n for n, s in statuses.items() if s is MetricStatus.UNSUPPORTED))
    if any(s is MetricStatus.ERROR for s in statuses.values()):
        hints.append("Metric query errors: " + "; ".join(nm.errors))
    if ns.created_at is None:
        hints.append("createdAt missing from the namespace: age cannot be assessed.")
    if cost is None:
        hints.append("No cost row for this namespace" + (f" (cost query error: {cost_all['_error']})"
                     if isinstance(cost_all, dict) and "_error" in cost_all else
                     " (check Cost Management Reader role, cost data lag, and that spend exists)."))
    if sig.errors:
        hints.append("Dependency check problems: " + "; ".join(sig.errors))
    if not hints:
        hints.append("Everything resolved cleanly.")

    out = {"namespace": to_jsonable(ns), "window": {"start": start, "end": end, "days": settings.lookback_days},
           "raw": raw, "classified_metrics": to_jsonable(nm.metrics), "entity_metrics": to_jsonable(nm.entity_metrics),
           "signals": to_jsonable(sig), "cost": to_jsonable(cost) if cost else None, "hints": hints}
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", ns.name)
    out["saved_to"] = str(store.write_json(f"probe/{safe}-{now:%Y%m%dT%H%M%S}.json", out))
    return out


def format_probe(out: dict[str, Any]) -> str:
    ns = out["namespace"]
    lines = [f"Namespace {ns['name']} ({ns['sku_name']}, created {ns['created_at']}), "
             f"{len(ns['event_hubs'])} Event Hub(s)",
             f"Window: {out['window']['days']} days", "", f"{'metric':<20}{'status':<13}{'value':>14}  points"]
    for n, m in out["classified_metrics"].items():
        val = "-" if m["value"] is None else f"{m['value']:,.0f}"
        lines.append(f"{n:<20}{m['status']:<13}{val:>14}  {m['points_with_data']}/{m['points_expected']}")
    sg = out["signals"]
    lines += ["", f"Geo-DR: {sg['geo_dr_partners']}  Capture: {sg['capture_hubs']}  "
              f"PrivateEndpoints: {sg['private_endpoint_count']}  Locks: {sg['locks']}  "
              f"ControlPlaneWrites: {sg['control_plane_writes']}"]
    c = out["cost"]
    lines.append("Cost: " + (f"{c['currency']} {c['monthly_cost']} (30d), {c['historical_cost']} ({c['historical_days']}d)"
                             if c else "no row"))
    lines += ["", "Hints:"] + [f"  - {h}" for h in out["hints"]] + ["", f"Raw responses saved to {out['saved_to']}"]
    return "\n".join(lines)
