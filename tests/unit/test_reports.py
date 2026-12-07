import csv
import io

from models.scan import ScanRecord
from reporting.csv_report import COLUMNS, render_csv
from reporting.html_report import render_html
from reporting.report_builder import build_report_data
from storage.history import Comparison
from tests.factories import NOW, SUB, ctx, ns
from tests.unit.test_history import make


def _data(findings, rows=None, status="completed"):
    scan = ScanRecord("s1", NOW, SUB, "report_only", "0.1.0", status=status)
    rows = rows or [{"name": f.resource_name, "resource_id": f.resource_id, "resource_group": "rg",
                     "sku": "Standard", "created_at": None, "age_days": 1, "event_hubs": 1,
                     "state": "potentially_idle"} for f in findings]
    return build_report_data(scan, rows, findings, Comparison(), {}, 30)


def test_csv_one_row_per_finding_with_all_columns():
    f = make(ctx())
    rows = list(csv.DictReader(io.StringIO(render_csv(_data([f])).decode("utf-8-sig"))))
    assert len(rows) == 1 and list(rows[0].keys()) == COLUMNS
    assert rows[0]["incoming_messages"] == "0.0" and rows[0]["current_monthly_cost_trailing_30d"] == "35.0"


def test_csv_formula_injection_neutralised():
    f = make(ctx(namespace=ns(name="=cmd")))
    assert "'=cmd" in render_csv(_data([f])).decode()


def test_html_escapes_and_separates_cost_concepts():
    f = make(ctx(namespace=ns(name="<script>x</script>")))
    html = render_html(_data([f]))
    assert "<script>x</script>" not in html and "&lt;script&gt;" in html
    for phrase in ("Historical expenditure", "Current monthly expenditure", "Potential future savings",
                   "Verified realized savings", "Not measured in v0.1"):
        assert phrase in html
    s = _data([f])["summary"]
    assert s["historical_idle"] == {"USD": 700.0} and s["verified_realized_savings"] is None


def test_html_partial_scan_banner():
    assert "partial" in render_html(_data([make(ctx())], status="partial")).lower()


def test_unknown_cost_excluded_from_totals():
    from models.cost import CostStatus
    from tests.factories import cost_for
    f = make(ctx(cost=cost_for(ns(), status=CostStatus.UNAVAILABLE)))
    s = _data([f])["summary"]
    assert s["current_monthly_idle"] == {} and s["idle_without_cost"] == 1
