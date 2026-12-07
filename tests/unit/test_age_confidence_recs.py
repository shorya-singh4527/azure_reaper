from engine.age_detector import assess_age
from engine.confidence_engine import ConfidenceConfig, evaluate_confidence
from engine.idle_detector import IdleDetectorConfig, detect_idle
from engine.recommendation_engine import recommend
from models.cost import CostStatus
from models.finding import Confidence as C
from tests.factories import NOW, POLICIES, cost_for, ctx, ns

CFG = IdleDetectorConfig(POLICIES.required_metrics)
CC = ConfidenceConfig(30)


def _eval(c, owner=None, days=90):
    act = detect_idle(c, CFG)
    age = assess_age(c.namespace, days, NOW)
    conf = evaluate_confidence(c, act, age, owner, CC)
    return act, age, conf


def test_age_old_and_young_and_unknown():
    assert assess_age(ns(created_days_ago=1800), 90, NOW).is_old
    assert not assess_age(ns(created_days_ago=7), 90, NOW).is_old
    a = assess_age(ns(created_days_ago=None), 90, NOW)
    assert a.age_days is None and not a.is_old


def test_high_confidence_old_idle_standard():
    assert _eval(ctx())[2].level is C.HIGH


def test_young_namespace_lower_confidence():
    assert _eval(ctx(namespace=ns(created_days_ago=7)))[2].level is C.MEDIUM


def test_retained_data_lowers_confidence():
    assert _eval(ctx(overrides={"Size": 10}))[2].level is C.MEDIUM


def test_short_window_is_low():
    assert _eval(ctx(days=7))[2].level is C.LOW


def test_unknown_activity_gives_unknown_confidence():
    assert _eval(ctx(metrics_none=True))[2].level is C.UNKNOWN


def test_every_level_has_explanation():
    assert _eval(ctx())[2].factors and _eval(ctx(metrics_none=True))[2].factors


def test_recommendations_idle_old_high_includes_decommission_after_approval():
    c = ctx()
    act, age, conf = _eval(c)
    codes = [r.code for r in recommend(c, act, age, conf, None)]
    assert codes[0] == "VALIDATE_OWNER" and "CONSIDER_DECOMMISSION" in codes
    assert "REVIEW_RETAINED_DATA" not in codes


def test_recommendations_cost_unavailable():
    c = ctx(cost=cost_for(ns(), status=CostStatus.UNAVAILABLE))
    act, age, conf = _eval(c)
    recs = recommend(c, act, age, conf, "team-x")
    assert any("Cost is unavailable" in r.action for r in recs)
    assert recs[0].action.startswith("Contact team-x")


def test_unknown_gets_investigate_only():
    c = ctx(metrics_none=True)
    act, age, conf = _eval(c)
    assert [r.code for r in recommend(c, act, age, conf, None)] == ["INVESTIGATE_METRICS_GAP"]
