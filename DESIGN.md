# Azure Reaper — System Design

Idle resource detection for Azure, starting with Event Hubs · Version 0.1 · 6 December 2026

Status: v0.1 implementation is present; Azure API validation against the Dev subscription remains the next step. Audience: executives, engineering managers and technical leads.

## 1. Executive summary

Azure Reaper is a read-only, scheduled tool that finds Azure resources that are provisioned and billed but not being used. Version 0.1 targets one resource type, Event Hubs namespaces, in one Dev subscription.

**Why we are building it.** A Standard Event Hubs namespace created in 2021 sat unused in Dev for years and accumulated about $700 in spend. It was found by chance during an unrelated investigation. Reaper turns that manual discovery into a weekly, repeatable, explainable report.

**What it does each week.**

- Discovers every Event Hubs namespace and its Event Hubs.
- Reads 90 days of usage metrics from Azure Monitor.
- Reads cost from Azure Cost Management.
- Checks for signs that something depends on the namespace (disaster-recovery pairing, Capture, private endpoints, resource locks).
- Produces one finding per suspect namespace, with the reasons, a confidence level and recommended next steps.
- Compares with the previous week and writes an HTML report, a CSV and a short text summary.

**What it deliberately does not do.** It never deletes, modifies or approves anything. A finding is a prompt for a conversation with the owning team, not a decision.

**Where we are.** The v0.1 implementation is in place, and the repository contains an offline test suite. The tool has not yet been run against the real Dev subscription. The first step is a one-namespace diagnostic (the probe) on the known 2021 namespace.

**Decisions we need from this group** are listed in section 14.

## 2. Problem, goals and non-goals

### Problem

Cloud resources are easy to create and easy to forget. Cost reports show what we spend, not whether anything uses what we pay for. Finding idle resources today depends on someone noticing.

### Goals

- Find Event Hubs namespaces with no meaningful activity over a long observation window.
- Attribute cost correctly at namespace level, and never invent a number when data is missing.
- Explain every finding so an owner can verify or reject it quickly.
- Run unattended weekly on infrastructure we already have, with no new Azure resources.
- Be small and reliable first, and structured so that other resource types can be added without rewriting the core.

### Non-goals for v0.1

Automated deletion or remediation, dashboards, databases, Azure Functions, Kubernetes, AI-based recommendations, multi-subscription orchestration, and Log Analytics ingestion optimisation.

### Design principles

1. **Read-only, always.** Reaper only reads. Any future action is a separate design with separate approval.
2. **Missing data is never zero.** Zero, no data, unsupported and failed are four different states.
3. **The namespace is the financial unit.** Throughput units are billed per namespace, so cost is never split across child Event Hubs.
4. **Every finding is explainable.** Reasons, confidence factors and recommendations are part of the output.
5. **A failed scan never erases history.** Findings are resolved only on positive evidence.
6. **Small first.** One resource type, local files, one VM.

## 3. Scope and constraints

| Parameter | Decision |
| --- | --- |
| Runtime | Existing Linux VM, Python 3.10+ |
| Authentication | Azure CLI credential from the current `az login` session by default; Managed Identity is an explicit option |
| Subscription scope | One Dev subscription |
| Scheduling | Existing scheduler or Linux cron, weekly |
| Storage | Local filesystem, JSON files |
| Output | HTML report, CSV, plain-text summary |
| Mode | Report only |

## 4. Architecture

The architecture diagram shows the boundary between Azure reads and local processing. Collectors are the only code that calls Azure. Detection and reporting operate on typed records, so they can be exercised without Azure.

```mermaid
flowchart LR
  subgraph Azure[Azure - read only]
    RG[Resource Graph and Event Hubs]
    MON[Azure Monitor]
    COST[Cost Management]
    SIG[ARM dependency signals]
  end

  subgraph Reaper[Reaper]
    COL[Collectors]
    JOIN[Join by namespace ID]
    DECIDE[Detect and explain]
    HISTORY[Compare with prior scan]
  end

  REPORT[HTML, CSV and summary]
  RG --> COL
  MON --> COL
  COST --> COL
  SIG --> COL
  COL --> JOIN --> DECIDE --> HISTORY --> REPORT
```

Only the collectors call Azure. After collection, Reaper joins typed results by namespace ID and applies local rules.

