"""Common collector plumbing."""
from __future__ import annotations

import time
from abc import ABC
from typing import Callable, TypeVar

from models.scan import CollectorStatus

T = TypeVar("T")


class BaseCollector(ABC):
    name: str = "collector"

    def timed(self, fn: Callable[[], T]) -> tuple[T | None, CollectorStatus]:
        """Run ``fn``; capture failure into a CollectorStatus instead of raising."""
        start = time.monotonic()
        status = CollectorStatus(name=self.name, status="success")
        result: T | None = None
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001 - recorded, never silent
            status.status = "failed"
            status.errors.append(f"{type(exc).__name__}: {exc}")
        status.duration_s = round(time.monotonic() - start, 3)
        return result, status
