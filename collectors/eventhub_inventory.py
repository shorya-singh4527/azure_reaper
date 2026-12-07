"""Event Hubs inventory: Resource Graph discovery + ARM enumeration of child Event Hubs."""
from __future__ import annotations

import logging
from typing import Any

from collectors.arm_client import ARM, ArmClient
from collectors.base_collector import BaseCollector
from models.namespace import EventHub, Namespace
from utils.time_utils import parse_iso

log = logging.getLogger("reaper.inventory")
RG_URL = f"{ARM}/providers/Microsoft.ResourceGraph/resources?api-version=2021-03-01"
EH_API = "2024-01-01"
RG_QUERY = ("resources | where type =~ 'microsoft.eventhub/namespaces' "
            "| project id, name, resourceGroup, subscriptionId, location, sku, tags, properties")
PAGE_SIZE = 1000


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class EventHubInventoryCollector(BaseCollector):
    name = "eventhub_inventory"

    def __init__(self, client: ArmClient, subscription_id: str) -> None:
        self._client = client
        self._sub = subscription_id

    def discover_rows(self) -> list[dict[str, Any]]:
        """Resource Graph query with $skipToken pagination."""
        rows: list[dict[str, Any]] = []
        skip: str | None = None
        while True:
            options: dict[str, Any] = {"resultFormat": "objectArray", "$top": PAGE_SIZE}
            if skip:
                options["$skipToken"] = skip
            body = {"subscriptions": [self._sub], "query": RG_QUERY, "options": options}
            page = self._client.post_json(RG_URL, body)
            rows.extend(page.get("data", []))
            skip = page.get("$skipToken")
            if not skip:
                return rows

    def enumerate_hubs(self, ns_id: str) -> tuple[EventHub, ...]:
        url = f"{ARM}{ns_id}/eventhubs?api-version={EH_API}"
        hubs = []
        for item in self._client.paged_get(url):
            props = item.get("properties", {})
            rd = props.get("retentionDescription") or {}
            hours = _int(rd.get("retentionTimeInHours"))
            if hours is None and props.get("messageRetentionInDays") is not None:
                days = _int(props.get("messageRetentionInDays"))
                hours = days * 24 if days is not None else None
            policy = rd.get("cleanupPolicy")
            # captureDescription is omitted by ARM when Capture was never configured
            capture = bool((props.get("captureDescription") or {}).get("enabled"))
            hubs.append(EventHub(
                name=item.get("name", ""), resource_id=item.get("id", ""), namespace_id=ns_id,
                partition_count=_int(props.get("partitionCount")),
                retention=(f"{policy or 'Delete'}, {hours}h" if hours is not None else policy),
                retention_hours=hours, status=props.get("status"),
                capture_enabled=capture))
        return tuple(hubs)

    def build_namespace(self, row: dict[str, Any]) -> Namespace:
        ns_id = row["id"]
        props = row.get("properties") or {}
        sku = row.get("sku") or {}
        errors: list[str] = []
        if (not props.get("createdAt") or props.get("isAutoInflateEnabled") is None
                or "privateEndpointConnections" not in props):
            try:  # Resource Graph may omit fields; enrich from ARM
                arm = self._client.get_json(f"{ARM}{ns_id}?api-version={EH_API}")
                props = {**arm.get("properties", {}), **props}
                sku = sku or arm.get("sku", {})
            except Exception as exc:  # noqa: BLE001
                errors.append(f"namespace GET failed: {exc}")
        hubs: tuple[EventHub, ...] = ()
        enumerated = True
        try:
            hubs = self.enumerate_hubs(ns_id)
        except Exception as exc:  # noqa: BLE001
            enumerated = False
            errors.append(f"event hub enumeration failed: {exc}")
        pec = props.get("privateEndpointConnections")
        pe_count = None if pec is None else sum(
            1 for c in pec if str((((c.get("properties") or {}).get("privateLinkServiceConnectionState") or {})
                                   .get("status")) or "").lower() not in ("rejected", "disconnected"))
        return Namespace(
            name=row.get("name", ""), resource_id=ns_id,
            subscription_id=row.get("subscriptionId", self._sub),
            resource_group=row.get("resourceGroup", ""), location=row.get("location", ""),
            sku_name=sku.get("name"), sku_tier=sku.get("tier"), capacity=_int(sku.get("capacity")),
            auto_inflate=props.get("isAutoInflateEnabled"),
            max_throughput_units=_int(props.get("maximumThroughputUnits")),
            provisioning_state=props.get("provisioningState"),
            created_at=parse_iso(props.get("createdAt")),
            tags=dict(row.get("tags") or {}), event_hubs=hubs, hubs_enumerated=enumerated,
            inventory_errors=tuple(errors), private_endpoint_connections=pe_count)

    def collect(self) -> list[Namespace]:
        """Raises on Resource Graph failure (no inventory => nothing to analyse)."""
        namespaces = [self.build_namespace(r) for r in self.discover_rows()]
        for ns in namespaces:
            log.info("namespace discovered", extra={"event": "namespace_discovered",
                     "namespace": ns.name, "hubs": len(ns.event_hubs)})
        return namespaces
