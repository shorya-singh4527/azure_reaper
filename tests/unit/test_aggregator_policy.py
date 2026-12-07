from config.loader import Policies
from engine.age_detector import assess_age
from engine.confidence_engine import ConfidenceConfig, evaluate_confidence
from engine.finding_aggregator import build_finding, dedupe, finding_id
from engine.idle_detector import IdleDetectorConfig, detect_idle
from engine.recommendation_engine import recommend
from models.cost import CostStatus
from models.finding import IDLE_TYPE, UNKNOWN_TYPE
from policies.policy_engine import PolicyEngine
from tests.factories import NOW, POLICIES, cost_for, ctx, ns


def _finding(c, owner=None):
    act = detect_idle(c, IdleDetectorConfig(POLICIES.required_metrics))
    age = assess_age(c.namespace, 90, NOW)
    conf = evaluate_confidence(c, act, age, owner, ConfidenceConfig())
    return build_finding(c, act, age, conf, recommend(c, act, age, conf, owner), owner, "scan1", NOW)


def test_active_has_no_finding():
    assert _finding(ctx(overrides={"IncomingMessages": 1})) is None


def test_idle_finding_fields_and_cost():
    f = _finding(ctx())
    assert f.finding_type == IDLE_TYPE and f.monthly_cost == 35.0 and f.currency == "USD"
    assert f.historical_cost == 700.0 and f.status == "pending_review" and f.event_hub_count == 1
    assert any("older than" in r or "days old" in r for r in f.reasons)


def test_cost_unavailable_is_none_not_zero():
    f = _finding(ctx(cost=cost_for(ns(), status=CostStatus.NO_DATA)))
    assert f.monthly_cost is None and f.cost_status == "no_data"


def test_unknown_finding_type():
    assert _finding(ctx(metrics_none=True)).finding_type == UNKNOWN_TYPE


def test_stable_id_case_insensitive_and_dedupe():
    f = _finding(ctx())
    assert finding_id(f.resource_id.upper(), IDLE_TYPE) == f.finding_id
    assert len(dedupe([f, f])) == 1


def test_policy_exclusion_and_owner():
    p = PolicyEngine(Policies(exclude_tags={"reaper:ignore": "true"}, exclude_name_patterns=("prod-*",)))
    assert p.evaluate(ns(tags={"Reaper:Ignore": "True"})).excluded
    assert p.evaluate(ns(name="prod-eh")).excluded
    assert not p.evaluate(ns()).excluded
    assert p.owner_of(ns(tags={"Team": "payments"})) == "payments"
    assert p.owner_of(ns()) is None
