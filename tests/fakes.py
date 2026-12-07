"""Test doubles: a fake ARM client routed by URL substring, and a fake credential."""
from __future__ import annotations

from typing import Any, Callable, Iterator


class FakeCredential:
    def get_token(self, scope: str):
        class T:
            token = "fake-token"
        return T()


class FakeArm:
    """routes: list of (method, url_substring, handler(url, body) -> dict | raises)."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, str, Callable[[str, Any], dict]]] = []
        self.calls: list[tuple[str, str]] = []

    def on(self, method: str, fragment: str, handler: Callable[[str, Any], dict] | dict) -> "FakeArm":
        fn = handler if callable(handler) else (lambda url, body, h=handler: h)
        self.routes.append((method, fragment, fn))
        return self

    def _dispatch(self, method: str, url: str, body: Any) -> dict:
        self.calls.append((method, url))
        for m, frag, fn in self.routes:
            if m == method and frag in url:
                return fn(url, body)
        raise AssertionError(f"unrouted {method} {url}")

    def get_json(self, url: str) -> dict:
        return self._dispatch("GET", url, None)

    def post_json(self, url: str, body: dict) -> dict:
        return self._dispatch("POST", url, body)

    def paged_get(self, url: str) -> Iterator[dict]:
        nxt: str | None = url
        while nxt:
            page = self._dispatch("GET", nxt, None)
            yield from page.get("value", [])
            nxt = page.get("nextLink")
