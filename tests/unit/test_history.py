from datetime import timedelta

from engine.age_detector import assess_age
from engine.confidence_engine import ConfidenceConfig, evaluate_confidence
from engine.finding_aggregator import build_finding
from engine.idle_detector import IdleDetectorConfig, detect_idle
from engine.recommendation_engine import recommend
from storage.history import reconcile
from tests.factories import NOW, POLICIES, cost_for, ctx, ns


def make(c, when=NOW):
    act = detect_idle(c, IdleDetectorConfig(POLICIES.required_metrics))
    age = assess_age(c.namespace, 90, when)
    conf = evaluate_confidence(c, act, age, None, ConfidenceConfig())
    return build_finding(c, act, age, conf, recommend(c, act, age, conf, None), None, "s", when)


def prev_of(c):
    f = make(c, NOW - timedelta(days=7))
    return f.to_dict()


def run(cur, prev, ok=True, keys=None, states=None):
    return reconcile(cur, prev, inventory_ok=ok, inventory_keys=keys or set(), states=states or {}, now=NOW)


def test_new_when_no_baseline():
    f = make(ctx())
    out, cmp = run([f], None)
    assert cmp.new == [f.finding_id] and not cmp.baseline_available


def test_persistent_keeps_first_detected_and_tracks_cost_change():
    p = prev_of(ctx())
    f = make(ctx(cost=cost_for(ns(), monthly=50.0)))
    out, cmp = run([f], [p], keys={f.resource_id.lower()})
    assert cmp.persistent == [f.finding_id] and f.first_detected == p["first_detected"]
    assert cmp.cost_changes[0]["previous"] == 35.0 and cmp.cost_changes[0]["current"] == 50.0


def test_resolved_when_now_active_with_complete_scan():
    p = prev_of(ctx())
    rid = p["resource_id"].lower()
    out, cmp = run([], [p], keys={rid}, states={rid: "active"})
    assert len(cmp.resolved) == 1 and out[0].status == "resolved"


def test_resolved_when_namespace_deleted():
    p = prev_of(ctx())
    out, cmp = run([], [p], keys=set())
    assert cmp.resolved[0]["reason"].startswith("namespace no longer")


def test_failed_scan_never_resolves():
    p = prev_of(ctx())
    out, cmp = run([], [p], ok=False, keys=set())
    assert not cmp.resolved and out[0].status == "pending_review" and cmp.carried_forward


def test_unknown_now_does_not_resolve_previous_idle():
    p = prev_of(ctx())
    rid = p["resource_id"].lower()
    out, cmp = run([make(ctx(metrics_none=True))], [p], keys={rid}, states={rid: "unknown"})
    assert not cmp.resolved and cmp.carried_forward


def test_activity_change_detected():
    p = prev_of(ctx(overrides={}))
    f = make(ctx())
    f.activity["IncomingBytes"]["value"] = 0.0
    p["activity"]["IncomingBytes"]["value"] = 9.0
    _, cmp = run([f], [p], keys={f.resource_id.lower()})
    assert cmp.activity_changes
