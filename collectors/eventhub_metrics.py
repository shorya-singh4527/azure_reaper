"""Azure Monitor metrics for Event Hubs namespaces (REST, api-version 2018-01-01).

Metric availability is discovered at runtime from the metric definitions endpoint; nothing is
assumed available. Zero (status OK, value 0) is distinct from NO_DATA / UNSUPPORTED / ERROR.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from collectors.arm_client import ARM, ArmClient
from collectors.base_collector import BaseCollector
from models.metrics import MetricResult, MetricStatus, NamespaceMetrics
from models.namespace import Namespace
from utils.time_utils import observation_window, to_iso

log = logging.getLogger("reaper.metrics")
API = "2018-01-01"
# metric -> aggregation. Counters use Total (summed over daily buckets); gauges use Maximum (peak).
METRIC_AGGREGATION = {
    "IncomingMessages": "Total", "OutgoingMessages": "Total",
    "IncomingBytes": "Total", "OutgoingBytes": "Total",
    "ConnectionsOpened": "Total",
    "ActiveConnections": "Maximum", "Size": "Maximum",
}
ENTITY_METRICS = ("IncomingMessages", "OutgoingMessages", "IncomingBytes", "OutgoingBytes", "Size")


def _query_url(resource_id: str, names: list[str], agg: str, start: datetime, end: datetime,
               entity_split: bool) -> str:
    params = {"api-version": API, "metricnames": ",".join(names), "aggregation": agg,
              "timespan": f"{to_iso(start)}/{to_iso(end)}", "interval": "P1D"}
    if entity_split:
        params["$filter"] = "EntityName eq '*'"
        params["top"] = "1000"  # default is 10 time series when splitting by dimension
    return (f"{ARM}{resource_id}/providers/microsoft.insights/metrics?"
            + urlencode(params, quote_via=quote, safe=",/:"))


def _summarize(name: str, agg: str, unit: str | None, series: list[dict[str, Any]],
               expected: int) -> MetricResult:
    key = agg.lower()
    values = [dp[key] for ts in series for dp in ts.get("data", []) if dp.get(key) is not None]
    if not values:
        return MetricResult(name, MetricStatus.NO_DATA, agg, unit, None, 0, expected)
    value = float(sum(values)) if agg == "Total" else float(max(values))
    return MetricResult(name, MetricStatus.OK, agg, unit, value, len(values), expected)


class EventHubMetricsCollector(BaseCollector):
    name = "eventhub_metrics"

    def __init__(self, client: ArmClient, lookback_days: int) -> None:
        self._client = client
        self._days = lookback_days

    def _definitions(self, resource_id: str) -> dict[str, set[str]]:
        url = f"{ARM}{resource_id}/providers/microsoft.insights/metricDefinitions?api-version={API}"
        defs: dict[str, set[str]] = {}
        for item in self._client.paged_get(url):
            name = (item.get("name") or {}).get("value")
            if name:
                defs[name] = {(d.get("value") or "").lower() for d in item.get("dimensions", [])}
        return defs

    def collect_namespace(self, ns: Namespace, now: datetime | None = None) -> NamespaceMetrics:
        start, end = observation_window(self._days, now)
        errors: list[str] = []
        results: dict[str, MetricResult] = {}
        entity_results: dict[str, dict[str, MetricResult]] = {}

        def fail_all(msg: str, status: MetricStatus = MetricStatus.ERROR) -> NamespaceMetrics:
            for n, a in METRIC_AGGREGATION.items():
                results[n] = MetricResult(n, status, a, error=msg, points_expected=self._days)
            return NamespaceMetrics(ns.resource_id, start, end, self._days, results, {}, (msg,))

        try:
            defs = self._definitions(ns.resource_id)
        except Exception as exc:  # noqa: BLE001
            return fail_all(f"metric definitions failed: {exc}")

        by_agg: dict[str, list[str]] = {}
        for name, agg in METRIC_AGGREGATION.items():
            if name not in defs:
                results[name] = MetricResult(name, MetricStatus.UNSUPPORTED, agg,
                                             error="not listed in metric definitions",
                                             points_expected=self._days)
            else:
                by_agg.setdefault(agg, []).append(name)

        for agg, names in by_agg.items():
            try:
                payload = self._client.get_json(
                    _query_url(ns.resource_id, names, agg, start, end, entity_split=False))
                returned = {(m.get("name") or {}).get("value"): m for m in payload.get("value", [])}
                for name in names:
                    m = returned.get(name)
                    if m is None:
                        results[name] = MetricResult(name, MetricStatus.NO_DATA, agg,
                                                     points_expected=self._days)
                    else:
                        results[name] = _summarize(name, agg, m.get("unit"),
                                                   m.get("timeseries", []), self._days)
            except Exception as exc:  # noqa: BLE001
                msg = f"metrics query ({agg}) failed: {exc}"
                errors.append(msg)
                for name in names:
                    results[name] = MetricResult(name, MetricStatus.ERROR, agg, error=msg,
                                                 points_expected=self._days)

        # Entity-level pass: failures here are recorded but never downgrade namespace-level results.
        for agg in ("Total", "Maximum"):
            names = [n for n in ENTITY_METRICS if METRIC_AGGREGATION[n] == agg
                     and n in defs and "entityname" in defs[n]]
            if not names:
                continue
            try:
                payload = self._client.get_json(
                    _query_url(ns.resource_id, names, agg, start, end, entity_split=True))
                for m in payload.get("value", []):
                    metric_name = (m.get("name") or {}).get("value")
                    grouped: dict[str, list[dict[str, Any]]] = {}
                    for ts in m.get("timeseries", []):
                        ent = next((md.get("value") for md in ts.get("metadatavalues", [])
                                    if (md.get("name") or {}).get("value", "").lower() == "entityname"), None)
                        if ent:
                            grouped.setdefault(ent.lower(), []).append(ts)
                    for ent, series in grouped.items():
                        entity_results.setdefault(ent, {})[metric_name] = _summarize(
                            metric_name, agg, m.get("unit"), series, self._days)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"entity-level metrics query ({agg}) failed: {exc}")

        log.info("metrics collected", extra={"event": "metrics_collected", "namespace": ns.name,
                 "statuses": {k: v.status.value for k, v in results.items()}})
        return NamespaceMetrics(ns.resource_id, start, end, self._days, results, entity_results,
                                tuple(errors))
