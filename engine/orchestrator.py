"""Central orchestrator: auth, locking, crawlers, persistence, history, reports, scan summary."""
from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime
from typing import Any, Callable

from collectors.arm_client import ARM, ArmClient
from config.loader import Policies, Settings
from core.crawler import CrawlContext, Crawler, CrawlResult
from engine.eventhub_crawler import EventHubCrawler
from models.scan import ScanRecord
from reporting.report_builder import build_report_data, write_reports
from storage.file_store import FileStore
from storage.history import reconcile
from storage.lock import ScanLock
from utils.retry import RetryPolicy
from utils.serialization import to_jsonable
from utils.time_utils import utcnow

log = logging.getLogger("reaper.orchestrator")
TOOL_VERSION = "0.1.0"

# Register additional resource crawlers here; the orchestrator itself never changes.
CRAWLER_REGISTRY: dict[str, Callable[[Settings, Policies], Crawler]] = {
    "eventhubs": lambda s, p: EventHubCrawler(),
}


def _enabled_crawlers(settings: Settings, policies: Policies) -> list[Crawler]:
    enabled = {"eventhubs": settings.event_hubs_enabled}
    return [factory(settings, policies) for name, factory in CRAWLER_REGISTRY.items() if enabled.get(name)]


def make_client(settings: Settings) -> ArmClient:
    """One credential instance, shared by every Azure call."""
    from auth.azure_auth import build_credential
    credential = build_credential(settings)
    log.info("credential initialised", extra={"event": "auth_succeeded", "mode": settings.authentication})
    return ArmClient(credential, RetryPolicy(settings.retry_max_attempts, settings.retry_base_delay),
                     timeout=settings.http_timeout)


class Orchestrator:
    def __init__(self, settings: Settings, policies: Policies, *, client: ArmClient | None = None,
                 store: FileStore | None = None, clock: Callable[[], datetime] = utcnow) -> None:
        self._s, self._p, self._client, self._clock = settings, policies, client, clock
        self._store = store or FileStore(settings.base_directory)

    def _make_client(self) -> ArmClient:
        return make_client(self._s)

    def run(self) -> ScanRecord:
        started = self._clock()
        scan = ScanRecord(scan_id=f"{started:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}", started_at=started,
                          subscription_id=self._s.subscription_id, mode=self._s.mode,
                          tool_version=TOOL_VERSION, lookback_days=self._s.lookback_days)
        date = f"{started:%Y-%m-%d}"
        t0 = time.monotonic()
        log.info("scan started", extra={"event": "scan_started", "scan_id": scan.scan_id})
        with ScanLock(self._store.base / ".reaper.lock"):
            try:
                client = self._client or self._make_client()
                info = client.get_json(f"{ARM}/subscriptions/{self._s.subscription_id}?api-version=2022-12-01")
                scan.subscription_name = info.get("displayName")
                log.info("subscription validated", extra={"event": "subscription_validated",
                         "state": info.get("state")})
                self._execute(scan, client, date)
            except Exception as exc:  # noqa: BLE001 - top-level boundary: recorded, then reported
                log.exception("scan failed")
                scan.status = "failed"
                scan.errors.append(f"{type(exc).__name__}: {exc}")
            finally:
                scan.finished_at = self._clock()
                scan.duration_s = round(time.monotonic() - t0, 2)
                self._store.write_json(f"scans/{date}.json", scan)
                log.info("scan completed", extra={"event": "scan_completed", "status": scan.status,
                         "duration_s": scan.duration_s})
        return scan

    def _execute(self, scan: ScanRecord, client: ArmClient, date: str) -> None:
        ctx = CrawlContext(client, self._s, self._p, scan.scan_id, scan.started_at)
        results: list[CrawlResult] = []
        for crawler in _enabled_crawlers(self._s, self._p):
            res = crawler.run(ctx)
            results.append(res)
            scan.collectors += res.collectors
            scan.errors += res.errors + [f"{c.name}: {e}" for c in res.collectors for e in c.errors]
        if not results:
            raise RuntimeError("no crawlers enabled")
        res = CrawlResult(
            crawler="+".join(r.crawler for r in results), inventory_ok=all(r.inventory_ok for r in results),
            collectors=[c for r in results for c in r.collectors], contexts=[c for r in results for c in r.contexts],
            rows=[x for r in results for x in r.rows], findings=[f for r in results for f in r.findings],
            states={k: v for r in results for k, v in r.states.items()},
            errors=[e for r in results for e in r.errors])

        inventory_ok = all(r.inventory_ok for r in results)
        prev, prev_date, note = self._store.previous_findings(date)
        findings, comparison = reconcile(
            res.findings, prev, inventory_ok=inventory_ok,
            inventory_keys={r["resource_id"].lower() for r in res.rows}, states=res.states,
            now=scan.started_at, baseline_date=prev_date, note=note)

        scan.counts = {"namespaces": len(res.rows), "event_hubs": sum(r["event_hubs"] for r in res.rows),
                       "findings_open": sum(1 for f in findings if f.status != "resolved"),
                       "resolved": len(comparison.resolved)}
        scan.status = "failed" if not inventory_ok else ("partial" if any(r.partial for r in results) else "completed")

        self._store.write_json(f"inventory/{date}.json", {
            "scan_id": scan.scan_id, "namespaces": [c.namespace for c in res.contexts],
            "metrics": {c.namespace.name: c.metrics for c in res.contexts},
            "cost": {c.namespace.name: c.cost for c in res.contexts}})
        self._store.write_json(f"findings/{date}.json", {
            "scan_id": scan.scan_id, "scan_status": scan.status, "findings": [f.to_dict() for f in findings]})

        details: dict[str, Any] = {}
        data = build_report_data(scan, res.rows, findings, comparison, details, self._s.lookback_days)
        scan.reports = write_reports(self._store, date, data, self._s.report_formats)
        for p in scan.reports:
            log.info("report generated", extra={"event": "report_generated", "path": p})
