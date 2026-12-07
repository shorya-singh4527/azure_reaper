"""Self-contained HTML report (inline CSS, no external assets). All values are HTML-escaped."""
from __future__ import annotations

from html import escape
from typing import Any

from models.finding import IDLE_TYPE

CSS = """
body{font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;margin:24px;color:#1b1f23;max-width:1200px}
h1{margin-bottom:0}h2{border-bottom:1px solid #d0d7de;padding-bottom:4px;margin-top:32px}
.meta{color:#57606a}.cards{display:flex;flex-wrap:wrap;gap:12px}
.card{border:1px solid #d0d7de;border-radius:6px;padding:10px 14px;min-width:150px}
.card b{display:block;font-size:22px}
table{border-collapse:collapse;width:100%;margin:8px 0}th,td{border:1px solid #d0d7de;padding:5px 8px;text-align:left;vertical-align:top}
th{background:#f6f8fa}.warn{background:#fff8c5;border:1px solid #d4a72c;padding:8px 12px;border-radius:6px}
.high{color:#1a7f37}.medium{color:#9a6700}.low,.unknown{color:#cf222e}
.finding{border:1px solid #d0d7de;border-radius:6px;padding:10px 16px;margin:14px 0}
"""


def _money(by_currency: dict[str, float] | None) -> str:
    if not by_currency:
        return "n/a"
    return "; ".join(f"{c} {v:,.2f}" for c, v in by_currency.items())


def _fmt(v: Any) -> str:
    if v is None:
        return "n/a"
    return f"{v:,.0f}" if isinstance(v, (int, float)) and float(v).is_integer() else escape(str(v))


def _metric_cell(activity: dict[str, Any], name: str) -> str:
    m = activity.get(name)
    if not m:
        return "unavailable"
    return _fmt(m["value"]) if m["status"] == "ok" else escape(m["status"])


