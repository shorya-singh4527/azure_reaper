"""Cost Management Query API, grouped by ResourceId at subscription scope (one call per window).

Namespace is the financial unit. Standard-tier throughput units are billed per namespace, so
nothing here is (or may be) divided across child Event Hubs. If no row exists for a namespace,
the cost is reported as NO_DATA, never zero.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from collectors.arm_client import ARM, ArmClient
from collectors.base_collector import BaseCollector
from models.cost import CostStatus, NamespaceCost
from utils.time_utils import observation_window

log = logging.getLogger("reaper.cost")
API = "2023-11-01"
CURRENT_DAYS = 30


class EventHubCostCollector(BaseCollector):
    name = "eventhub_cost"

    def __init__(self, client: ArmClient, subscription_id: str, cost_type: str,
                 history_days: int) -> None:
        self._client = client
        self._sub = subscription_id
        self._type = "AmortizedCost" if cost_type == "amortized" else "ActualCost"
        self._cost_type = cost_type
        self._history_days = history_days

    def _body(self, start: datetime, end: datetime) -> dict[str, Any]:
        return {
            "type": self._type, "timeframe": "Custom",
            "timePeriod": {"from": start.isoformat(), "to": end.isoformat()},
            "dataset": {
                "granularity": "None",
                "aggregation": {"totalCost": {"name": "Cost", "function": "Sum"}},
                "grouping": [{"type": "Dimension", "name": "ResourceId"}],
                "filter": {"Dimensions": {"name": "ResourceType", "operator": "In",
                                          "values": ["microsoft.eventhub/namespaces"]}},
            },
        }

    def _query(self, start: datetime, end: datetime) -> dict[str, tuple[float, str | None]]:
        url = (f"{ARM}/subscriptions/{self._sub}/providers/Microsoft.CostManagement/query"
               f"?api-version={API}")
        out: dict[str, tuple[float, str | None]] = {}
        body = self._body(start, end)
        while url:
            page = self._client.post_json(url, body)
            props = page.get("properties", {})
            cols = [c.get("name", "").lower() for c in props.get("columns", [])]
            cost_i = next((i for i, c in enumerate(cols) if c in ("cost", "pretaxcost")), None)
            rid_i = cols.index("resourceid") if "resourceid" in cols else None
            cur_i = cols.index("currency") if "currency" in cols else None
            if cost_i is None or rid_i is None:
                raise ValueError(f"unexpected Cost Management columns: {cols}")
            for row in props.get("rows", []):
                key = str(row[rid_i]).lower()
                prev, _ = out.get(key, (0.0, None))
                out[key] = (prev + float(row[cost_i]), row[cur_i] if cur_i is not None else None)
            url = props.get("nextLink") or ""
        return out

    def collect(self, now: datetime | None = None) -> dict[str, NamespaceCost]:
        """Returns {lowercase resource id: NamespaceCost}. Raises if the primary query fails."""
        c_start, c_end = observation_window(CURRENT_DAYS, now)
        h_start = c_end - timedelta(days=self._history_days)
        current = self._query(c_start, c_end)            # failure here propagates
        historical: dict[str, tuple[float, str | None]] = {}
        hist_error: str | None = None
        try:
            historical = self._query(h_start, c_end)
        except Exception as exc:  # noqa: BLE001
            hist_error = f"historical cost query failed: {exc}"
        out: dict[str, NamespaceCost] = {}
        for rid in set(current) | set(historical):
            cur = current.get(rid)
            his = historical.get(rid)
            out[rid] = NamespaceCost(
                resource_id=rid, status=CostStatus.OK, cost_type=self._cost_type,
                currency=(cur or his or (0, None))[1],
                monthly_cost=round(cur[0], 2) if cur else None,
                historical_cost=round(his[0], 2) if his else None,
                historical_days=self._history_days if his else None,
                period_start=c_start, period_end=c_end, error=hist_error)
        log.info("cost collected", extra={"event": "cost_collected", "resources": len(out)})
        return out
