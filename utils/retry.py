"""Exponential backoff with jitter. Retries only exceptions flagged ``transient``."""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

T = TypeVar("T")
log = logging.getLogger("reaper.retry")


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay: float = 1.0
    max_delay: float = 60.0


def call_with_retry(
    fn: Callable[[], T],
    policy: RetryPolicy,
    *,
    operation: str = "call",
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[], float] = random.random,
) -> T:
    """Run ``fn``; retry when it raises an exception with ``transient == True``.

    Honors an optional ``retry_after`` (seconds) attribute on the exception.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - re-raised unless transient
            if not getattr(exc, "transient", False) or attempt >= policy.max_attempts:
                raise
            retry_after = getattr(exc, "retry_after", None)
            delay = retry_after if retry_after is not None else policy.base_delay * 2 ** (attempt - 1)
            delay = min(policy.max_delay, delay) + jitter() * 0.25
            log.warning(
                "transient failure, retrying",
                extra={"event": "retry", "operation": operation, "attempt": attempt,
                       "delay_s": round(delay, 2), "error": str(exc)},
            )
            sleep(delay)
