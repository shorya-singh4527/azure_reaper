"""Dependency/protection signals for a namespace. Every check fails soft and is recorded.

Geo-DR, locks and private endpoints are standard ARM reads covered by the Reader role. The Activity
Log call is informational only (it never changes confidence), because IaC pipelines also generate writes.
"""
from __future__ import annotations

import logging
from datetime import datetime
from urllib.parse import quote, urlencode

from collectors.arm_client import ARM, ArmClient
from collectors.base_collector import BaseCollector
from models.namespace import Namespace
from models.signals import NamespaceSignals
from utils.time_utils import observation_window, parse_iso, to_iso

log = logging.getLogger("reaper.signals")
EH_API = "2024-01-01"
ACTIVITY_MAX_DAYS = 90  # Activity Log retention


class EventHubSignalsCollector(BaseCollector):
    name = "eventhub_signals"

    def __init__(self, client: ArmClient, subscription_id: str, window_days: int) -> None:
        self._client = client
        self._sub = subscription_id
        self._days = min(window_days, ACTIVITY_MAX_DAYS)

    def collect(self, ns: Namespace, now: datetime | None = None) -> NamespaceSignals:
        errors: list[str] = []

        partners: tuple[str, ...] | None
        try:
            configs = list(self._client.paged_get(f"{ARM}{ns.resource_id}/disasterRecoveryConfigs?api-version={EH_API}"))
            partners = tuple(str((c.get("properties") or {}).get("partnerNamespace") or c.get("name", "?"))
                             for c in configs)
        except Exception as exc:  # noqa: BLE001
            partners = None
            errors.append(f"Geo-DR check failed: {exc}")

        locks: tuple[str, ...] | None
        try:
            items = list(self._client.paged_get(
                f"{ARM}{ns.resource_id}/providers/Microsoft.Authorization/locks?api-version=2016-09-01"))
            locks = tuple(str((i.get("properties") or {}).get("level", "unknown")) for i in items)
        except Exception as exc:  # noqa: BLE001
            locks = None
            errors.append(f"lock check failed: {exc}")

        capture: tuple[str, ...] | None = None
        if ns.hubs_enumerated:
            capture = tuple(h.name for h in ns.event_hubs if h.capture_enabled)

        writes: int | None = None
        last: datetime | None = None
        try:
            start, end = observation_window(self._days, now)
            flt = (f"eventTimestamp ge '{to_iso(start)}' and eventTimestamp le '{to_iso(end)}' "
                   f"and resourceUri eq '{ns.resource_id}'")
            url = (f"{ARM}/subscriptions/{self._sub}/providers/Microsoft.Insights/eventtypes/management/values?"
                   + urlencode({"api-version": "2015-04-01", "$filter": flt}, quote_via=quote, safe="'/:"))
            writes = 0
            for ev in self._client.paged_get(url):
                op = str((ev.get("operationName") or {}).get("value", "")).lower()
                status = str((ev.get("status") or {}).get("value", "")).lower()
                if status == "succeeded" and op.endswith(("/write", "/action", "/delete")):
                    writes += 1
                    ts = parse_iso(ev.get("eventTimestamp"))
                    if ts and (last is None or ts > last):
                        last = ts
        except Exception as exc:  # noqa: BLE001
            writes, last = None, None
            errors.append(f"activity log check failed (informational): {exc}")

        sig = NamespaceSignals(ns.resource_id, partners, capture, ns.private_endpoint_connections,
                               locks, writes, last, self._days, tuple(errors))
        log.info("signals collected", extra={"event": "signals_collected", "namespace": ns.name,
                 "present": sig.present, "incomplete": sig.incomplete})
        return sig
