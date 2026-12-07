import dataclasses
from datetime import date

import pytest
from collectors.arm_client import ArmError
from collectors.eventhub_signals import EventHubSignalsCollector
from config.loader import ConfigError, Policies, Suppression, parse_suppressions
from engine.age_detector import assess_age
from engine.confidence_engine import ConfidenceConfig, evaluate_confidence
from engine.idle_detector import IdleDetectorConfig, detect_idle
from engine.recommendation_engine import recommend
from models.finding import Confidence as C
from policies.policy_engine import PolicyEngine
from tests.factories import NOW, POLICIES, SUB, ctx, ns, signals_for
from tests.fakes import FakeArm


def _conf(c):
    act = detect_idle(c, IdleDetectorConfig(POLICIES.required_metrics))
    age = assess_age(c.namespace, 90, NOW)
    conf = evaluate_confidence(c, act, age, None, ConfidenceConfig())
    return act, age, conf


def test_signals_collector_detects_dependencies():
    n = dataclasses.replace(ns(), private_endpoint_connections=0)
    arm = (FakeArm()
           .on("GET", "/disasterRecoveryConfigs", {"value": [{"name": "dr", "properties": {"partnerNamespace": "/x/partner"}}]})
           .on("GET", "/Microsoft.Authorization/locks", {"value": [{"properties": {"level": "CanNotDelete"}}]})
           .on("GET", "eventtypes/management/values", {"value": [
               {"operationName": {"value": "Microsoft.EventHub/namespaces/write"}, "status": {"value": "Succeeded"},
                "eventTimestamp": "2026-12-01T00:00:00Z"},
               {"operationName": {"value": "Microsoft.EventHub/namespaces/write"}, "status": {"value": "Started"},
                "eventTimestamp": "2026-12-02T00:00:00Z"}]}))
    sg = EventHubSignalsCollector(arm, SUB, 120).collect(n, NOW)
    assert sg.geo_dr_partners == ("/x/partner",) and sg.locks == ("CanNotDelete",)
    assert sg.control_plane_writes == 1 and sg.window_days == 90   # capped at Activity Log retention
    assert not sg.incomplete and len(sg.present) == 2


def test_signals_fail_soft_and_mark_incomplete():
    def boom(url, body):
        raise ArmError("403", status=403)
    arm = (FakeArm().on("GET", "/disasterRecoveryConfigs", boom).on("GET", "/Microsoft.Authorization/locks", {"value": []})
           .on("GET", "eventtypes/management/values", boom))
    sg = EventHubSignalsCollector(arm, SUB, 90).collect(dataclasses.replace(ns(), private_endpoint_connections=0), NOW)
    assert sg.geo_dr_partners is None and sg.incomplete == ["Geo-DR"]
    assert sg.control_plane_writes is None and any("informational" in e for e in sg.errors)


def test_dependency_signals_lower_confidence_once():
    assert _conf(ctx())[2].level is C.HIGH
    c = ctx(signals=signals_for(ns(), geo_dr=["p"], capture=["h"], pe=2, locks=["CanNotDelete"]))
    level = _conf(c)[2]
    assert level.level is C.MEDIUM          # combined into ONE penalty, not stacked
    assert any("Geo-DR pairing with p" in f for f in level.factors)


def test_unchecked_dependencies_lower_confidence_and_block_decommission_advice():
    c = ctx(signals=None)
    act, age, conf = _conf(c)
    assert conf.level is C.MEDIUM
    assert "CONSIDER_DECOMMISSION" not in [r.code for r in recommend(c, act, age, conf, None)]


def test_control_plane_writes_are_informational_only():
    assert _conf(ctx(signals=signals_for(ns(), writes=12)))[2].level is C.HIGH


def test_dependency_recommendations():
    c = ctx(signals=signals_for(ns(), geo_dr=["p"], locks=["ReadOnly"]))
    act, age, conf = _conf(c)
    codes = [r.code for r in recommend(c, act, age, conf, None)]
    assert "REVIEW_DR_PAIRING" in codes and "REVIEW_LOCK" in codes and "CONSIDER_DECOMMISSION" not in codes


def test_90_day_window_noted_as_positive():
    c = ctx(days=90)
    assert any("full quarter" in f for f in _conf(c)[2].factors)


def test_suppression_validation():
    with pytest.raises(ConfigError):
        parse_suppressions({"suppressions": [{"name": "x", "reason": "", "owner": "o", "expires": "nope"}]})
    with pytest.raises(ConfigError):
        parse_suppressions({"suppressions": [{"reason": "r", "owner": "o", "expires": "2027-01-01"}]})
    s = parse_suppressions({"suppressions": [{"name": "DEV-EH-01", "reason": "DR", "owner": "t", "expires": "2027-01-01"}]})
    assert s[0].expires == date(2027, 1, 1)


def test_suppression_active_expired_and_matching():
    s_act = Suppression("DR", "team", date(2027, 1, 1), name="dev-eh-01")
    s_old = Suppression("old", "team", date(2026, 1, 1), resource_id=ns(name="other").resource_id)
    p = PolicyEngine(Policies(suppressions=(s_act, s_old)))
    assert p.suppression_for(ns(), date(2026, 12, 7)) == (s_act, None)
    assert p.suppression_for(ns(), date(2027, 6, 1)) == (None, s_act)
    assert p.suppression_for(ns(name="OTHER"), date(2026, 12, 7)) == (None, s_old)
    assert p.suppression_for(ns(name="unrelated"), date(2026, 12, 7)) == (None, None)
