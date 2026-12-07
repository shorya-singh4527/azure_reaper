"""Exclusion and ownership rules driven by config/policies.yaml."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fnmatch import fnmatch

from config.loader import Policies, Suppression
from models.namespace import Namespace


@dataclass(frozen=True)
class PolicyDecision:
    excluded: bool
    reason: str | None = None


class PolicyEngine:
    def __init__(self, policies: Policies) -> None:
        self._p = policies

    def evaluate(self, ns: Namespace) -> PolicyDecision:
        tags = {k.lower(): str(v).lower() for k, v in ns.tags.items()}
        for key, value in self._p.exclude_tags.items():
            if tags.get(key) == value:
                return PolicyDecision(True, f"tag {key}={value}")
        for pattern in self._p.exclude_name_patterns:
            if fnmatch(ns.name.lower(), pattern.lower()):
                return PolicyDecision(True, f"name matches '{pattern}'")
        if ns.resource_group.lower() in self._p.exclude_resource_groups:
            return PolicyDecision(True, f"resource group '{ns.resource_group}' excluded")
        return PolicyDecision(False)

    def owner_of(self, ns: Namespace) -> str | None:
        tags = {k.lower(): v for k, v in ns.tags.items()}
        for key in self._p.owner_tag_keys:
            if tags.get(key):
                return str(tags[key])
        return None

    def suppression_for(self, ns: Namespace, today: date) -> tuple[Suppression | None, Suppression | None]:
        """Returns (active suppression, most recent expired suppression)."""
        active, expired = None, None
        for s in self._p.suppressions:
            if not s.matches(ns.name, ns.resource_id):
                continue
            if s.expires >= today:
                active = s if active is None or s.expires > active.expires else active
            elif expired is None or s.expires > expired.expires:
                expired = s
        return active, expired
