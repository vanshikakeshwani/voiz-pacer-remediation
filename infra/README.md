# VOIZ pacer infrastructure — remediation notes (CP5)

Infrastructure-as-code only. **Nothing here has been deployed, planned against, or validated in an AWS account.**
`terraform validate` was not run (see "Validation"). Statements about AWS behaviour are design intent, not measured.

## 1. Before → after

| Area | 24-Nov (`788968a`) | Now |
|---|---|---|
| Region | `us-east-1` (provider, logs, ECR) | `ap-south-1` default; variable validation allows only `ap-south-1` / `ap-south-2` |
| RDS exposure | `publicly_accessible = true`, SG `0.0.0.0/0:5432` | private, DB subnet group, SG ingress 5432 **only from the app SG**, no egress |
| RDS resilience | single-AZ, no backups, no deletion protection, skip final snapshot, `db.t3.micro` | Multi-AZ, 14-day backups (02:00 IST window), deletion protection, final snapshot, `db.t4g.medium`, gp3 autoscaling storage, Performance Insights, enhanced monitoring |
| Encryption | RDS unencrypted, SQS/logs default | one customer-managed KMS key (rotation on) for RDS, PI, master secret, SQS, logs, SNS, ECS Exec; `rds.force_ssl = 1`, app `DB_SSLMODE=verify-full` |
| Secrets | DB password in TF/state, `.env`, task env; vendor key in `.env` and task env | RDS-managed master password in Secrets Manager (`manage_master_user_password`); vendor key in a Secrets Manager secret set out-of-band; injected via `secrets`; `.env` removed, `.env.example` placeholders only |
| IAM | one role for execution + task, `Action:* Resource:*` | execution role (managed ECR/logs + read the 2 secrets + KMS decrypt) and task role (dial queue, KMS, **own-cluster task protection**, `rds-db:connect` for one DB user, ECS Exec channels) |
| App network | public subnets, `assign_public_ip = true` | private subnets, no public IP; egress 443 (vendor API + AWS APIs via NAT) and 5432 to the DB SG only |
| SQS | visibility 60 s, 4-day retention, no DLQ, no encryption | visibility 960 s, retention 1 h, long polling 20 s, KMS, DLQ (maxReceiveCount 5, 14 days) + redrive-allow policy |
| Health check | `CMD-SHELL exit 0` | `python -m pacer.health` (interval 30, timeout 5, retries 3, start 60) |
| Shutdown | `stopTimeout = 30`, PID 1 ignored SIGTERM | `stopTimeout = 120`, `initProcessEnabled`, app drains for `DRAIN_DEADLINE_S = 100`, task protection while calls are active |
| Image | `:latest` | `var.image` must match `@sha256:<digest>` (validation); Dockerfile pinned `python:3.12.8-slim-bookworm` |
| Container | root, `COPY . .` (copied `.env`, tests, caches), no HEALTHCHECK | uid 10001, read-only root FS + `/tmp` volume, `.dockerignore` allow-list (`pacer/` + runtime requirements only), HEALTHCHECK, exec-form entrypoint |
| Scaling | CPU target tracking 2–20 tasks | **removed**; `desired_count = 1` (single active dialer), no deploy overlap |
| Deploys | defaults (overlap, no rollback) | circuit breaker with rollback; `minimum_healthy_percent = 0`, `maximum_percent = 100` |
| Logs | no retention, no KMS, PII in lines | 30-day retention, KMS, PII-free `event=` lines (CP3), Container Insights on |
| Alerting | none | 3 log-metric filters + 5 alarms → KMS-encrypted SNS topic |
| State | local, unpinned provider | provider `~> 5.70`, `required_version >= 1.6`, S3+DynamoDB backend block documented, `*.tfstate`/`*.tfvars` git-ignored |

## 2. Incident → infrastructure remediation