| Layer | Responsibility | Main modules |
| --- | --- | --- |
| Collection | Call Azure, return typed objects, never raw responses | Inventory, Metrics, Cost and Signals collectors, shared ARM client |
| Processing | Join inventory, metrics, cost and signals by Azure resource ID | Correlator |
| Detection | Decide activity state and assess age | Idle detector, Age detector |
| Intelligence | Combine, score and explain | Policy engine, Confidence engine, Recommendation engine, Finding aggregator |
| Persistence | Save snapshots, compare history, protect against double runs | File store, History, Scan lock |
| Reporting | Produce human-readable output | HTML, CSV and summary writers |
| Operations | Keep the system observable and resilient | JSON logging, retry with backoff, scan tracking |

### Azure data sources

| Source | Used for | Role required |
| --- | --- | --- |
| Azure Resource Graph | Discover namespaces across the subscription | Reader |
| Event Hubs management API | Child Event Hubs, namespace properties, Geo-DR, Capture | Reader |
| Azure Monitor Metrics API | Messages, bytes, connections, retained size | Monitoring Reader |
| Azure Cost Management Query API | Namespace cost | Cost Management Reader |
| Authorization locks and Activity Log | Protection and change signals | Reader |

### Extensibility

A resource type is a crawler that implements one small interface (run a scan, return rows, findings and collector statuses). Crawlers are registered in one table in the orchestrator, which merges their results. Service Bus, managed disks or public IPs would each be a new crawler, with no change to the orchestrator, storage or reporting.

## 5. How a scan runs

The scan flow is:

```mermaid
flowchart TD
  START[Weekly scheduler] --> CONFIG[Validate configuration]
  CONFIG --> LOCK[Acquire scan lock]
  LOCK --> AUTH[Create credential from az login]
  AUTH --> SUB[Confirm subscription access]
  SUB --> INV[Discover namespaces]
  INV --> COLLECT[Collect metrics, cost and dependency signals]
  COLLECT --> ASSESS[Join evidence and assess each namespace]
  ASSESS --> COMPARE[Compare with prior findings]
  COMPARE --> SAVE[Save snapshots and reports]
  SAVE --> STATUS[Return scan status to scheduler]
```

The flow has three visible phases: collect evidence, assess it, then save and report. Azure calls happen during discovery and collection; later steps work from collected records.

1. Cron starts the program. It validates configuration and fails fast on any problem, listing all of them.
2. It takes an exclusive lock so two scans can never overlap, generates a scan ID and authenticates once using the Azure CLI credential (`az login`), by default.
3. It confirms access to the subscription.
4. The Event Hubs crawler collects inventory, then metrics and dependency signals per namespace, then cost once for the whole subscription.
5. It correlates the data, runs detection, and builds findings with confidence and recommendations.
6. It compares with the previous week's findings, saves JSON snapshots and writes the reports.
7. It records per-collector success or failure and exits with a status code that a scheduler can alert on.

Collectors fail independently. If cost collection fails, inventory and activity analysis still complete and the scan is reported as partial. If metrics fail for one namespace, that namespace is marked unknown and the others are unaffected.

## 6. Detection and decision logic

The activity decision is intentionally simple and explainable:

```mermaid
flowchart TD
  START[Required metrics for lookback window] --> POS{Any positive activity?}
  POS -->|Yes| ACTIVE[Active]
  POS -->|No| COMPLETE{All required metrics have data?}
  COMPLETE -->|Yes, all zero| IDLE[Potentially idle]
  COMPLETE -->|No| UNKNOWN[Unknown]
  IDLE --> REVIEW[Owner reviews evidence and dependencies]
  UNKNOWN --> REVIEW
```

Only a complete, all-zero reading produces a potentially idle verdict. A finding then goes to owner review; the verdict never triggers a resource change.

### Activity state (per namespace)

| State | Rule |
| --- | --- |
| ACTIVE | Any positive reading in messages, bytes or connections. Positive evidence wins even if other metrics are missing. |
| POTENTIALLY\_IDLE | Every required metric returned data and every value is zero. |
| UNKNOWN | A required metric is missing, unsupported or failed. Never treated as idle. |

The default window is 90 days, the most Azure Monitor keeps (93), so quarterly workloads are not missed.

### Age

A namespace older than 90 days (configurable) is considered old. Age only changes confidence and recommendations. It never marks a namespace as unused on its own.

