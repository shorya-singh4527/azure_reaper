# Azure Reaper — Event Hubs idle resource detection

Azure Reaper is a scheduled, read-only Python application that identifies Azure Event Hubs namespaces with little or no measured usage over a configurable observation window. It joins Azure inventory, Azure Monitor activity metrics, Cost Management data, and dependency/protection signals. The result is an explainable review report; the program does not change or delete Azure resources.

The first version targets Event Hubs namespaces in one subscription. The namespace is the finding and cost unit because throughput capacity is provisioned and billed at namespace level. Individual Event Hubs are inspected for activity detail and Capture configuration, but are not assigned separate namespace costs.

## Executive overview

A weekly run answers four practical questions:

1. Which Event Hubs namespaces exist, and which child Event Hubs do they contain?
2. Did Azure Monitor observe traffic or connections during the configured window (90 days by default)?
3. What was the namespace's trailing 30-day and historical cost, if Cost Management has data?
4. Are there signs of an intentional dependency or protection, such as Geo-DR, Capture, a private endpoint, or a resource lock?

The result classifies each namespace as **active**, **potentially idle**, **unknown**, or **excluded**. Missing metrics produce unknown by default; they are never silently interpreted as zero. A potentially idle result is a prompt for the service owner to review, not approval to delete. Confidence describes confidence in the inactivity signal, not confidence that deletion is safe.

## How the pieces fit together

```text
main.py -> config + authentication -> orchestrator -> Event Hubs crawler
                                               |-> inventory / metrics / cost / signals collectors
                                               |-> correlate -> detect -> confidence + recommendations
                                               |-> history + JSON snapshots -> HTML / CSV / text reports
```

### Component guide

| Component | Files | Why it exists / what it does |
| --- | --- | --- |
| Command-line entry point | `main.py` | Parses scan and `--probe` options, loads and validates YAML configuration, starts logging, maps scan outcomes to scheduler-friendly exit codes. |
| Configuration | `config/settings.yaml`, `config/policies.yaml`, `config/suppressions.yaml`, `config/loader.py` | Separates environment choices from code: subscription, auth, lookback, output paths, required metrics, exclusions, owner tags and time-boxed exceptions. The loader checks values before making cloud calls. |
| Authentication | `auth/azure_auth.py` | Creates one credential used by the entire run. By default this is `AzureCliCredential`: run `az login` and select the intended subscription context. Managed Identity is still an explicit configuration option. |
| ARM client | `collectors/arm_client.py`, `utils/retry.py` | Centralizes authenticated Azure REST calls, pagination, timeouts, throttling handling and retry/backoff. Collectors use this boundary instead of each implementing HTTP behavior. |
| Scan coordinator | `engine/orchestrator.py` | Validates subscription access, acquires the single-run lock, invokes registered crawlers, records collector status, reconciles history, persists data and builds reports. It is resource-type agnostic. |
| Crawler contract | `core/crawler.py` | Defines the common input/output shape for a resource crawler. This lets a future resource type participate in orchestration without changing the scan lifecycle. |
| Event Hubs crawler | `engine/eventhub_crawler.py` | Sequences the Event Hubs collectors, joins their results, applies exclusions and suppressions, evaluates each namespace, and creates findings. |
| Inventory collector | `collectors/eventhub_inventory.py` | Uses Resource Graph to find namespaces, then Event Hubs ARM endpoints to enumerate child hubs and enrich properties that may be absent from Resource Graph. |
| Metrics collector | `collectors/eventhub_metrics.py` | Discovers supported metrics, queries namespace metrics for the observation window, and gathers per-hub detail where Azure exposes the `EntityName` dimension. It preserves `ok`, `no_data`, `unsupported`, and `error` separately. |
| Cost collector | `collectors/eventhub_cost.py` | Queries Cost Management by namespace resource ID for trailing-30-day and historical costs. A missing cost row stays missing; it is not reported as zero. |
| Signals collector | `collectors/eventhub_signals.py` | Checks Geo-DR pairing, Capture, private endpoint connections, resource locks, and Activity Log writes. Dependencies affect confidence/recommendations, not the measured activity verdict. Activity Log writes are informational. |
| Correlator | `engine/correlator.py`, `models/context.py` | Joins inventory, metrics, cost and signals by normalized ARM resource ID into one typed assessment context per namespace. |
| Idle and age detectors | `engine/idle_detector.py`, `engine/age_detector.py` | Apply explicit rules. Positive traffic makes a namespace active; complete zero readings can make it potentially idle; incomplete evidence makes it unknown. Age alone never means idle. |
| Policy engine | `policies/policy_engine.py` | Applies exclusion tags, name patterns, resource groups, owner-tag lookup and active suppressions. |
| Confidence and recommendations | `engine/confidence_engine.py`, `engine/recommendation_engine.py` | Explain evidence quality and produce ordered human review steps. Dependency/protection signals lower confidence but do not change the activity result. |
| Finding builder | `engine/finding_aggregator.py`, `models/finding.py` | Gives findings stable identity, gathers reasons and evidence, and removes duplicates so weekly comparisons can track the same namespace over time. |
| Typed data models | `models/` | Represent namespaces, metrics, costs, signals, assessment contexts, findings and scan status. Types keep unknowns and failure states explicit as data moves between components. |
| Storage and history | `storage/file_store.py`, `storage/history.py`, `storage/lock.py` | Writes local JSON snapshots atomically with restrictive permissions, compares the current findings with a previous baseline, and prevents concurrent scans. Incomplete scans cannot resolve old findings. |
| Report generation | `reporting/report_builder.py`, `reporting/html_report.py`, `reporting/csv_report.py` | Builds an executive summary and detailed evidence in HTML, spreadsheet-friendly CSV, and plain text. Cost categories stay distinct and report strings are escaped/safened. |
| Logging and utilities | `utils/logging.py`, `utils/time_utils.py`, `utils/serialization.py` | Provide structured logs, consistent UTC windows and safe conversion of typed objects to JSON. |
| Tests and fixtures | `tests/` | Exercise rules and end-to-end flow offline with fake Azure responses. They do not prove live Azure API contracts; validate those with `--probe` before relying on a subscription run. |

