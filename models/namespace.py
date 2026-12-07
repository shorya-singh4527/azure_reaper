"""Inventory models. Namespace-level and Event Hub-level data are kept strictly separate."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class EventHub:
    """A single Event Hub (entity) inside a namespace. Carries NO namespace-level SKU or cost."""
    name: str
    resource_id: str
    namespace_id: str
    partition_count: int | None = None
    retention: str | None = None
    retention_hours: int | None = None
    status: str | None = None
    capture_enabled: bool | None = None


@dataclass(frozen=True)
class Namespace:
    name: str
    resource_id: str
    subscription_id: str
    resource_group: str
    location: str
    sku_name: str | None
    sku_tier: str | None
    capacity: int | None
    auto_inflate: bool | None
    max_throughput_units: int | None
    provisioning_state: str | None
    created_at: datetime | None
    tags: dict[str, str] = field(default_factory=dict)
    event_hubs: tuple[EventHub, ...] = ()
    hubs_enumerated: bool = True
    inventory_errors: tuple[str, ...] = ()
    private_endpoint_connections: int | None = None  # active (non-rejected); None = unknown

    @property
    def key(self) -> str:
        """Canonical correlation key (ARM IDs are case-insensitive)."""
        return self.resource_id.lower()