### Confidence

Confidence expresses how sure we are that the namespace is inactive. It is not a measure of whether deletion is safe, and it never approves anything.

The model starts at HIGH and counts penalties:

- Retained data present, or retained size unknown.
- Namespace younger than the age threshold, or age unknown.
- Non-Standard SKU (semantics not validated).
- Zero derived from 'no data' rather than real zeros.
- Possible dependencies or protection found, or the dependency checks could not run. This is one combined penalty, so several signals do not stack.

No penalties gives HIGH, one gives MEDIUM, two or more gives LOW, and a window shorter than 30 days is LOW. Unknown activity gives UNKNOWN. Every result lists its positive and negative factors in the report.

### Dependency signals

Geo-DR pairing, Capture, private endpoint connections and resource locks are signs that someone deliberately set the namespace up or depends on it. They do not change the activity result. Activity Log write counts are shown for information only, because infrastructure-as-code pipelines also produce writes.

### Recommendations

Structured actions, in priority order: validate ownership, check intermittent workloads, review retained data, review dependencies (for example, verify the DR role before touching either namespace), review throughput-unit allocation, validate cost. Consider decommissioning appears only for high-confidence, old namespaces with no dependency signals, and always after explicit owner approval.

### Suppressions

Owners can acknowledge an intentionally idle namespace in a configuration file with a reason, an owner and an expiry date. The finding stays visible in its own section and is excluded from savings totals. When the suppression expires, the finding returns to review automatically.

## 7. Cost model

Cost is read from Cost Management with one query per window, grouped by resource ID. The report keeps four different figures apart, so historical spend is never presented as a saving.

| Figure | Meaning | v0.1 |
| --- | --- | --- |
| Historical expenditure | What was already spent, over up to 360 days | Reported |
| Current monthly expenditure | Trailing 30 days, the current run-rate | Reported |
| Potential future savings | Projection of the monthly figure, only if owners confirm and decommission | Reported, labelled as a projection |
| Verified realised savings | Spend that actually stopped after a decommission | Not measured |

When no cost row exists the cost is shown as no data, and when the query fails as unavailable. Neither is shown as zero and neither blocks analysis. Cost data can lag by 24 to 48 hours.

## 8. Data and history

All state is stored as JSON files under a configurable directory, one file per scan date:

- Inventory snapshot (namespaces, metrics, cost).
- Findings.
- Scan metadata (status, durations, per-collector results and errors).
- Report archive (HTML, CSV, summary).

Files are written atomically (temp file, flush, rename), with owner-only permissions. A corrupted snapshot is quarantined and the next older baseline is used.

Finding identity is a stable hash of the resource ID and finding type, so the same namespace produces the same finding every week and first-detected dates are preserved.

### How findings change over time

The finding lifecycle follows one key rule: a previous finding is resolved only if the inventory succeeded and the namespace is either gone or positively observed as active. If the scan was incomplete, or the namespace is now unknown, the finding is carried forward and clearly marked. A bad week can never silently close a real finding.

```mermaid
stateDiagram-v2
  [*] --> New: first detected
  New --> Persistent: still potentially idle
  Persistent --> Persistent: remains potentially idle
  New --> Resolved: active, gone or excluded
  Persistent --> Resolved: active, gone or excluded
  New --> Carried: scan cannot confirm
  Persistent --> Carried: scan cannot confirm
  Carried --> Persistent: evidence confirms idle
  Carried --> Resolved: active, gone or excluded
```

A scan that cannot confirm a resolution leaves the finding open and marked as carried forward.

The weekly comparison reports new, persistent, resolved and carried-forward findings, plus changes in cost and activity.

## 9. Security

- **Least privilege.** Three read-only roles on the Dev subscription: Reader, Monitoring Reader, Cost Management Reader. No Contributor or Owner.
- **Read-only by construction.** The program issues only GET requests plus two read-only POST queries (Resource Graph and Cost Management). An automated test asserts this.
- **No secrets in the app.** The default uses the signed-in Azure CLI session after `az login`; no client secret is configured or logged. One credential instance is shared across all calls. Managed Identity remains available as an explicit mode for a future host deployment.
- **Protected output.** Inventory is sensitive, so files are owner-only and path traversal is blocked.
- **Safe reports.** HTML output is escaped and CSV cells are protected against spreadsheet formula injection.

