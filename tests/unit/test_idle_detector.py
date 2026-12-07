from engine.idle_detector import IdleDetectorConfig, detect_idle
from models.finding import ActivityState as S
from models.metrics import MetricStatus as M
from tests.factories import POLICIES, ctx, ns

CFG = IdleDetectorConfig(POLICIES.required_metrics)


def test_completely_idle():
    a = detect_idle(ctx(), CFG)
    assert a.state is S.POTENTIALLY_IDLE and a.retained_data is False
    assert any("IncomingMessages was zero" in r for r in a.reasons)


def test_active_by_messages():
    assert detect_idle(ctx(overrides={"IncomingMessages": 5}), CFG).state is S.ACTIVE


def test_active_by_connections_only():
    assert detect_idle(ctx(overrides={"ConnectionsOpened": 2}), CFG).state is S.ACTIVE


def test_missing_metrics_is_unknown_not_idle():
    a = detect_idle(ctx(statuses={"IncomingMessages": M.NO_DATA}), CFG)
    assert a.state is S.UNKNOWN and "IncomingMessages" in a.unknown_metrics


def test_metrics_failure_is_unknown():
    assert detect_idle(ctx(metrics_none=True), CFG).state is S.UNKNOWN


def test_partial_metrics_with_activity_is_still_active():
    a = detect_idle(ctx(overrides={"OutgoingBytes": 10}, statuses={"IncomingMessages": M.ERROR}), CFG)
    assert a.state is S.ACTIVE  # positive evidence outweighs a gap


def test_unsupported_metric_is_unknown():
    assert detect_idle(ctx(statuses={"ActiveConnections": M.UNSUPPORTED}), CFG).state is S.UNKNOWN


def test_no_data_policy_flag_downgrades_to_assumed_zero():
    cfg = IdleDetectorConfig(POLICIES.required_metrics, no_data_counts_as_zero=True)
    a = detect_idle(ctx(statuses={"IncomingMessages": M.NO_DATA}), cfg)
    assert a.state is S.POTENTIALLY_IDLE and a.assumed_zero_metrics == ("IncomingMessages",)


def test_error_never_assumed_zero_even_with_flag():
    cfg = IdleDetectorConfig(POLICIES.required_metrics, no_data_counts_as_zero=True)
    assert detect_idle(ctx(statuses={"IncomingMessages": M.ERROR}), cfg).state is S.UNKNOWN


def test_retained_data_flag():
    assert detect_idle(ctx(overrides={"Size": 4096}), CFG).retained_data is True


def test_entity_states_unknown_without_entity_metrics():
    a = detect_idle(ctx(namespace=ns(hubs=("a", "b"))), CFG)
    assert a.entity_states == {"a": "unknown", "b": "unknown"}