| Symptom | How the infrastructure caused or amplified it | Change | Why this choice | Remaining |
|---|---|---|---|---|
| Duplicate calls | 60 s visibility < 2–10 min calls → the message reappeared mid-call and another task dialed; CPU autoscaling added tasks, each running its own scheduler | visibility 960 s; DLQ; single active dialer; no autoscaling | DB claim (CP2) is the real guarantee; infra removes the amplifiers | SQS adapter not written (§4) |
| 429 storm | 2→6 tasks, each with its own idea of 40 channels / 30 starts | no CPU scaling, `desired_count = 1`, `TRUNK_CHANNELS` explicit | the trunk, not CPU, is the limit; a shared budget only exists per process today | Postgres-backed budget needed before >1 task |
| Calls cut at 18:00 | scale-in SIGTERM ignored by PID 1 → SIGKILL after 30 s | stopTimeout 120, init process, app drain 100 s, task protection + IAM, no autoscaling | protection prevents routine stops of busy tasks; drain handles the rest | OOM/AZ loss/StopTask still cut calls → quarantine + reconciliation |
| Health green all day | `exit 0` | real health command | exit 1 only for stuck process/loops; stalls page via alarm | not validated on ECS |
| Nobody paged | ERROR lines not in CloudWatch, no alarms | stdout logs, metric filters, 5 alarms | uses events the app actually emits | CDR-based duplicate/compliance metric is future |
| VAPT reached RDS | public RDS, open SG, password in code | private RDS, SG-to-SG, managed secret, TLS | — | **rotate** credentials (§6) |
| Data in US | `us-east-1` | `ap-south-1` + validation | — | **existing US data must be migrated and deleted** (§6) |
| CloudWatch cost growth | no retention, PII-rich per-call lines | 30-day retention, compact PII-free lines | — | old US log groups need retention set / deletion |

## 3. ECS deployment, shutdown and scaling

**Single active dialer.** The application's claim, channel and start-rate logic is correct across processes only when
they share one Postgres database. This repository still runs an in-memory SQLite stand-in per task, and there are no
Postgres or SQS adapters. Two tasks today would be two independent pacers on one trunk — exactly the 24-Nov failure.
So `desired_count = 1`. HA comes from ECS replacing a failed task (alarm: `pacer-not-running`); the borrower state
survives because claims, leases and quarantine live in the database.

**Deploy procedure (no overlap, no cut calls in routine cases).**
1. `terraform apply` / `update-service` with the new image digest. With `minimum_healthy_percent = 0` and
   `maximum_percent = 100` ECS must stop the old task before starting the new one; while the old task is busy it is
   protected (CP4), so ECS waits.
2. Pipeline triggers the drain: `aws ecs execute-command … --command "touch /tmp/pacer-drain"` (audited to the log group).
   The task goes DRAINING: no new calls; active calls finish (≤ 10 min); protection clears when idle; the process exits 0.
3. ECS starts the new task. Dialing gap ≈ longest in-flight call + task start (~1–2 min) — accepted over double dialing.
4. Circuit breaker rolls back if the new task keeps failing its health check.
Risk if step 2 is skipped: the deploy waits until protection expires (15 min after the last refresh) and then stops a
busy task with SIGTERM → 100 s drain → remaining calls quarantined.

**Task-protection failures.** `REQUIRE_TASK_PROTECTION = true`: if the agent call fails, the task starts no *new* call
(claim given back, no attempt used), active calls continue, health turns `degraded`, and `uncertain-outcomes` pages
(`event=protection_required_failed`).

**Scaling strategy (capacity-aware, not CPU).** Throughput ≈ min(channels / mean hold time, start limit). Measured in
the calibrated simulator (`bench/before/calibrated_py314`, leak removed with `--hang-rate 0`): ~560 dials/h at 20
channels, ~1,060–1,250/h at 40, ~1,690–1,760/h at 120 (start cap ≈ 1,800/h, i.e. 30/min). With the trunk at 40 channels,
one task with 40 workers saturates it; extra tasks add no throughput, only more contention. Scale by **buying trunk
capacity** (channels and starts/min, or a second trunk/vendor) and changing `trunk_channels`; add tasks only for
availability, and only after the shared Postgres budget exists. If and when multiple tasks are used, the useful
signal is "free trunk channels while due work exists" (from the shared budget table), not CPU or queue depth.