## Activity and cost semantics

- **Potentially idle:** all required metrics returned actual data and all observed values were zero.
- **Active:** at least one required activity metric had a positive reading. Positive evidence wins even if another metric is unavailable.
- **Unknown:** a required metric was missing, unsupported or failed. This is the safe default for uncertainty.
- **No data:** Azure accepted the query but returned no values. By default this is unknown. A policy can treat no-data as zero after environment-specific validation, with a confidence penalty.
- **Age:** the default 90-day age threshold adjusts confidence and recommendations; it never triggers an idle verdict alone.
- **Confidence:** high/medium/low/unknown summarizes how strong the inactivity evidence is. Retained data, young or unknown age, non-Standard SKU, assumed-zero metrics and dependency or protection signals can lower it.
- **Cost:** namespace-level trailing 30-day cost is presented as current expenditure and a possible future monthly projection. Historical expenditure is already spent. Realized savings are not measured in this version. Missing or unavailable cost is never fabricated as zero.
- **Resolution:** a previous finding is resolved only when inventory succeeded and the namespace is positively observed as active, gone, or newly excluded. Otherwise the finding is carried forward.

## Quick start

### Prerequisites

- Python 3.10 or newer.
- Azure CLI installed and available as `az`.
- Read access to the target subscription and the Azure APIs listed below.
- Outbound HTTPS to Azure Resource Manager and Microsoft identity endpoints.

