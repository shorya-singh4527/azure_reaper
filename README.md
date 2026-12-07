# Azure Reaper v0.1 — Event Hubs idle resource detection

Read-only crawler that discovers Event Hubs namespaces in **one** Dev subscription, correlates
inventory + Azure Monitor metrics + Cost Management data, and writes explainable findings plus weekly
HTML/CSV reports. It never modifies or deletes anything.


## Step-by-step: from zero to first report

**0. Prerequisites** (on the Linux VM)
* Python 3.10+ (`python3 --version`), outbound HTTPS to `management.azure.com` and `login.microsoftonline.com`.
* The VM has a managed identity (Azure portal -> VM -> Identity). Note whether it is system- or user-assigned.

**1. Install**
```bash
unzip azure-reaper.zip && cd azure-reaper
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pip install pytest            # only needed to run the tests
```

**2. Run the tests (no Azure needed)**
```bash
pytest -q          # expect all green; 1 skipped (the opt-in real-subscription test)
```

**3. Find the subscription ID and the identity's principal ID**
```bash
az account show --query id -o tsv                                   # Dev subscription ID
az vm show -g <vm-rg> -n <vm-name> --query identity.principalId -o tsv   # system-assigned identity
# user-assigned: az identity show -g <rg> -n <identity-name> --query "{p:principalId,c:clientId}"
```

**4. Grant read-only roles at the Dev subscription scope** (needs someone with Owner/User Access Administrator)
```bash
SUB=<subscription-id>; PID=<principal-id>
for ROLE in "Reader" "Monitoring Reader" "Cost Management Reader"; do
  az role assignment create --assignee-object-id $PID --assignee-principal-type ServicePrincipal \
     --role "$ROLE" --scope /subscriptions/$SUB
done
```
Role assignments can take a few minutes to propagate. Do NOT assign Contributor or Owner.

**5. Confirm the VM can get a managed-identity token** (do not paste the output anywhere)
```bash
curl -s -H Metadata:true "http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https://management.azure.com/" | head -c 80
```
A JSON response starting with `{"access_token"` means it works.

**6. Configure**
Edit `config/settings.yaml`: set `azure.subscription_id`; set `azure.managed_identity_client_id` only for a
user-assigned identity. Keep `execution.mode: report_only`. Review `config/policies.yaml` (owner tag keys, exclusions).

**7. Probe one namespace first (strongly recommended)**
Pick your known old, unused namespace and run:
```bash
python main.py --probe <namespace-name>
```
It prints, for that namespace only, each metric's classification (ok / no_data / unsupported / error), the dependency
checks (Geo-DR, Capture, private endpoints, locks), the cost row, and **hints** on what to change. The full raw Azure
responses are saved to `data/probe/` (0600) so you can see exactly what the APIs return. Typical outcomes:
* All metrics `ok` with zeros: you are good, go to step 8.
* Metrics `no_data` for an idle namespace: Azure returns empty series when idle. Set `idle.no_data_counts_as_zero: true`
  in `config/policies.yaml` (confidence is then reduced one level) and re-probe.
* Missing cost row / `createdAt` / dependency-check errors: see the hint text (usually a missing role).

Optional manual cross-check of the metric catalogue with Azure CLI:
```bash
NS=/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.EventHub/namespaces/<name>
az rest --method get --url "https://management.azure.com$NS/providers/microsoft.insights/metricDefinitions?api-version=2018-01-01" \
  --query "value[].{name:name.value,dims:dimensions[].value,aggs:supportedAggregationTypes}" -o json
```

**8. First run**
```bash
python main.py ; echo "exit=$?"      # 0 = completed, 2 = partial, 1 = failed, 3 = already running
```
(For a quick local trial from your laptop instead of the VM, set `authentication: azure_cli` and run `az login` first.)

**9. Read the results**
* Open `data/reports/<YYYY-MM-DD>/report.html` (executive summary, cost view, findings, history).
* Open `data/reports/<YYYY-MM-DD>/findings.csv` in Excel.
* `data/reports/<YYYY-MM-DD>/summary.txt` is a short plain-text digest you can paste into email or Teams.
* If the scan is `partial`, open `data/scans/<YYYY-MM-DD>.json`: each collector lists its errors (e.g. HTTP 403 = missing role).
* Logs: `logs/reaper.log` (JSON lines).

**10. Confirm the success criterion**
The known old, unused Dev namespace should appear under "Potentially idle namespaces" with its age, SKU, zero
activity, trailing-30-day cost and a confidence level. If it shows under "unknown activity" instead, follow Troubleshooting.

**11. Schedule weekly**
```bash
crontab -e
0 6 * * 1 cd /opt/azure-reaper && .venv/bin/python main.py >> logs/cron.out 2>&1
```
Run it manually twice (on different days) once before relying on cron, to check the "new / persistent / resolved"
comparison works. Alert on a non-zero exit code if your scheduler supports it.

**12. Ongoing use**
* Namespace is intentionally idle (e.g. DR secondary): add an entry to `config/suppressions.yaml` with the owner, reason and an expiry date.
  It stays visible in its own report section, is excluded from savings totals, and re-enters review automatically when it expires.
* To hide a namespace entirely (not recommended), tag it `reaper:ignore=true` or use `exclusions` in `policies.yaml`.
* Findings are review prompts. Contact the owner first; nothing here deletes anything.

## Setup (reference)
```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt            # azure-identity, PyYAML (runtime)
pip install pytest ruff mypy types-PyYAML  # dev
```
Edit `config/settings.yaml`: set `azure.subscription_id` (startup fails fast on the placeholder).
Use `azure.managed_identity_client_id` only for a *user-assigned* identity.