## 4. SQS semantics (design; the local simulator uses an asyncio.Queue and implements none of this)

- Messages carry the borrower id only. Duplicate delivery remains possible (standard queue, at-least-once; visibility
  expiry; a consumer crash). That is safe because the DB claim (one conditional UPDATE) is authoritative: a duplicate
  finds the borrower claimed/done/not due and is dropped.
- Consumer contract for the (unwritten) SQS adapter: `ReceiveMessage(WaitTimeSeconds=20)`; run the dispatch gates and
  the claim; `DeleteMessage` as soon as the claim decision is made (won → the DB now owns the work; rejected → stale);
  if a message is still held at 50 % of the visibility timeout (long channel wait), `ChangeMessageVisibility` to extend.
- 960 s visibility covers 600 s dial timeout + 65 s rate window + waits, so even a consumer that deletes only after the
  call would not see a mid-call redelivery. Retention 1 h because the scheduler re-enqueues due borrowers when its
  20-minute enqueue lease expires; older messages are stale by construction. DLQ after 5 receives catches poison or
  repeatedly crashing messages; alarm on depth ≥ 1.

## 5. Alarms (all fire to `voiz-pacer-alerts`; app-emitted events are implemented in CP3–CP5)

| Alarm | Metric / source | Threshold / period | Missing data | Why it would have caught 24-Nov within ~10 min | Response |
|---|---|---|---|---|---|
| `vendor-429-storm` | `VOIZ/Pacer VendorRejected` from `event=vendor_rejected` log filter | Sum ≥ 10 in 1×5 min | notBreaching | The original code burst 40 starts at 08:00 against a 30/min trunk (551–630 429s/day in the baseline sim); with 6 tasks far more. Fires ~08:05 | check task count, `TRUNK_CHANNELS`, vendor limits; pause if attempts are being burned |
| `uncertain-outcomes` | `UncertainOutcomes` from `event=worker_error`, `call_unknown`, `quarantined`, `claims_quarantined`, `channel_held_for_reconciliation`, `protection_required_failed`, or the text `unhandled error` | Sum ≥ 1 in 1×5 min | notBreaching | Every leaked slot on 24-Nov logged `worker N: unhandled error` (40 per day in the baseline sim, the first within minutes of 08:00) | reconcile against vendor CDRs before any redial; inspect traceback |
| `dispatch-stall` | `DispatchStall` from `event=dispatch_stall` (monitor loop: in window, backlog > 0, free channels, no call started for `STALL_ALERT_S` = 300 s) | Sum ≥ 1 in 1×5 min | notBreaching | Detects a stop of dialing within 5–10 min; independent of the 15-min health "degraded" threshold. (The original code had no such event; on current code this pages for vendor outages and DB problems.) | check vendor status, DB, worker errors |
| `not-running` | `ECS/ContainerInsights RunningTaskCount` (service) | Minimum < 1 for 3×1 min | **breaching** | crash loops / unhealthy-replaced tasks / failed deploys | check stopped-task reason, roll back |
| `dial-dlq` | `AWS/SQS ApproximateNumberOfMessagesVisible` on the DLQ | Max ≥ 1 in 1×5 min | notBreaching | repeated failures on the same message (would surface a poison message) | inspect, fix, redrive |

**Proposed, not implemented:** a vendor-CDR ingestion job emitting `DialOutsideWindow`, `RedialWithin10Min`,
`DialAfterPTP` and `AttemptsWithoutCDR` (ground truth, like `sim/report.py`) with threshold > 0; a throughput-vs-capacity
ratio metric; CloudWatch alarm on RDS CPU/connections and free storage.

## 6. Secrets rotation and data migration (operational actions, not performed)