### Install and authenticate

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
az login
az account set --subscription <subscription-id>
az account show --query '{name:name,id:id}' -o table
```

The default configuration uses the signed-in Azure CLI session. No managed identity is required for the default workflow. To use Managed Identity instead, set `azure.authentication: managed_identity` in `config/settings.yaml`; set `azure.managed_identity_client_id` only for a user-assigned identity.

### Grant read-only access

Have a subscription administrator assign the signed-in identity these roles at the target subscription scope:

| Role | Purpose |
| --- | --- |
| Reader | Discover namespaces and read Event Hubs, namespace properties, locks and Activity Log |
| Monitoring Reader | Read Azure Monitor metric definitions and values |
| Cost Management Reader | Read namespace costs through Cost Management |

No write role is needed. Ensure the Azure CLI account has the intended tenant and subscription selected before running.

### Configure and run

Edit `config/settings.yaml` and replace the `DEV_SUBSCRIPTION_ID` placeholder with the subscription GUID. Keep `execution.mode: report_only`. Review `config/policies.yaml` and `config/suppressions.yaml` for organization-specific exclusions and ownership tags.

First, diagnose one known namespace:

```bash
python main.py --probe <namespace-name>
```

The probe reports what Azure returned for that namespace, how metrics were classified, which dependency checks succeeded, and any likely missing configuration or permission. It stores raw probe responses under the configured data directory for troubleshooting. Check the probe output before treating empty metric series as zero.

Then run a full scan:

```bash
python main.py
```

Optional paths can be supplied with `--config`, `--policies`, and `--suppressions`.

Exit codes are `0` for completed, `2` for partial results, `1` for failure, and `3` when another scan is already running. A partial scan can still contain useful findings; review its scan metadata and collector errors before making decisions.

## Outputs and operation

By default, files are written beneath `./data`:

- `inventory/<date>.json`: discovered namespaces and collected data.
- `findings/<date>.json`: detailed finding records.
- `scans/<date>.json`: scan status, timing, counts, collector errors and report paths.
- `reports/<date>/report.html`: executive summary, evidence, costs, recommendations and historical comparison.
- `reports/<date>/findings.csv`: flat finding rows for analysis in Excel.
- `reports/<date>/summary.txt`: short digest for sharing.
- `logs/reaper.log`: structured JSON lines.

A scan takes a filesystem lock. Snapshot files are written atomically; rerunning on the same date replaces that date's snapshot. Findings compare against the latest earlier readable snapshot. Store and back up `data/` according to your organization's handling requirements because inventory and cost details may be sensitive.

For a weekly Monday 06:00 run on Linux, an example cron entry is:

```cron
0 6 * * 1 cd /opt/azure-reaper && .venv/bin/python main.py >> logs/cron.out 2>&1
```

Run manually on different dates first so you can observe the new/persistent/resolved comparison. Alert on non-zero exit codes and review partial scan status.

## Important safety and validation notes

- This version is report-only and has no deletion or remediation path.
- Ninety days is the default metric window, configurable up to 93 days.
- A rarely used seasonal integration can be idle for 90 days and still be needed. Contact the owner and review dependencies before any separate change process.
- `config/suppressions.yaml` is for owner-acknowledged intentional idleness. Entries have an owner, reason and expiry; expired entries return to review.
- Azure API contracts were developed against documented REST shapes and fake responses. Before a production or executive demo against live data, run `--probe` on a known namespace and verify metric names/aggregations, `createdAt`, dependency checks and Cost Management results in your environment.
- Cost Management data may lag by roughly 24–48 hours. The historical window is limited to the configured maximum of 360 days; it cannot reconstruct all spend since a resource was created years ago.

## Repository layout

```text
auth/          Credential construction
collectors/    Azure REST client and Event Hubs data collectors
config/        Runtime settings, policies and suppressions
core/          Resource crawler interface
engine/        Orchestration, crawler and detection/intelligence logic
models/        Typed records passed between components
policies/      Exclusion, owner and suppression rules
reporting/     HTML, CSV and text output
storage/       Local snapshots, history comparison and scan lock
tests/         Offline unit/integration tests and Azure response fixtures
```

## Development

Install development tools with `pip install -e '.[dev]'` (or install the packages in the project optional `dev` group), then run `pytest`. Tests are offline and use fake ARM responses. The opt-in real-subscription integration test is read-only and requires `REAPER_IT_SUBSCRIPTION` to be set; use it only with an explicitly selected test subscription.
