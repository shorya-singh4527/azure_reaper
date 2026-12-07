import json
from pathlib import Path

from collectors.eventhub_cost import EventHubCostCollector
from collectors.eventhub_inventory import EventHubInventoryCollector
from collectors.eventhub_metrics import EventHubMetricsCollector
from collectors.arm_client import ArmError
from models.cost import CostStatus
from models.metrics import MetricStatus as M
from tests.factories import NOW, SUB, ns
from tests.fakes import FakeArm

FX = Path(__file__).parent.parent / "fixtures"


def fx(name):
    return json.loads((FX / name).read_text())


def test_inventory_paginates_resource_graph_and_hubs():
    seen_tokens = []

    def rg(url, body):
        tok = body["options"].get("$skipToken")
        seen_tokens.append(tok)
        return fx("resource_graph_page2.json") if tok else fx("resource_graph_page1.json")

    def hubs(url, body):
        if "dev-eh-01" in url and "page=2" not in url:
            return {"value": [{"name": "h1", "id": "id1", "properties": {
                "partitionCount": 4, "retentionDescription": {"cleanupPolicy": "Delete",
                "retentionTimeInHours": 168}, "status": "Active"}}], "nextLink": url + "&page=2"}
        if "dev-eh-01" in url:
            return {"value": [{"name": "h2", "id": "id2", "properties": {"partitionCount": 2,
                    "messageRetentionInDays": 1}}]}
        return {"value": []}

    pe = {"properties": {"privateEndpointConnections": [
        {"properties": {"privateLinkServiceConnectionState": {"status": "Approved"}}},
        {"properties": {"privateLinkServiceConnectionState": {"status": "Rejected"}}}]}}
    arm = FakeArm().on("POST", "ResourceGraph", rg).on("GET", "/eventhubs", hubs).on("GET", "?api-version=2024-01-01", pe)
    out = EventHubInventoryCollector(arm, SUB).collect()
    assert out[0].private_endpoint_connections == 1
    assert seen_tokens == [None, "page2"] and [n.name for n in out] == ["dev-eh-01", "dev-eh-02"]
    first = out[0]
    assert [h.name for h in first.event_hubs] == ["h1", "h2"]
    assert first.event_hubs[1].retention_hours == 24 and first.created_at.year == 2021
    assert first.sku_name == "Standard" and first.capacity == 1 and out[1].auto_inflate is True
    assert not hasattr(first.event_hubs[0], "sku_name")  # hubs carry no namespace-level attrs


def test_inventory_hub_failure_is_recorded_not_fatal():
    def boom(url, body):
        raise ArmError("403", status=403)
    arm = FakeArm().on("POST", "ResourceGraph", fx("resource_graph_page2.json")).on("GET", "/eventhubs", boom).on("GET", "?api-version=2024-01-01", {"properties": {"privateEndpointConnections": []}})
    n = EventHubInventoryCollector(arm, SUB).collect()[0]
    assert n.hubs_enumerated is False and "enumeration failed" in n.inventory_errors[0]


def _metric_payload(names, values):
    def mk(n):
        pts = [{"timeStamp": f"2026-11-{d:02d}T00:00:00Z", **v} for d, v in enumerate(values, 1)]
        return {"name": {"value": n}, "unit": "Count", "timeseries": [{"data": pts}]}
    return {"value": [mk(n) for n in names]}


def test_metrics_zero_is_ok_and_missing_is_no_data():
    def q(url, body):
        if "aggregation=Total" in url:
            names = ["IncomingMessages", "OutgoingMessages", "IncomingBytes", "OutgoingBytes"]
            p = _metric_payload(names, [{"total": 0.0}] * 3)       # real zeros
            p["value"].append({"name": {"value": "ConnectionsOpened"}, "unit": "Count",
                               "timeseries": [{"data": [{"timeStamp": "x"}]}]})  # no values
            return p
        return _metric_payload(["ActiveConnections", "Size"], [{"maximum": 0.0}])
    arm = (FakeArm().on("GET", "metricDefinitions", fx("metric_definitions.json"))
           .on("GET", "/metrics?", q))
    nm = EventHubMetricsCollector(arm, 30).collect_namespace(ns(), NOW)
    assert nm.metrics["IncomingMessages"].status is M.OK and nm.metrics["IncomingMessages"].value == 0
    assert nm.metrics["ConnectionsOpened"].status is M.NO_DATA and nm.metrics["ConnectionsOpened"].value is None
    assert nm.window_days == 30 and nm.window_end == NOW


