"""End-to-end run through the real orchestrator against a routed fake ARM (no Azure needed)."""
import json
import os
from datetime import timedelta
from pathlib import Path

import pytest
from collectors.arm_client import ArmError
from config.loader import Policies, parse_settings
from engine.orchestrator import Orchestrator
from storage.file_store import FileStore
from tests.factories import NOW, SUB
from tests.fakes import FakeArm

FX = Path(__file__).parent.parent / "fixtures"
IDLE = f"/subscriptions/{SUB}/resourceGroups/rg-dev/providers/Microsoft.EventHub/namespaces/dev-eh-01"
BUSY = IDLE.replace("dev-eh-01", "dev-eh-02")


def settings(tmp):
    return parse_settings({"azure": {"subscription_id": SUB}, "storage": {"base_directory": str(tmp / "data")},
                           "logging": {"directory": str(tmp / "logs")}})


def build_arm(cost_fails=False, metrics_fail_for=None):
    defs = json.loads((FX / "metric_definitions.json").read_text())
    rg = {"data": json.loads((FX / "resource_graph_page1.json").read_text())["data"]
          + json.loads((FX / "resource_graph_page2.json").read_text())["data"]}

    def metrics(url, body):
        if metrics_fail_for and metrics_fail_for in url:
            raise ArmError("500", status=500)
        busy = "dev-eh-02" in url
        total = {"total": 120.0 if busy else 0.0}
        mx = {"maximum": 3.0 if busy else 0.0}
        if "aggregation=Total" in url:
            names = ["IncomingMessages", "OutgoingMessages", "IncomingBytes", "OutgoingBytes", "ConnectionsOpened"]
            return {"value": [{"name": {"value": n}, "unit": "Count",
                               "timeseries": [{"data": [{"timeStamp": "t", **total}]}]} for n in names]}
        return {"value": [{"name": {"value": n}, "unit": "Count",
                           "timeseries": [{"data": [{"timeStamp": "t", **mx}]}]} for n in ("ActiveConnections", "Size")]}

    def cost(url, body):
        if cost_fails:
            raise ArmError("403 forbidden", status=403)
        return {"properties": {"columns": [{"name": "Cost"}, {"name": "ResourceId"}, {"name": "Currency"}],
                               "rows": [[35.0, IDLE.lower(), "USD"], [900.0, BUSY.lower(), "USD"]]}}
    return (FakeArm().on("GET", f"/subscriptions/{SUB}?api", {"displayName": "Dev", "state": "Enabled"})
            .on("POST", "ResourceGraph", rg).on("GET", "/eventhubs", {"value": [
                {"name": "hub1", "id": "x", "properties": {"partitionCount": 2}}]})
            .on("GET", f"{IDLE}?api", {"properties": {"privateEndpointConnections": []}})
            .on("GET", f"{BUSY}?api", {"properties": {"privateEndpointConnections": []}})
            .on("GET", "/disasterRecoveryConfigs", {"value": []})
            .on("GET", "/Microsoft.Authorization/locks", {"value": []})
            .on("GET", "eventtypes/management/values", {"value": []})
            .on("GET", "metricDefinitions", defs).on("GET", "/metrics?", metrics)
            .on("POST", "CostManagement", cost))


def run(tmp, arm, when):
    return Orchestrator(settings(tmp), Policies(), client=arm, clock=lambda: when).run()


def test_full_scan_detects_old_idle_namespace_and_writes_reports(tmp_path):
    scan = run(tmp_path, build_arm(), NOW)
    assert scan.status == "completed", scan.errors
    base = tmp_path / "data"
    findings = json.loads((base / "findings/2026-12-07.json").read_text())["findings"]
    assert [f["resource_name"] for f in findings] == ["dev-eh-01"]   # busy namespace has no finding
    f = findings[0]
    assert f["confidence"] == "high" and f["monthly_cost"] == 35.0 and f["finding_type"] == "potentially_idle_eventhub"
    assert (base / "reports/2026-12-07/report.html").exists() and (base / "reports/2026-12-07/findings.csv").exists()
    assert (base / "inventory/2026-12-07.json").exists() and (base / "scans/2026-12-07.json").exists()
    assert scan.counts["namespaces"] == 2 and scan.counts["event_hubs"] == 2


def test_only_get_and_read_posts_are_issued():
    arm = build_arm()
    import tempfile
    run(Path(tempfile.mkdtemp()), arm, NOW)
    posts = {u.split("?")[0].split("/providers/")[-1] for m, u in arm.calls if m == "POST"}
    assert posts <= {"Microsoft.ResourceGraph/resources", "Microsoft.CostManagement/query"}
    assert {m for m, _ in arm.calls} <= {"GET", "POST"}


def test_cost_failure_does_not_block_analysis(tmp_path):
    scan = run(tmp_path, build_arm(cost_fails=True), NOW)
    f = json.loads((tmp_path / "data/findings/2026-12-07.json").read_text())["findings"][0]
    assert f["monthly_cost"] is None and f["cost_status"] == "unavailable"
    assert scan.status == "partial" and any(c.name == "eventhub_cost" and c.status == "failed" for c in scan.collectors)


def test_metrics_failure_makes_namespace_unknown_never_idle(tmp_path):
    scan = run(tmp_path, build_arm(metrics_fail_for="dev-eh-01"), NOW)
    f = json.loads((tmp_path / "data/findings/2026-12-07.json").read_text())["findings"][0]
    assert f["finding_type"] == "activity_unknown_eventhub" and f["confidence"] == "unknown"
    assert scan.status == "partial"


