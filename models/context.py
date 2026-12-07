"""Unified namespace context produced by the correlator."""
from __future__ import annotations

from dataclasses import dataclass

from models.cost import NamespaceCost
from models.metrics import NamespaceMetrics
from models.namespace import Namespace
from models.signals import NamespaceSignals


@dataclass(frozen=True)
class NamespaceContext:
    namespace: Namespace
    metrics: NamespaceMetrics | None      # None => metric collection failed entirely
    metrics_error: str | None
    cost: NamespaceCost
    signals: NamespaceSignals | None = None
