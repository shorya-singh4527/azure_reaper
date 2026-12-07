"""Flat CSV, one row per namespace-level finding. UTF-8 with BOM so Excel opens it cleanly."""
from __future__ import annotations

import csv
import io
from typing import Any

COLUMNS = [
    "finding_id", "status", "finding_type", "namespace", "resource_group", "subscription_id",
    "location", "sku", "created_at", "event_hub_count", "observation_window_days",
    "incoming_messages", "outgoing_messages", "incoming_bytes", "outgoing_bytes",
    "connections_opened", "active_connections_peak", "retained_size_bytes",
    "current_monthly_cost_trailing_30d", "historical_cost", "currency", "cost_type", "cost_status",
    "confidence", "reasons", "recommendations", "owner", "first_detected", "last_detected", "note",
]


def _metric(activity: dict[str, Any], name: str) -> Any:
    m = activity.get(name)
    if not m:
        return "unavailable"
    return m["value"] if m.get("status") == "ok" else m.get("status", "unavailable")


def _csv_safe(value: Any) -> Any:
    """Neutralise spreadsheet formula injection from resource-controlled strings."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def render_csv(data: dict[str, Any]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    for f in data["findings"]:
        a = f.get("activity", {})
        row = {
            "finding_id": f["finding_id"], "status": f["status"], "finding_type": f["finding_type"],
            "namespace": f["resource_name"], "resource_group": f["resource_group"],
            "subscription_id": f["subscription_id"], "location": f["location"], "sku": f["sku"],
            "created_at": f["created_at"], "event_hub_count": f["event_hub_count"],
            "observation_window_days": f["observation_window_days"],
            "incoming_messages": _metric(a, "IncomingMessages"),
            "outgoing_messages": _metric(a, "OutgoingMessages"),
            "incoming_bytes": _metric(a, "IncomingBytes"), "outgoing_bytes": _metric(a, "OutgoingBytes"),
            "connections_opened": _metric(a, "ConnectionsOpened"),
            "active_connections_peak": _metric(a, "ActiveConnections"),
            "retained_size_bytes": _metric(a, "Size"),
            "current_monthly_cost_trailing_30d": "" if f["monthly_cost"] is None else f["monthly_cost"],
            "historical_cost": "" if f["historical_cost"] is None else f["historical_cost"],
            "currency": f["currency"] or "", "cost_type": f["cost_type"] or "",
            "cost_status": f["cost_status"], "confidence": f["confidence"],
            "reasons": " | ".join(f["reasons"]),
            "recommendations": " | ".join(r["action"] for r in f["recommendations"]),
            "owner": f["owner"] or "", "first_detected": f["first_detected"],
            "last_detected": f["last_detected"], "note": f.get("note") or "",
        }
        w.writerow({k: _csv_safe(v) for k, v in row.items()})
    return ("\ufeff" + buf.getvalue()).encode("utf-8")
