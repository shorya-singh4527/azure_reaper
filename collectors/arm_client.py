"""Minimal Azure Resource Manager REST client (stdlib HTTP + azure-identity tokens).

Why REST instead of per-service SDKs: the endpoints used (Resource Graph, ARM resource GET/LIST,
Monitor metrics, Cost Management query) have stable, documented contracts, and a single
transport gives one place for auth, retry, throttling and pagination. The transport is injectable
so every collector is unit-testable without Azure.
"""
from __future__ import annotations

import json
import logging
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Iterator

from utils.retry import RetryPolicy, call_with_retry

log = logging.getLogger("reaper.arm")
ARM = "https://management.azure.com"
SCOPE = "https://management.azure.com/.default"
TRANSIENT_STATUSES = {408, 429, 500, 502, 503, 504}


class ArmError(Exception):
    def __init__(self, message: str, status: int | None = None,
                 retry_after: float | None = None, transient: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.transient = transient


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


Transport = Callable[[str, str, dict[str, str], bytes | None], HttpResponse]


def make_urllib_transport(timeout: float) -> Transport:
    def send(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HttpResponse:
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - https ARM only
                return HttpResponse(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read())
        except urllib.error.HTTPError as exc:
            return HttpResponse(exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read())
        except (urllib.error.URLError, socket.timeout, ConnectionError) as exc:
            raise ArmError(f"network error: {exc}", transient=True) from exc
    return send


def _retry_after(headers: dict[str, str]) -> float | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


class ArmClient:
    def __init__(self, credential: Any, retry: RetryPolicy, transport: Transport | None = None,
                 timeout: float = 60.0) -> None:
        self._credential = credential
        self._retry = retry
        self._transport = transport or make_urllib_transport(timeout)

    def _once(self, method: str, url: str, body: dict | None) -> dict[str, Any]:
        token = self._credential.get_token(SCOPE).token  # never logged
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
                   "Content-Type": "application/json"}
        payload = json.dumps(body).encode() if body is not None else None
        resp = self._transport(method, url, headers, payload)
        if 200 <= resp.status < 300:
            return json.loads(resp.body.decode() or "{}")
        detail = resp.body.decode(errors="replace")[:500]
        raise ArmError(f"{method} {url.split('?')[0]} -> HTTP {resp.status}: {detail}",
                       status=resp.status, retry_after=_retry_after(resp.headers),
                       transient=resp.status in TRANSIENT_STATUSES)

    def request_json(self, method: str, url: str, body: dict | None = None) -> dict[str, Any]:
        return call_with_retry(lambda: self._once(method, url, body), self._retry,
                               operation=f"{method} {url.split('?')[0]}")

    def get_json(self, url: str) -> dict[str, Any]:
        return self.request_json("GET", url)

    def post_json(self, url: str, body: dict) -> dict[str, Any]:
        return self.request_json("POST", url, body)

    def paged_get(self, url: str) -> Iterator[dict[str, Any]]:
        """Yield items across ARM ``nextLink`` pages."""
        next_url: str | None = url
        while next_url:
            page = self.get_json(next_url)
            yield from page.get("value", [])
            next_url = page.get("nextLink")
