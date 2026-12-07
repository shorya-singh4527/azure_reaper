"""Load and validate settings.yaml / policies.yaml. Fails fast with all errors listed."""
from __future__ import annotations

import re
from datetime import date
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

KNOWN_METRICS = ("IncomingMessages", "OutgoingMessages", "IncomingBytes", "OutgoingBytes",
                 "ActiveConnections", "ConnectionsOpened", "Size")
_GUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")


class ConfigError(Exception):
    """Raised with every validation problem found, not just the first."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("Invalid configuration:\n - " + "\n - ".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class Settings:
    subscription_id: str
    authentication: str
    managed_identity_client_id: str | None
    event_hubs_enabled: bool
    lookback_days: int
    minimum_age_days: int
    cost_enabled: bool
    cost_type: str
    cost_history_days: int
    mode: str
    retry_max_attempts: int
    retry_base_delay: float
    http_timeout: float
    base_directory: Path
    log_directory: Path
    log_level: str
    report_formats: tuple[str, ...]


@dataclass(frozen=True)
class Suppression:
    """Owner-approved, time-boxed acknowledgement. Expired suppressions stop applying automatically."""
    reason: str
    owner: str
    expires: date
    name: str | None = None
    resource_id: str | None = None

    def matches(self, ns_name: str, ns_id: str) -> bool:
        return ((self.name is not None and self.name.lower() == ns_name.lower())
                or (self.resource_id is not None and self.resource_id.lower() == ns_id.lower()))


@dataclass(frozen=True)
class Policies:
    exclude_tags: dict[str, str] = field(default_factory=dict)
    exclude_name_patterns: tuple[str, ...] = ()
    exclude_resource_groups: tuple[str, ...] = ()
    owner_tag_keys: tuple[str, ...] = ("owner", "team", "costcenter", "contact")
    required_metrics: tuple[str, ...] = ("IncomingMessages", "OutgoingMessages", "IncomingBytes",
                                         "OutgoingBytes", "ActiveConnections", "ConnectionsOpened")
    no_data_counts_as_zero: bool = False
    connection_activity_threshold: float = 0
    min_confidence_window_days: int = 30
    suppressions: tuple["Suppression", ...] = ()


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError([f"config file not found: {path}"]) from None
    except yaml.YAMLError as exc:
        raise ConfigError([f"{path}: invalid YAML: {exc}"]) from exc
    if not isinstance(data, dict):
        raise ConfigError([f"{path}: top level must be a mapping"])
    return data


def _get(data: dict, *keys: str, default: Any = None) -> Any:
    cur: Any = data
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return default if cur is None else cur


def parse_settings(data: dict[str, Any]) -> Settings:
    errors: list[str] = []
    sub = str(_get(data, "azure", "subscription_id", default=""))
    if not _GUID.match(sub):
        errors.append("azure.subscription_id must be a subscription GUID (placeholder not replaced?)")
    auth = str(_get(data, "azure", "authentication", default="managed_identity"))
    if auth not in ("managed_identity", "azure_cli"):
        errors.append("azure.authentication must be 'managed_identity' or 'azure_cli'")
    lookback = _get(data, "metrics", "lookback_days", default=90)
    if not isinstance(lookback, int) or isinstance(lookback, bool) or not 1 <= lookback <= 93:
        errors.append("metrics.lookback_days must be an integer 1..93 (Azure Monitor retains 93 days)")
    min_age = _get(data, "detection", "minimum_age_days", default=90)
    if not isinstance(min_age, int) or isinstance(min_age, bool) or min_age < 0:
        errors.append("detection.minimum_age_days must be an integer >= 0")
    cost_type = str(_get(data, "cost", "cost_type", default="actual")).lower()
    if cost_type not in ("actual", "amortized"):
        errors.append("cost.cost_type must be 'actual' or 'amortized'")
    hist = _get(data, "cost", "history_days", default=360)
    if not isinstance(hist, int) or not 30 <= hist <= 360:
        errors.append("cost.history_days must be an integer 30..360")
    mode = str(_get(data, "execution", "mode", default="report_only"))
    if mode != "report_only":
        errors.append("execution.mode must be 'report_only' (the only supported mode)")
    attempts = _get(data, "execution", "retry_max_attempts", default=5)
    if not isinstance(attempts, int) or not 1 <= attempts <= 10:
        errors.append("execution.retry_max_attempts must be an integer 1..10")
    formats = _get(data, "reporting", "formats", default=["html", "csv"])
    if not isinstance(formats, list) or not formats or not set(formats) <= {"html", "csv"}:
        errors.append("reporting.formats must be a non-empty list drawn from: html, csv")
    base = _get(data, "storage", "base_directory")
    if not base:
        errors.append("storage.base_directory is required")
    if errors:
        raise ConfigError(errors)
    return Settings(
        subscription_id=sub.lower(), authentication=auth,
        managed_identity_client_id=_get(data, "azure", "managed_identity_client_id"),
        event_hubs_enabled=bool(_get(data, "crawler", "event_hubs", "enabled", default=True)),
        lookback_days=lookback, minimum_age_days=min_age,
        cost_enabled=bool(_get(data, "cost", "enabled", default=True)),
        cost_type=cost_type, cost_history_days=hist, mode=mode,
        retry_max_attempts=attempts,
        retry_base_delay=float(_get(data, "execution", "retry_base_delay_seconds", default=1.0)),
        http_timeout=float(_get(data, "execution", "http_timeout_seconds", default=60)),
        base_directory=Path(base),
        log_directory=Path(_get(data, "logging", "directory", default="./logs")),
        log_level=str(_get(data, "logging", "level", default="INFO")).upper(),
        report_formats=tuple(formats),
    )


def parse_policies(data: dict[str, Any]) -> Policies:
    defaults = Policies()
    errors: list[str] = []
    required = tuple(_get(data, "idle", "required_metrics", default=list(defaults.required_metrics)))
    unknown = [m for m in required if m not in KNOWN_METRICS]
    if unknown:
        errors.append(f"idle.required_metrics contains unknown metrics: {unknown}")
    if not required:
        errors.append("idle.required_metrics must not be empty")
    tags = _get(data, "exclusions", "tags", default={})
    if not isinstance(tags, dict):
        errors.append("exclusions.tags must be a mapping")
    window = _get(data, "confidence", "min_window_days", default=30)
    if not isinstance(window, int) or window < 1:
        errors.append("confidence.min_window_days must be an integer >= 1")
    if errors:
        raise ConfigError(errors)
    return Policies(
        exclude_tags={str(k).lower(): str(v).lower() for k, v in tags.items()},
        exclude_name_patterns=tuple(_get(data, "exclusions", "name_patterns", default=[])),
        exclude_resource_groups=tuple(
            str(g).lower() for g in _get(data, "exclusions", "resource_groups", default=[])),
        owner_tag_keys=tuple(
            str(k).lower() for k in _get(data, "ownership", "tag_keys", default=list(defaults.owner_tag_keys))),
        required_metrics=required,
        no_data_counts_as_zero=bool(_get(data, "idle", "no_data_counts_as_zero", default=False)),
        connection_activity_threshold=float(_get(data, "idle", "connection_activity_threshold", default=0)),
        min_confidence_window_days=window,
    )


def load_settings(path: str | Path) -> Settings:
    return parse_settings(_load_yaml(Path(path)))


def load_policies(path: str | Path) -> Policies:
    return parse_policies(_load_yaml(Path(path)))


def parse_suppressions(data: dict[str, Any]) -> tuple[Suppression, ...]:
    items = data.get("suppressions") or []
    errors: list[str] = []
    out: list[Suppression] = []
    if not isinstance(items, list):
        raise ConfigError(["suppressions must be a list"])
    for i, item in enumerate(items, 1):
        where = f"suppressions[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        name, rid = item.get("name"), item.get("resource_id")
        if not name and not rid:
            errors.append(f"{where}: 'name' or 'resource_id' is required")
        for key in ("reason", "owner"):
            if not str(item.get(key) or "").strip():
                errors.append(f"{where}: '{key}' is required")
        raw = item.get("expires")
        try:
            expires = raw if isinstance(raw, date) else date.fromisoformat(str(raw))
        except ValueError:
            errors.append(f"{where}: 'expires' must be an ISO date (YYYY-MM-DD)")
            continue
        out.append(Suppression(str(item.get("reason", "")).strip(), str(item.get("owner", "")).strip(),
                               expires, str(name) if name else None, str(rid) if rid else None))
    if errors:
        raise ConfigError(errors)
    return tuple(out)


def load_suppressions(path: str | Path) -> tuple[Suppression, ...]:
    """A missing file simply means no suppressions."""
    p = Path(path)
    return parse_suppressions(_load_yaml(p)) if p.exists() else ()
