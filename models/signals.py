"""Dependency / protection signals. They inform confidence and recommendations, never activity."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class NamespaceSignals:
    resource_id: str
    geo_dr_partners: tuple[str, ...] | None      # None = could not be checked
    capture_hubs: tuple[str, ...] | None
    private_endpoint_count: int | None
    locks: tuple[str, ...] | None                # lock levels, e.g. ("CanNotDelete",)
    control_plane_writes: int | None             # successful write/action/delete events (informational)
    last_control_plane_write: datetime | None
    window_days: int = 0
    errors: tuple[str, ...] = ()

    @property
    def present(self) -> list[str]:
        out = []
        if self.geo_dr_partners:
            out.append("Geo-DR pairing with " + ", ".join(self.geo_dr_partners))
        if self.capture_hubs:
            out.append("Capture enabled on " + ", ".join(self.capture_hubs))
        if self.private_endpoint_count:
            out.append(f"{self.private_endpoint_count} private endpoint connection(s)")
        if self.locks:
            out.append("resource lock(s): " + ", ".join(self.locks))
        return out

    @property
    def incomplete(self) -> list[str]:
        checks = {"Geo-DR": self.geo_dr_partners, "Capture": self.capture_hubs,
                  "private endpoints": self.private_endpoint_count, "locks": self.locks}
        return [name for name, value in checks.items() if value is None]
