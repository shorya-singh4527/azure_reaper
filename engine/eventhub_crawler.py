"""Event Hubs crawler: collect -> correlate -> detect -> assess -> aggregate (steps 5-15)."""
from __future__ import annotations

import logging
from typing import Any

from collectors.eventhub_cost import EventHubCostCollector
from collectors.eventhub_inventory import EventHubInventoryCollector
from collectors.eventhub_signals import EventHubSignalsCollector
from collectors.eventhub_metrics import EventHubMetricsCollector
from core.crawler import CrawlContext, CrawlResult
from engine.age_detector import assess_age
from engine.confidence_engine import ConfidenceConfig, evaluate_confidence
from engine.correlator import correlate
from engine.finding_aggregator import build_finding, dedupe
from engine.idle_detector import IdleDetectorConfig, detect_idle
from engine.recommendation_engine import recommend
from models.cost import NamespaceCost
from models.metrics import NamespaceMetrics
from models.scan import CollectorStatus
from policies.policy_engine import PolicyEngine
from utils.time_utils import to_iso

log = logging.getLogger("reaper.eventhub")


class EventHubCrawler:
    name = "eventhubs"

    def run(self, ctx: CrawlContext) -> CrawlResult:
        s = ctx.settings
        result = CrawlResult(crawler=self.name)

        inv = EventHubInventoryCollector(ctx.client, s.subscription_id)
        namespaces, inv_status = inv.timed(inv.collect)
        inv_status.items = len(namespaces or [])
        if namespaces is not None and any(n.inventory_errors for n in namespaces):
            inv_status.status = "partial"
            inv_status.errors += [f"{n.name}: {e}" for n in namespaces for e in n.inventory_errors]
        result.collectors.append(inv_status)
        if namespaces is None:
            result.errors.append("inventory collection failed; no analysis performed")
            return result
        result.inventory_ok = True

        mc = EventHubMetricsCollector(ctx.client, s.lookback_days)
        metrics: dict[str, NamespaceMetrics] = {}
        metric_errors: dict[str, str] = {}
        m_status = CollectorStatus(name=mc.name, status="success")
        for ns in namespaces:
            nm, st = mc.timed(lambda ns=ns: mc.collect_namespace(ns, ctx.now))
            m_status.duration_s += st.duration_s
            if nm is None:
                metric_errors[ns.key] = "; ".join(st.errors)
                m_status.errors.append(f"{ns.name}: {metric_errors[ns.key]}")
            else:
                metrics[ns.key] = nm
                m_status.errors += [f"{ns.name}: {e}" for e in nm.errors]
                if not nm.complete:
                    m_status.errors.append(f"{ns.name}: metrics incomplete")
        m_status.items = len(metrics)
        if m_status.errors:
            m_status.status = "failed" if not metrics and namespaces else "partial"
        result.collectors.append(m_status)

        costs: dict[str, NamespaceCost] | None = None
        cost_error: str | None = None
        if s.cost_enabled:
            cc = EventHubCostCollector(ctx.client, s.subscription_id, s.cost_type, s.cost_history_days)
            costs, c_status = cc.timed(lambda: cc.collect(ctx.now))
            c_status.items = len(costs or {})
            if costs is None:
                cost_error = "; ".join(c_status.errors)  # cost failure never blocks analysis
            result.collectors.append(c_status)
        else:
            cost_error = "cost collection disabled in settings"
            result.collectors.append(CollectorStatus("eventhub_cost", "skipped"))

        sc = EventHubSignalsCollector(ctx.client, s.subscription_id, s.lookback_days)
        signals = {}
        sg_status = CollectorStatus(name=sc.name, status="success")
        for ns in namespaces:
            sg, st = sc.timed(lambda ns=ns: sc.collect(ns, ctx.now))
            sg_status.duration_s += st.duration_s
            if sg is None:
                sg_status.errors += [f"{ns.name}: {e}" for e in st.errors]
                continue
            signals[ns.key] = sg
            sg_status.errors += [f"{ns.name}: {e}" for e in sg.errors if "informational" not in e]
            if sg.incomplete:
                sg_status.errors.append(f"{ns.name}: dependency checks incomplete: {', '.join(sg.incomplete)}")
        sg_status.items = len(signals)
        if sg_status.errors:
            sg_status.status = "partial"
        result.collectors.append(sg_status)

        contexts = correlate(namespaces, metrics, metric_errors, costs, cost_error, s.cost_type, signals)
        result.contexts = contexts
        pol = PolicyEngine(ctx.policies)
        idle_cfg = IdleDetectorConfig(ctx.policies.required_metrics, ctx.policies.no_data_counts_as_zero,
                                      ctx.policies.connection_activity_threshold)
        conf_cfg = ConfidenceConfig(ctx.policies.min_confidence_window_days)

        findings = []
        for c in contexts:
            ns = c.namespace
            decision = pol.evaluate(ns)
            age = assess_age(ns, s.minimum_age_days, ctx.now)
            row: dict[str, Any] = {
                "name": ns.name, "resource_id": ns.resource_id, "resource_group": ns.resource_group,
                "sku": ns.sku_name, "created_at": to_iso(ns.created_at) if ns.created_at else None,
                "age_days": age.age_days, "event_hubs": len(ns.event_hubs),
                "state": "excluded" if decision.excluded else "unknown",
                "exclusion_reason": decision.reason, "suppressed": False,
            }
            if not decision.excluded:
                activity = detect_idle(c, idle_cfg)
                row["state"] = activity.state.value
                owner = pol.owner_of(ns)
                conf = evaluate_confidence(c, activity, age, owner, conf_cfg)
                recs = recommend(c, activity, age, conf, owner)
                f = build_finding(c, activity, age, conf, recs, owner, ctx.scan_id, ctx.now)
                if f:
                    active, expired = pol.suppression_for(ns, ctx.now.date())
                    if active:
                        f.status = "suppressed"
                        f.note = f"Suppressed until {active.expires} by {active.owner}: {active.reason}"
                        row["suppressed"] = True
                    elif expired:
                        f.note = (f"Suppression expired on {expired.expires} (was: {expired.reason}); "
                                  "needs re-review")
                    findings.append(f)
                    log.info("finding generated", extra={"event": "finding_generated",
                             "namespace": ns.name, "type": f.finding_type, "confidence": f.confidence})
            result.states[ns.key] = row["state"]
            result.rows.append(row)
        result.findings = dedupe(findings)
        return result