def _li(items: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{escape(i)}</li>" for i in items) + "</ul>"


def _finding(f: dict[str, Any], currency_note: bool = True) -> str:
    a = f["activity"]
    cost = ("n/a (cost " + escape(f["cost_status"]) + ")" if f["monthly_cost"] is None
            else f"{escape(f['currency'] or '')} {f['monthly_cost']:,.2f}")
    hist = "n/a" if f["historical_cost"] is None else f"{escape(f['currency'] or '')} {f['historical_cost']:,.2f}"
    recs = _li([f"{r['action']} \u2014 {r['rationale']}" for r in f["recommendations"]])
    hubs = ""
    if f["entity_states"]:
        hubs = ("<p><b>Event Hubs:</b> " + ", ".join(
            f"{escape(n)} ({escape(s)})" for n, s in f["entity_states"].items()) + "</p>")
    sg = f.get("signals") or {}
    dep = ""
    if sg:
        parts = []
        if sg.get("geo_dr_partners"):
            parts.append("Geo-DR: " + ", ".join(sg["geo_dr_partners"]))
        if sg.get("capture_hubs"):
            parts.append("Capture: " + ", ".join(sg["capture_hubs"]))
        if sg.get("private_endpoint_count"):
            parts.append(f"Private endpoints: {sg['private_endpoint_count']}")
        if sg.get("locks"):
            parts.append("Locks: " + ", ".join(sg["locks"]))
        if sg.get("control_plane_writes") is not None:
            parts.append(f"Control-plane writes ({sg.get('window_days')}d): {sg['control_plane_writes']}")
        unchecked = [k for k in ("geo_dr_partners", "capture_hubs", "private_endpoint_count", "locks") if sg.get(k) is None]
        if unchecked:
            parts.append("Not checked: " + ", ".join(unchecked))
        dep = "<p><b>Dependency signals:</b> " + (escape("; ".join(parts)) or "none found") + "</p>"
    note = f"<p class='warn'>{escape(f['note'])}</p>" if f.get("note") else ""
    return f"""<div class="finding"><h3>{escape(f['resource_name'])}
<span class="{escape(f['confidence'])}">[{escape(f['confidence'].upper())} confidence]</span></h3>{note}
<table><tr><th>Resource group</th><td>{escape(f['resource_group'])}</td><th>SKU</th><td>{escape(f['sku'] or 'n/a')}</td>
<th>Created</th><td>{escape(f['created_at'] or 'n/a')}</td><th>Event Hubs</th><td>{f['event_hub_count']}</td></tr>
<tr><th>Incoming msgs</th><td>{_metric_cell(a,'IncomingMessages')}</td><th>Outgoing msgs</th><td>{_metric_cell(a,'OutgoingMessages')}</td>
<th>Incoming bytes</th><td>{_metric_cell(a,'IncomingBytes')}</td><th>Outgoing bytes</th><td>{_metric_cell(a,'OutgoingBytes')}</td></tr>
<tr><th>Connections opened</th><td>{_metric_cell(a,'ConnectionsOpened')}</td><th>Peak active conn.</th><td>{_metric_cell(a,'ActiveConnections')}</td>
<th>Current monthly (trailing 30d)</th><td>{cost}</td><th>Historical ({escape(str(f['cost_type']))})</th><td>{hist}</td></tr></table>
{hubs}{dep}<p><b>Why flagged</b></p>{_li(f['reasons'])}
<p><b>Confidence factors</b> (confidence in the inactivity finding, not that deletion is safe)</p>{_li(f['confidence_explanation'])}
<p><b>Recommended actions</b></p>{recs}</div>"""


def render_html(data: dict[str, Any]) -> str:
    s, scan, cmp = data["summary"], data["scan"], data["comparison"]
    findings = data["findings"]
    idle = [f for f in findings if f["finding_type"] == IDLE_TYPE and f["status"] == "pending_review"]
    unknown = [f for f in findings if f["finding_type"] != IDLE_TYPE and f["status"] == "pending_review"]
    suppressed = [f for f in findings if f["status"] == "suppressed"]
    partial = scan["status"] != "completed"
    banner = ""
    if partial:
        banner = ("<p class='warn'><b>This scan was " + escape(scan["status"]) + ".</b> Results may be "
                  "incomplete; previous findings were NOT resolved on the basis of missing data.</p>"
                  + _li(scan.get("errors", [])[:20]))
    names = {f["finding_id"]: f["resource_name"] for f in findings}
    cards = [("Namespaces", s["namespaces_total"]), ("Event Hubs", s["event_hubs_total"]),
             ("Active", s["active"]), ("Potentially idle", s["potentially_idle"]),
             ("Unknown activity", s["unknown"]), ("Excluded by policy", s["excluded"]), ("Suppressed findings", s["suppressed"])]
    card_html = "".join(f"<div class='card'>{escape(k)}<b>{v}</b></div>" for k, v in cards)
    cost_rows = [
        ("Historical expenditure of idle namespaces (past spend, already incurred)", _money(s["historical_idle"])),
        ("Current monthly expenditure of idle namespaces (trailing 30 days)", _money(s["current_monthly_idle"])),
        ("Potential future savings per month (projection; only if owners confirm and decommission)",
         _money(s["potential_future_savings_monthly"])),
        ("Verified realized savings", "Not measured in v0.1"),
    ]
    cost_html = "".join(f"<tr><td>{escape(a)}</td><td>{escape(b)}</td></tr>" for a, b in cost_rows)
    if s["idle_without_cost"]:
        cost_html += f"<tr><td colspan=2>{s['idle_without_cost']} idle namespace(s) have no cost data and are excluded from totals.</td></tr>"

    def idlist(ids: list[str]) -> str:
        return _li([names.get(i, i) for i in ids]) if ids else "<p>None</p>"

    resolved = (_li([f"{r['resource_name']}: {r['reason']}" for r in cmp["resolved"]])
                if cmp["resolved"] else "<p>None</p>")
    carried = (_li([f"{r['resource_name']}: {r['reason']}" for r in cmp["carried_forward"]])
               if cmp["carried_forward"] else "<p>None</p>")
    costchg = (_li([f"{c['resource_name']}: {c['previous']:,.2f} \u2192 {c['current']:,.2f} {c['currency'] or ''}"
                    for c in cmp["cost_changes"]]) if cmp["cost_changes"] else "<p>None</p>")
    baseline = (f"Compared with scan of {escape(cmp['baseline_date'])}." if cmp["baseline_available"]
                else "No previous baseline: all findings are shown as new. " + escape(cmp.get("note") or ""))
    rows = "".join(
        f"<tr><td>{escape(r['name'])}</td><td>{escape(r['resource_group'])}</td><td>{escape(r['sku'] or '')}</td>"
        f"<td>{escape(r['created_at'] or 'n/a')}</td><td>{r['event_hubs']}</td>"
        f"<td>{escape(r['state'])}{(' (' + escape(r['exclusion_reason']) + ')') if r.get('exclusion_reason') else ''}</td></tr>"
        for r in data["rows"])
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Azure Reaper report {escape(scan['scan_id'])}</title>
<style>{CSS}</style></head><body>
<h1>Azure Reaper &mdash; Event Hubs idle resource report</h1>
<p class="meta">Scan {escape(scan['scan_id'])} &middot; subscription {escape(scan['subscription_id'])} &middot;
started {escape(str(scan['started_at']))} &middot; observation window {data['lookback_days']} days &middot;
mode: {escape(scan['mode'])} (read-only) &middot; status: {escape(scan['status'])}</p>{banner}
<h2>Executive summary</h2><div class="cards">{card_html}</div>
<h2>Cost view</h2><table>{cost_html}</table>
<p class="meta">Inactivity over {data['lookback_days']} days is a signal, not proof of abandonment. Costs are namespace-level;
Event Hubs are never costed individually. Nothing in this report triggers any change.</p>
<h2>Potentially idle namespaces</h2>{''.join(_finding(f) for f in idle) or '<p>None detected.</p>'}
<h2>Namespaces with unknown activity</h2>{''.join(_finding(f) for f in unknown) or '<p>None.</p>'}
<h2>Suppressed findings (acknowledged by owner; excluded from totals)</h2>
{_li([f"{f['resource_name']}: {f['note']}" for f in suppressed]) if suppressed else '<p>None.</p>'}
<h2>Historical comparison</h2><p>{baseline}</p>
<h3>New findings</h3>{idlist(cmp['new'])}<h3>Persistent findings</h3>{idlist(cmp['persistent'])}
<h3>Resolved findings</h3>{resolved}<h3>Carried forward (not resolved)</h3>{carried}
<h3>Cost changes</h3>{costchg}
<h2>All namespaces</h2><table><tr><th>Name</th><th>Resource group</th><th>SKU</th><th>Created</th><th>Event Hubs</th><th>State</th></tr>{rows}</table>
</body></html>"""