## 10. Reliability and failure behaviour

| Failure | Behaviour |
| --- | --- |
| Resource Graph fails | Scan fails, no findings change, previous findings carried forward |
| Cost Management fails or is throttled | Cost shown as unavailable, analysis continues, scan is partial |
| Metrics fail for one namespace | That namespace is unknown, never idle, others unaffected |
| Metric returns no data | Unknown by default, or assumed zero with lower confidence if policy allows |
| Dependency check fails | Confidence lowered, noted in the report |
| Throttling or 5xx errors | Exponential backoff with jitter, honouring Retry-After |
| Second scan started while one runs | Refused with a distinct exit code |
| Corrupt previous snapshot | Quarantined, older baseline used, warning shown |

Exit codes: 0 completed, 2 partial, 1 failed, 3 already running. Logs are structured JSON lines, ready for the existing monitoring platform.

## 11. Testing and quality

- The repository includes unit and offline integration tests, plus an opt-in real-subscription smoke test that makes read-only calls. Run status must be confirmed in the target environment before presenting test results.
- Unit tests cover idle, active, missing and partial metrics, age, cost enrichment, aggregation, confidence, history, storage, retry, reports and configuration validation.
- A full end-to-end run through the real orchestrator against a simulated Azure covers the known scenarios, including cost failure, metric failure, a Resource Graph outage across weeks, and a namespace becoming active.
- **Honest limit:** the Azure calls themselves have only been exercised against simulated responses. Static analysis (ruff, mypy) has not been run yet.

## 12. Operations

The step-by-step runbook is in the README. In short: install in a virtual environment, grant the three roles, set the subscription ID, run the one-namespace probe, run a first scan, review the report, then schedule weekly with cron.

The probe command shows, for one namespace, what Azure returns, how each metric is classified, the dependency checks, the cost row, and hints on what to change. It saves the raw responses for review.

## 13. Risks, limitations and trade-offs

### Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Azure API behaviour differs from what we built against | Wrong or empty results | Probe on the known namespace before any scan; contract list in the README |
| Idle namespaces return empty metric series | Known idle resource shows as unknown | Policy switch to treat no-data as zero, with lower confidence |
| False positives (DR, seasonal, rarely used integrations) | Wasted owner time, or loss of trust | 90-day window, dependency signals, confidence factors, suppressions, human review |
| Cost attribution limits | Partial or lagging figures | Namespace-level only, clear labelling, no invented values |
| Historical cost limited to about a year | Cannot reproduce spend since 2021 | Documented; Cost Management exports would be needed |
| Single VM and local files | No high availability | Acceptable for a weekly report; back up the data directory |
| Reports go unread | No savings realised | Delivery to Teams or email is the next increment |
| Scope creep into deletion | Risk of removing live resources | Out of scope; needs its own design and approval |

### Key design trade-offs

| Decision | Chosen | Alternative | Why |
| --- | --- | --- | --- |
| Azure access | One REST client using `az login` credentials by default | Per-service Azure SDKs | Stable documented contracts, one place for retry and paging, fully testable offline. Managed Identity can be selected explicitly; switching to SDKs later only touches the collectors. |
| Storage | Local JSON files | Database | Weekly volume is tiny, and no new infrastructure is needed. |
| Hosting | Existing VM and cron | Azure Functions | Constraint: no new Azure resources. |
| Unit of finding | Namespace | Individual Event Hub | Billing is per namespace. Hub-level activity is shown as supporting detail only. |
| Window | 90 days | 30 days | Catches quarterly workloads, within the 93-day metrics retention. |
| Acknowledging idle resources | Time-boxed suppression | Permanent exclusion tag | Exceptions expire and get re-reviewed. |
| Action | Report only | Auto-remediation | Inactivity is a signal, not proof of abandonment. |

## 14. Rollout plan and decisions needed

### Rollout

| Phase | What happens | Exit criterion |
| --- | --- | --- |
| 0. Validate | Grant roles, run the probe on the known 2021 namespace, fix any API contract gaps | The namespace appears as potentially idle with age, configuration and cost |
| 1. Shadow | Run weekly for about four weeks, review each finding with owners, tune policies | Owners agree findings are accurate and understandable |
| 2. Act | Owners decommission confirmed idle resources through the normal change process; track realised savings manually | First verified savings recorded |
| 3. Extend | More subscriptions, report delivery to Teams or email, next resource types (Service Bus is the closest) | Agreed after phase 2 review |