def test_weekly_history_persist_and_failed_scan_does_not_resolve(tmp_path):
    run(tmp_path, build_arm(), NOW)
    s2 = run(tmp_path, build_arm(), NOW + timedelta(days=7))
    f2 = json.loads((tmp_path / "data/findings/2026-12-14.json").read_text())["findings"][0]
    first = json.loads((tmp_path / "data/findings/2026-12-07.json").read_text())["findings"][0]
    assert f2["first_detected"] == first["first_detected"] and s2.status == "completed"

    # week 3: Resource Graph outage -> scan fails, previous finding stays open
    arm = build_arm()
    arm.routes = [r for r in arm.routes if "ResourceGraph" not in r[1]]
    arm.on("POST", "ResourceGraph", lambda u, b: (_ for _ in ()).throw(ArmError("503", status=503)))
    s3 = run(tmp_path, arm, NOW + timedelta(days=14))
    f3 = json.loads((tmp_path / "data/findings/2026-12-21.json").read_text())
    assert s3.status == "failed" and f3["findings"][0]["status"] == "pending_review"


def test_namespace_becoming_active_resolves(tmp_path):
    run(tmp_path, build_arm(), NOW)
    arm = build_arm()
    orig = arm.routes
    arm.routes = [r for r in orig if r[1] != "/metrics?"]
    arm.on("GET", "/metrics?", lambda url, b: {"value": [{"name": {"value": n}, "unit": "Count",
           "timeseries": [{"data": [{"timeStamp": "t", "total": 9.0, "maximum": 2.0}]}]}
           for n in ("IncomingMessages", "OutgoingMessages", "IncomingBytes", "OutgoingBytes",
                     "ConnectionsOpened", "ActiveConnections", "Size")]})
    s = run(tmp_path, arm, NOW + timedelta(days=7))
    data = json.loads((tmp_path / "data/findings/2026-12-14.json").read_text())["findings"]
    assert data[0]["status"] == "resolved" and s.counts["resolved"] == 1


def test_optional_real_subscription():
    if not os.environ.get("REAPER_IT_SUBSCRIPTION"):
        pytest.skip("set REAPER_IT_SUBSCRIPTION to run against a real Dev subscription (read-only)")
    from auth.azure_auth import build_credential
    from collectors.arm_client import ArmClient
    from collectors.eventhub_inventory import EventHubInventoryCollector
    from utils.retry import RetryPolicy
    s = parse_settings({"azure": {"subscription_id": os.environ["REAPER_IT_SUBSCRIPTION"],
                                  "authentication": os.environ.get("REAPER_IT_AUTH", "azure_cli")},
                        "storage": {"base_directory": "/tmp/reaper-it"}})
    client = ArmClient(build_credential(s), RetryPolicy())
    assert isinstance(EventHubInventoryCollector(client, s.subscription_id).collect(), list)


def _findings(tmp, date):
    return json.loads((tmp / f"data/findings/{date}.json").read_text())["findings"]


def test_active_suppression_keeps_finding_but_excludes_from_totals(tmp_path):
    from datetime import date
    from config.loader import Suppression
    pol = Policies(suppressions=(Suppression("DR secondary", "team-a", date(2027, 6, 1), name="dev-eh-01"),))
    scan = Orchestrator(settings(tmp_path), pol, client=build_arm(), clock=lambda: NOW).run()
    f = _findings(tmp_path, "2026-12-07")[0]
    assert f["status"] == "suppressed" and "DR secondary" in f["note"]
    html = (tmp_path / "data/reports/2026-12-07/report.html").read_text()
    assert "Suppressed findings" in html and "DR secondary" in html
    summary = (tmp_path / "data/reports/2026-12-07/summary.txt").read_text()
    assert "suppressed findings: 1" in summary and "n/a" in summary   # no idle spend counted
    assert scan.status == "completed"


def test_expired_suppression_reactivates_finding_with_note(tmp_path):
    from datetime import date
    from config.loader import Suppression
    pol = Policies(suppressions=(Suppression("old reason", "team-a", date(2026, 1, 1), name="dev-eh-01"),))
    Orchestrator(settings(tmp_path), pol, client=build_arm(), clock=lambda: NOW).run()
    f = _findings(tmp_path, "2026-12-07")[0]
    assert f["status"] == "pending_review" and "expired" in f["note"]


def test_dependency_signals_flow_into_finding_and_confidence(tmp_path):
    arm = build_arm()
    arm.routes = [r for r in arm.routes if r[1] != "/disasterRecoveryConfigs"]
    arm.on("GET", "/disasterRecoveryConfigs", {"value": [{"name": "dr", "properties": {"partnerNamespace": "p"}}]})
    scan = run(tmp_path, arm, NOW)
    f = _findings(tmp_path, "2026-12-07")[0]
    assert f["confidence"] == "medium" and f["signals"]["geo_dr_partners"] == ["p"]
    assert "CONSIDER_DECOMMISSION" not in [r["code"] for r in f["recommendations"]]


def test_probe_reports_raw_responses_hints_and_saves_file(tmp_path):
    from engine.probe import format_probe, run_probe
    arm = build_arm()
    arm.routes = [r for r in arm.routes if r[1] != "/metrics?"]
    arm.on("GET", "/metrics?", lambda url, b: {"value": []})       # idle namespace returning empty series
    out = run_probe(arm, settings(tmp_path), "DEV-EH-01", FileStore(tmp_path / "data"), NOW)
    text = format_probe(out)
    assert "no_data" in text and "no_data_counts_as_zero" in " ".join(out["hints"])
    assert Path(out["saved_to"]).exists() and "metric_definitions" in out["raw"]
    with pytest.raises(LookupError):
        run_probe(arm, settings(tmp_path), "nope", FileStore(tmp_path / "data"), NOW)