- **Treat as compromised and rotate:** the `pacer_admin` database password that was in `.env`, Terraform state and
  the task definition; the vendor API key in `.env` and the task definition. Revoke the vendor key with the vendor,
  issue a new one, `put-secret-value` into `voiz-pacer/vendor-api-key`; let RDS generate the new master password.
  Purge old task-definition revisions that contain them; rewrite or restrict access to old state files.
  (The values in the baseline commit are labelled FAKE/synthetic for this assessment; the procedure is what a real
  incident requires.) Vendor-key automatic rotation needs a vendor-specific Lambda — manual runbook until then.
- **Changing the region does not move or delete data.** Existing borrower data in `us-east-1` (RDS, snapshots,
  CloudWatch log groups with PII, any exports) must be migrated (e.g. dump/restore or DMS into the new Mumbai
  instance during a paused window), verified, then deleted including snapshots and log groups, with the deletion
  evidenced for the lender's infosec and DPO. Not automated here.

## 7. Validation (actual results; tools run on Windows 11, offline)

| Tool | Version | Result |
|---|---|---|
| `terraform fmt -check -diff` | Terraform v1.17.2 | exit 0 (original file failed fmt: exit 3) |
| `terraform init -backend=false` / `validate` | — | **not run**: needs the AWS provider download from the HashiCorp registry, which was not approved in this session. Run `terraform -chdir=infra init -backend=false && terraform -chdir=infra validate` before use. |
| Checkov Terraform | 3.4.11 | **140 passed, 5 failed** (Phase 1 original: 22 passed, 31 failed) |
| Checkov Dockerfile | 3.4.11 | **47 passed, 0 failed** (original: 21 passed, 3 failed) |
| `docker build`, hadolint | — | **not available** on this host; the Dockerfile was not built. |

Remaining Checkov findings (documented exceptions, no suppression comments added):
- `CKV_AWS_109/111/356` on the KMS key policy: the `kms:*` statement for the account root is AWS's standard default key
  policy (delegates access control to IAM); `"*"` in a key policy means "this key". Service statements are scoped
  (logs by encryption context).
- `CKV2_AWS_57` vendor secret rotation: needs a vendor-specific rotation Lambda; manual rotation runbook (§6). The DB
  master secret is rotated by RDS.
- `CKV_AWS_338` 1-year log retention: these are PII-free operational logs; 30 days bounds cost and exposure. The audit
  trail of calls is the `call_attempts` table (14-day PITR + snapshots) and, in the target design, an S3 Object Lock
  archive. Lender/regulator retention requirements must be confirmed.

## 8. Assumptions for the cost estimate (no prices here)

One lender today: ~12,000 dials/day (simulator, 8,000 borrowers) over an 11-hour window. Target: 5 lakh dials/day.
- ECS Fargate: 1 task × 0.5 vCPU × 1 GB × 730 h/month (today); target scale is bounded by trunks, not tasks
  (estimate 1 dialer per trunk-group + 1 standby, 0.5 vCPU / 1 GB each).
- RDS PostgreSQL `db.t4g.medium` Multi-AZ, 50 GB gp3, 14-day backups, Performance Insights (7-day free tier),
  enhanced monitoring 60 s. Target: larger instance class or Aurora (to be sized by load test).
- NAT gateway: 1–2 (per AZ for HA) × 730 h + GB processed (vendor API + ECR pulls + AWS APIs, low GB).
- CloudWatch Logs: ~3–5 log lines per dial × ~150 bytes → ~5–10 MB/day today, ~0.25–0.4 GB/day at 5 lakh dials;
  30-day retention; Container Insights metrics; 5 alarms; 3 metric filters.
- SQS: ~3–5 requests per dial (send, receive, delete, long-poll empty receives); KMS requests for SQS/Secrets.
- Secrets Manager: 2 secrets. KMS: 1 CMK. SNS: negligible.
- Telephony and LLM costs are outside AWS and expected to dominate.
