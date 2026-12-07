import pytest
from config.loader import ConfigError, parse_policies, parse_settings

GOOD = {"azure": {"subscription_id": "11111111-2222-3333-4444-555555555555"},
        "storage": {"base_directory": "./data"}}


def test_valid_defaults():
    s = parse_settings(GOOD)
    assert s.lookback_days == 90 and s.mode == "report_only" and s.authentication == "managed_identity"


def test_placeholder_subscription_rejected():
    bad = {**GOOD, "azure": {"subscription_id": "DEV_SUBSCRIPTION_ID"}}
    with pytest.raises(ConfigError, match="subscription"):
        parse_settings(bad)


def test_all_errors_reported_together():
    bad = {"azure": {"subscription_id": "x", "authentication": "password"},
           "metrics": {"lookback_days": 400}, "execution": {"mode": "delete"}}
    try:
        parse_settings(bad)
    except ConfigError as exc:
        assert len(exc.errors) >= 5
    else:
        raise AssertionError("expected ConfigError")


def test_lookback_limit_is_azure_monitor_retention():
    with pytest.raises(ConfigError):
        parse_settings({**GOOD, "metrics": {"lookback_days": 94}})


def test_unknown_required_metric_rejected():
    with pytest.raises(ConfigError):
        parse_policies({"idle": {"required_metrics": ["Bogus"]}})