def test_metrics_unsupported_and_error_are_distinct():
    defs = {"value": [d for d in fx("metric_definitions.json")["value"]
                      if d["name"]["value"] not in ("Size", "ActiveConnections")]}

    def q(url, body):
        raise ArmError("boom", status=500)
    arm = FakeArm().on("GET", "metricDefinitions", defs).on("GET", "/metrics?", q)
    nm = EventHubMetricsCollector(arm, 30).collect_namespace(ns(), NOW)
    assert nm.metrics["Size"].status is M.UNSUPPORTED
    assert nm.metrics["IncomingMessages"].status is M.ERROR and nm.errors


def test_metrics_definitions_failure_marks_everything_error():
    def boom(url, body):
        raise ArmError("403", status=403)
    nm = EventHubMetricsCollector(FakeArm().on("GET", "metricDefinitions", boom), 30).collect_namespace(ns(), NOW)
    assert all(m.status is M.ERROR for m in nm.metrics.values())


def test_entity_level_metrics_split_by_entityname_and_top_set():
    urls = []

    def q(url, body):
        urls.append(url)
        if "filter" in url.lower() and "aggregation=Total" in url:
            ts = lambda e, v: {"metadatavalues": [{"name": {"value": "entityname"}, "value": e}],
                               "data": [{"total": v}]}
            return {"value": [{"name": {"value": "IncomingMessages"}, "unit": "Count",
                               "timeseries": [ts("hub-a", 5), ts("hub-b", 0)]}]}
        return {"value": []}
    arm = FakeArm().on("GET", "metricDefinitions", fx("metric_definitions.json")).on("GET", "/metrics?", q)
    nm = EventHubMetricsCollector(arm, 30).collect_namespace(ns(), NOW)
    assert nm.entity_metrics["hub-a"]["IncomingMessages"].value == 5
    assert nm.entity_metrics["hub-b"]["IncomingMessages"].value == 0
    assert any("top=1000" in u for u in urls)


def _cost_page(rows):
    return {"properties": {"columns": [{"name": "Cost"}, {"name": "ResourceId"}, {"name": "Currency"}],
                           "rows": rows}}


def test_cost_collector_namespace_level_and_missing_not_zero():
    rid = ns().resource_id.lower()
    calls = []

    def q(url, body):
        calls.append(body)
        return _cost_page([[35.5, rid.upper(), "USD"]] if len(calls) == 1 else [[700.0, rid, "USD"]])
    out = EventHubCostCollector(FakeArm().on("POST", "CostManagement", q), SUB, "actual", 360).collect(NOW)
    c = out[rid]
    assert (c.monthly_cost, c.historical_cost, c.currency, c.status) == (35.5, 700.0, "USD", CostStatus.OK)
    assert calls[0]["type"] == "ActualCost" and calls[0]["dataset"]["grouping"][0]["name"] == "ResourceId"
    assert "other" not in out


def test_cost_primary_failure_raises_historical_failure_degrades():
    def boom(url, body):
        raise ArmError("429", status=429)
    try:
        EventHubCostCollector(FakeArm().on("POST", "CostManagement", boom), SUB, "actual", 360).collect(NOW)
    except ArmError:
        pass
    else:
        raise AssertionError("expected failure")
    rid = ns().resource_id.lower()
    n = []

    def q(url, body):
        n.append(1)
        if len(n) == 2:
            raise ArmError("500", status=500)
        return _cost_page([[10.0, rid, "EUR"]])
    out = EventHubCostCollector(FakeArm().on("POST", "CostManagement", q), SUB, "amortized", 360).collect(NOW)
    assert out[rid].monthly_cost == 10.0 and out[rid].historical_cost is None and out[rid].error