### Proposed success measures (to agree)

- Reaper finds the known 2021 namespace in the first validated scan.
- Scans complete (not partial or failed) in nearly every weekly run.
- Every finding is reviewed by an owner within an agreed time.
- Realised savings are recorded for decommissioned resources.

### Decisions needed

1. Approve the three read-only role assignments for the Dev subscription.
2. Name an operational owner for Reaper and the VM it runs on.
3. Agree how quickly resource owners must respond to a finding.
4. Choose where reports are delivered (Teams, email or shared location).
5. Confirm that any deletion remains a manual, owner-approved action, and whether a future automated path should be considered at all.
6. Agree whether to extend to additional subscriptions after phase 1.

## 15. Component-by-component walkthrough

This section is a presentation companion to the architecture overview. It explains the concrete modules, their inputs and outputs, and the reason each boundary exists.

### Runtime path

1. `main.py` parses command-line options. A normal invocation performs a scan; `--probe <namespace>` performs a focused diagnostic instead. It loads settings, policies and suppressions before contacting Azure, and translates the result into an exit code for cron or another scheduler.
2. `config/loader.py` turns YAML into validated `Settings`, `Policies` and `Suppression` objects. This catches placeholder subscription IDs and invalid windows before a scan can produce misleading output.
3. `auth/azure_auth.py` creates one Azure credential. The default is the active Azure CLI session (`az login`); `managed_identity` is available when explicitly selected for a host deployment. The same token credential is reused by the scan's ARM client.
4. `engine/orchestrator.py` owns the scan lifecycle: scan ID, lock, subscription access check, crawler registry, collector statuses, history reconciliation, snapshots, reports and final status. It does not contain Event Hubs-specific detection rules.
5. `engine/eventhub_crawler.py` implements the Event Hubs workflow. It runs inventory first, then metrics, cost and signals; correlates the results; evaluates exclusions; and generates findings for review.
6. `reporting/` formats the resulting data for people and spreadsheets. `storage/` preserves the evidence and comparison baseline for the next run.

### File-level interaction map

This diagram answers “which file calls which?” Solid arrows show the main scan path; the feedback arrow is the prior finding snapshot used during reconciliation.

```mermaid
flowchart TD
  MAIN[main.py] --> CFG[config/loader.py]
  MAIN --> ORCH[engine/orchestrator.py]
  ORCH --> AUTH[auth/azure_auth.py]
  ORCH --> LOCK[storage/lock.py]
  ORCH --> CRAWL[engine/eventhub_crawler.py]
  CRAWL --> COLLECT[collectors/eventhub_*]
  COLLECT --> ARM[collectors/arm_client.py]
  ARM --> AZURE[Azure REST APIs]
  COLLECT --> MODELS[models/*.py]
  CRAWL --> CORR[engine/correlator.py]
  CORR --> DETECT[engine/*detector.py]
  DETECT --> POLICY[policies/policy_engine.py]
  DETECT --> INTEL[engine/confidence_engine.py and recommendation_engine.py]
  INTEL --> FIND[engine/finding_aggregator.py]
  FIND --> HISTORY[storage/history.py]
  HISTORY --> ORCH
  ORCH --> STORE[storage/file_store.py]
  STORE --> REPORT[reporting/report_builder.py]
  REPORT --> OUT[reporting/html_report.py and csv_report.py]
```

In words: `main.py` loads configuration and starts the orchestrator. The orchestrator creates auth and locking, then invokes the Event Hubs crawler. Collectors call Azure through the shared ARM client and return typed model data. The crawler correlates and assesses that data, builds findings, and the orchestrator reconciles history, stores snapshots, and writes reports.

### Collection boundary

`collectors/arm_client.py` is the shared HTTP boundary. It obtains bearer tokens, makes REST calls, follows paged responses and delegates transient retry behavior to `utils/retry.py`. The inventory collector uses Resource Graph because it can enumerate a subscription efficiently; it uses Event Hubs management endpoints to enrich namespace properties and enumerate child hubs. The metrics collector discovers metric definitions at runtime so unsupported metrics are distinguishable from zero readings. The cost collector groups Cost Management rows by resource ID, preserving namespace billing attribution. The signals collector reads dependency and protection indicators. Collectors return typed records plus status/errors, allowing one collector's partial failure to be reported without throwing away unrelated data.

