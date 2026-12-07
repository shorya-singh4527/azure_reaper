"""Builds the report view-model and writes HTML/CSV into the dated report archive."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from models.finding import IDLE_TYPE, Finding
from models.scan import ScanRecord
from reporting.csv_report import render_csv
from reporting.html_report import render_html
from storage.file_store import FileStore
from storage.history import Comparison
from utils.serialization import to_jsonable


def _sum_by_currency(findings: list[Finding], attr: str) -> dict[str, float]:
    totals: dict[str, float] = defaultdict(float)
    for f in findings:
        value = getattr(f, attr)
        if value is not None and f.currency:
            totals[f.currency] += value
    return {k: round(v, 2) for k, v in totals.items()}


def build_report_data(scan: ScanRecord, rows: list[dict[str, Any]], findings: list[Finding],
                      comparison: Comparison, namespace_details: dict[str, dict[str, Any]],
                      lookback_days: int) -> dict[str, Any]:
    open_idle = [f for f in findings if f.finding_type == IDLE_TYPE and f.status == "pending_review"
                 and not f.is_carried]
    unknown_rows = [r for r in rows if r["state"] == "unknown"]
    no_cost = [f for f in open_idle if f.monthly_cost is None]
    summary = {
        "namespaces_total": len(rows),
        "event_hubs_total": sum(r["event_hubs"] for r in rows),
        "active": sum(1 for r in rows if r["state"] == "active"),
        "potentially_idle": sum(1 for r in rows if r["state"] == "potentially_idle"),
        "unknown": len(unknown_rows),
        "excluded": sum(1 for r in rows if r["state"] == "excluded"),
        "suppressed": sum(1 for f in findings if f.status == "suppressed"),
        # Four cost concepts, deliberately kept apart:
        "current_monthly_idle": _sum_by_currency(open_idle, "monthly_cost"),
        "historical_idle": _sum_by_currency(open_idle, "historical_cost"),
        "potential_future_savings_monthly": _sum_by_currency(open_idle, "monthly_cost"),
        "verified_realized_savings": None,   # not measurable in v0.1
        "idle_without_cost": len(no_cost),
    }
    return {"scan": to_jsonable(scan), "summary": summary, "lookback_days": lookback_days,
            "rows": rows, "findings": [f.to_dict() for f in findings],
            "comparison": to_jsonable(comparison), "details": namespace_details}


def render_summary(data: dict[str, Any]) -> str:
    """Plain-text digest suitable for pasting into email or Teams."""
    s, scan, cmp = data["summary"], data["scan"], data["comparison"]
    idle = [f for f in data["findings"] if f["finding_type"] == IDLE_TYPE and f["status"] == "pending_review"]
    lines = [f"Azure Reaper weekly summary ({scan['scan_id']}, status: {scan['status']})",
             f"Namespaces: {s['namespaces_total']} | Event Hubs: {s['event_hubs_total']} | active: {s['active']} | "
             f"potentially idle: {s['potentially_idle']} | unknown: {s['unknown']} | suppressed findings: {s['suppressed']}",
             "Current monthly spend of idle namespaces (trailing 30d): "
             + ("; ".join(f"{c} {v:,.2f}" for c, v in s["current_monthly_idle"].items()) or "n/a"),
             f"New: {len(cmp['new'])} | persistent: {len(cmp['persistent'])} | resolved: {len(cmp['resolved'])}",
             "Findings are review prompts, not deletion approvals."]
    for f in idle:
        cost = "n/a" if f["monthly_cost"] is None else f"{f['currency']} {f['monthly_cost']:,.2f}/mo"
        lines.append(f"- {f['resource_name']} ({f['resource_group']}, {f['sku']}): {f['confidence']} confidence, {cost}")
    return "\n".join(lines) + "\n"


def write_reports(store: FileStore, date: str, data: dict[str, Any], formats: tuple[str, ...]) -> list[str]:
    paths: list[str] = []
    if "html" in formats:
        paths.append(str(store.write_text(f"reports/{date}/report.html", render_html(data))))
    if "csv" in formats:
        paths.append(str(store.write_bytes(f"reports/{date}/findings.csv", render_csv(data))))
    paths.append(str(store.write_text(f"reports/{date}/summary.txt", render_summary(data))))
    return paths