## Authentication
Default: `ManagedIdentityCredential` (system-assigned, or user-assigned via client id). One credential
instance is shared by all calls. `authentication: azure_cli` is for local testing only. No secrets
are stored or logged.

## Required Azure RBAC (assign at the Dev subscription scope; no write roles)
| Role | Needed for |
|---|---|
| Reader | Resource Graph, subscription check, namespace/Event Hub reads, metric definitions |
| Monitoring Reader | Azure Monitor metrics |
| Cost Management Reader | Cost Management Query API |

## Run
```bash
python main.py [--config config/settings.yaml] [--policies config/policies.yaml]
```
Exit codes: `0` completed, `2` partial (some collector failed / some namespace UNKNOWN), `1` failed,
`3` another scan is running (flock-based lock at `data/.reaper.lock`).

Weekly cron (Mondays 06:00): `0 6 * * 1 cd /opt/azure-reaper && .venv/bin/python main.py >> logs/cron.out 2>&1`

## Output (`storage.base_directory`)
`inventory/<date>.json`, `findings/<date>.json`, `scans/<date>.json`, `reports/<date>/report.html|findings.csv`.
Files are written atomically (0600; directories 0700). Logs are JSON lines in `logs/reaper.log`.
Re-running on the same day overwrites that day's files; history compares against the latest earlier snapshot.

## Detection semantics
* Default observation window is **90 days** (Azure Monitor keeps 93), long enough to catch quarterly workloads.
* `POTENTIALLY_IDLE`: every required metric returned data and all are zero (messages, bytes, connections).
* `ACTIVE`: any positive reading (even if other metrics are missing).
* `UNKNOWN`: required metric missing/unsupported/failed. Missing is **never** treated as zero.
* Age (default 90d) only adjusts confidence/recommendations; it never flags a namespace by itself.
* Confidence (HIGH/MEDIUM/LOW/UNKNOWN) is confidence in the *inactivity*, with listed factors. It is never
  approval to delete. Retained data (`Size > 0`), young age, non-Standard SKU, or zero-from-no-data lower it.
* A previous finding is resolved only when the scan's inventory succeeded AND the namespace is gone or positively
  ACTIVE (or newly excluded). Failed/incomplete scans carry findings forward.

## Dependency signals (new)
Per namespace, Reaper also checks Geo-DR pairing, Capture on any Event Hub, private endpoint connections and resource
locks. These never change the activity result; they lower confidence by **one level in total** (so signals don't stack) and
add recommendations (e.g. "verify DR role before touching either namespace"). If a check could not run, that also lowers
confidence and blocks the "consider decommissioning" recommendation. The Activity Log write count (last <=90 days) is
informational only, because IaC pipelines also produce writes.
Note: Capture is treated as disabled when ARM omits `captureDescription` on a successful Event Hub list.

## Suppressions
`config/suppressions.yaml` entries need `name` or `resource_id`, `owner`, `reason` and an ISO `expires` date; startup fails
fast if they are malformed. Suppressed findings keep their history (`first_detected`) and are shown separately.

## Cost semantics and limits
* Namespace is the financial unit; Standard throughput units are billed per namespace and are never split across Event Hubs.
* One Cost Management query per window (trailing 30d = "current monthly"; `history_days` = "historical"), grouped by ResourceId.
* Reports keep four figures separate: historical spend, current monthly spend, potential future savings (projection),
  verified realized savings (**not measured in v0.1**).
* No cost row => `no_data`; query failure => `unavailable`. Neither is shown as 0, and neither blocks analysis.
* Cost data lags ~24-48h; if the namespace had no spend in the last 30 days but had earlier spend, monthly cost shows n/a.

## Policies (`config/policies.yaml`)
Exclusion tags/name patterns/resource groups, owner tag keys, required metrics, `no_data_counts_as_zero`
(default false), connection threshold, minimum confident window.

## Extending
Implement the `Crawler` protocol (`core/crawler.py`) and add it to `CRAWLER_REGISTRY` in `engine/orchestrator.py`.

## Troubleshooting
* `HTTP 403` on a collector: missing role from the RBAC table (the failure is listed in the report banner and scan JSON).
* Namespace shows UNKNOWN: check `scans/<date>.json` collector errors; Azure Monitor may return empty series for an idle
  namespace. If that matches your environment, consider `no_data_counts_as_zero: true` (confidence is reduced).
* `another scan is running`: a previous run holds the lock; the lock is released automatically if the process dies.

## Tests
`pytest` (78 tests, all offline; Azure is replaced by a routed fake ARM client). Real-subscription smoke test is opt-in:
`REAPER_IT_SUBSCRIPTION=<guid> pytest tests/integration` (read-only calls only).

## Verification status — READ THIS
Built in a sandbox without network access or the Azure SDKs. The Azure REST contracts (Resource Graph `2021-03-01`,
Event Hubs `2024-01-01`, Monitor `2018-01-01`, Cost Management `2023-11-01`, Authorization locks `2016-09-01`,
Activity Log `2015-04-01`) are written from documentation knowledge and exercised only against fakes.
`python main.py --probe <namespace>` is the quickest way to validate them against your Dev subscription. Specifically
confirm: metric names/aggregations/`EntityName` dimension; the Cost query (`ResourceType` filter, `ResourceId` grouping,
`history_days` max 360); `createdAt` and `privateEndpointConnections` on the namespace; and the Activity Log
`resourceUri` filter (informational signal only, so a failure there does not affect results).