`models/namespace.py`, `models/metrics.py`, `models/cost.py`, and `models/signals.py` are the collection contracts. `None`, empty tuples and explicit metric status values carry meaning: for example, a failed dependency query is not equivalent to a successful query that found no dependency.

### Assessment boundary

`engine/correlator.py` joins all collected facts using lower-case ARM IDs, which Azure treats case-insensitively. It creates `NamespaceContext` objects so the business rules can work without HTTP details.

`policies/policy_engine.py` first determines whether a namespace is excluded and resolves an owner tag. For in-scope namespaces, `engine/idle_detector.py` applies required-metric rules. A positive measurement establishes activity; a complete set of observed zeros establishes potential idleness; incomplete evidence leads to unknown. `engine/age_detector.py` assesses age separately. `engine/confidence_engine.py` summarizes factors that weaken or strengthen the inactivity case, and `engine/recommendation_engine.py` turns the evidence into review steps. `engine/finding_aggregator.py` builds a stable namespace-level finding and removes duplicates. These steps are intentionally deterministic and explainable.

The model boundary is in `models/context.py` and `models/finding.py`. A finding holds the state, reasons, metric evidence, confidence factors, cost fields, owner, dependency signals, recommendations, lifecycle status and timestamps. Reports therefore render a decision record, not just a resource name and a dollar amount.

### Persistence, history and reporting boundary

`storage/file_store.py` provides path confinement, owner-only output permissions, atomic replacement and corrupt-snapshot quarantine. `storage/lock.py` uses an exclusive filesystem lock to prevent overlapping scans. `storage/history.py` matches stable finding IDs across runs, tracks first detection and compares cost/activity. Its resolution rule requires positive evidence; if evidence is incomplete, old findings remain open and are marked carried forward.

`reporting/report_builder.py` creates summary totals and a view model. `reporting/html_report.py` presents an executive summary plus per-namespace evidence and change history. `reporting/csv_report.py` provides a flat format and neutralizes formula-like cell values. The plain text summary is built alongside these outputs for quick operational sharing. `utils/logging.py`, `utils/time_utils.py` and `utils/serialization.py` provide structured operations data, consistent UTC windows and JSON-safe records.

### Extension point

`core/crawler.py` defines the crawler protocol and result types. `engine/orchestrator.py` selects enabled implementations from `CRAWLER_REGISTRY`. A future Service Bus crawler can reuse orchestration, models where appropriate, storage, history and reporting, while adding its own collectors and detector. This boundary keeps Azure API details from spreading into scan management or presentation code.

### Demo narrative

For an executive walkthrough, start with the business problem and read-only guarantee, then show the architecture flow. Explain that inventory answers “what exists,” metrics answer “was it used,” cost answers “what does it cost,” and signals answer “might something rely on it.” Show how those independent inputs produce active, potentially idle, unknown or excluded outcomes. Finish with one finding's evidence, confidence, owner/recommendations and trailing-month spend, then show how the next week's report distinguishes new, persistent, resolved and carried-forward cases. State clearly that potential monthly savings are a projection and that Reaper does not delete resources or measure realized savings.

## Appendix A. Repository layout

- main.py: entry point (scan, or --probe for one namespace).
- config: settings, policies and suppressions in YAML.
- auth: credential construction.
- collectors: ARM client and the four Event Hubs collectors.
- engine: orchestrator, Event Hubs crawler, correlator, detectors, confidence, recommendations, aggregator, probe.
- models: typed data classes.
- policies, storage, reporting, utils: policy rules, file store and history, report writers, logging and retry.
- tests: unit and integration tests with fixtures.

## Appendix B. Key configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| azure.authentication | azure\_cli | Use the current `az login` session; `managed\_identity` is optional |
| metrics.lookback\_days | 90 | Observation window, 1 to 93 |
| detection.minimum\_age\_days | 90 | Age threshold |
| cost.cost\_type | actual | Actual or amortised cost |
| cost.history\_days | 360 | Window for historical spend |
| execution.mode | report\_only | The only supported mode |
| idle.no\_data\_counts\_as\_zero | false | Treat empty metric series as zero, with lower confidence |
