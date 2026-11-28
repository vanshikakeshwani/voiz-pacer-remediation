# VOIZ pacer infrastructure — remediation notes (CP5)

Infrastructure-as-code only. **Nothing here has been deployed, planned against, or validated in an AWS account.**
`terraform validate` passes locally (provider 5.100.0); no `plan`/`apply` was run. Statements about AWS behaviour are
design intent, not measured.

## 1. Before → after

| Area | 24-Nov (`788968a`) | Now |
|---|---|---|
| Region | `us-east-1` (provider, logs, ECR) | `ap-south-1` default; variable validation allows only `ap-south-1` / `ap-south-2` |
| RDS exposure | `publicly_accessible = true`, SG `0.0.0.0/0:5432` | private, DB subnet group, SG ingress 5432 **only from the app SG**, no egress |
| RDS resilience | single-AZ, no backups, no deletion protection, skip final snapshot, `db.t3.micro` | Multi-AZ, 14-day backups (02:00 IST window), deletion protection, final snapshot, `db.t4g.medium`, gp3 autoscaling storage, Performance Insights, enhanced monitoring |
| Encryption | RDS unencrypted, SQS/logs default | one customer-managed KMS key (rotation on) for RDS, PI, master secret, SQS, logs, SNS; `rds.force_ssl = 1`, app `DB_SSLMODE=verify-full` |
| Secrets | DB password in TF/state, `.env`, task env; vendor key in `.env` and task env | RDS-managed master password in Secrets Manager (`manage_master_user_password`); vendor key in a Secrets Manager secret set out-of-band; injected via `secrets`; `.env` removed, `.env.example` placeholders only |
| IAM | one role for execution + task, `Action:* Resource:*` | execution role (managed ECR/logs + read the 2 secrets + KMS decrypt) and task role (dial queue, KMS, **own-cluster task protection**, `rds-db:connect` for one DB user); ECS Exec disabled |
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
So `desired_count = 1`. HA comes from ECS replacing a failed task (alarm: `pacer-not-running`). Borrower state survives
a task replacement only once the Postgres store exists (claims, leases and quarantine are database rows); with today's
in-memory stand-in it would not.

**Deploy procedure (no overlap, no cut calls in routine cases).** *Revised after an independent review: the first
CP5 version told operators to `touch /tmp/pacer-drain` through ECS Exec, but ECS Exec does not support a read-only
root filesystem (AWS docs), so that step could never have worked. ECS Exec is now disabled; read-only hardening is kept.*
1. Deploy outside the calling window: after ~19:15 IST (dialing stops at 18:59 and the 600 s dial timeout ends every
   call by ~19:10) and before 08:00. The task is idle, so it is not protected.
2. `terraform apply` / `update-service` with the new image digest. With `minimum_healthy_percent = 0` and
   `maximum_percent = 100` ECS stops the old task first: SIGTERM → DRAINING → nothing in flight → exit 0 within seconds.
3. ECS starts the new task; the circuit breaker rolls back if it keeps failing its health check.
- *Deploy started during calling hours:* the busy task stays protected (protection is re-asserted while calls continue),
  so ECS waits; the replacement completes automatically once the window closes and the task goes idle. The old task
  keeps dialing meanwhile; there is never a second dialer. (Verify against AWS that a waiting deployment is not marked
  failed by the circuit breaker in this case.)
- *Emergency in-window replacement:* `aws ecs stop-task` sends SIGTERM → 100 s drain → calls still running are
  cancelled and quarantined, channels held for reconciliation (CP4). Expect up to 40 interrupted calls. (Verify that
  StopTask is not blocked by task protection.)
- *Future control channel:* a drain flag in the shared Postgres database (a `pacer_control` row polled by the monitor
  loop) once the Postgres adapter exists. The application already has the hook (`Lifecycle(drain_file=…)`, tested
  locally); it is not wired to any production mechanism.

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

## 7. Validation (actual results; Windows 11 host, no AWS credentials, no plan/apply)

| Tool | Version | Result |
|---|---|---|
| `terraform -chdir=infra init -backend=false` | Terraform v1.17.2 | success; `hashicorp/aws` **5.100.0** from the Terraform registry (download approved by the user). `.terraform.lock.hcl` committed with hashes for `linux_amd64` and `windows_amd64` (`terraform providers lock`); `.terraform/` git-ignored |
| `terraform -chdir=infra fmt -check` | v1.17.2 | exit 0 (original file: exit 3) |
| `terraform -chdir=infra validate` | v1.17.2 | **"Success! The configuration is valid."** — valid, 0 errors, 0 warnings (`-json`), 3 consecutive runs. The first attempt failed before evaluating anything: Windows Application Control blocked the newly downloaded provider executable ("An Application Control policy has blocked this file"); later runs were allowed without any change to security settings. |
| Checkov Terraform | 3.4.11 | **139 passed, 5 failed** (Phase 1 original: 22 passed, 31 failed). `CKV_AWS_224` (ECS Exec logging) no longer applies because ECS Exec is not configured. |
| Checkov Dockerfile | 3.4.11 | **47 passed, 0 failed** (original: 21 passed, 3 failed) |
| `docker build`, hadolint | — | **not installed** on this host; the image was not built or smoke-tested. |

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

## 9. Independent review (ChatGPT) — finding and resolution

- **Finding:** the CP5 deploy procedure used ECS Exec to create a drain file, while the task definition sets
  `readonlyRootFilesystem = true`.
- **Verified:** AWS ECS developer guide, "ECS Exec" page — the SSM agent needs a writable container filesystem, so a
  read-only root filesystem "isn't supported". The finding was correct; the procedure could not have worked.
- **Resolution:** kept the read-only root filesystem; removed ECS Exec (`enable_execute_command = false`, removed the
  `ssmmessages:*` task-role statement and the cluster exec configuration, removed `PACER_DRAIN_FILE` from the task
  definition); rewrote the deploy procedure around the calling window and task protection (§3); recorded the
  Postgres-backed drain flag as a future prerequisite. No new subsystem.
- **Other items reviewed at the same time:**
  - *Writable paths:* SQLite is `:memory:` (no file). The health status file is the only runtime write → `/tmp`, a task
    volume, with `PYTHONDONTWRITEBYTECODE=1`. **Verify on Fargate** that the empty bind-mount volume at `/tmp` is writable
    by uid 10001; if not, the app logs `event=status_write_failed` and the health check fails on the first deploy (loud).
  - *Task protection IAM:* `ecs:UpdateTaskProtection` / `GetTaskProtection` on `task/voiz/*` (long task-ARN format). OK.
  - *Deployment percentages:* `min 0 / max 100` with `desired_count = 1` — no overlap. OK.
  - *Secret injection:* execution role can `GetSecretValue` the vendor secret and the RDS-managed master secret and
    `kms:Decrypt` the CMK that encrypts both; `valueFrom` uses the `<arn>:<json-key>::` form for the RDS secret. OK.
  - *Network:* private subnets need a NAT route for ECR, Secrets Manager, CloudWatch Logs, SQS, the ECS agent's
    task-protection call and the vendor API (prerequisite, not created here); the app SG allows 443 out and 5432 to the DB.
    VPC endpoints would reduce NAT traffic (not added). OK as documented.
  - *Alarm sources:* metric filters match strings the app actually logs (`event=vendor_rejected`, `event=dispatch_stall`,
    `event=worker_error`, `event=call_unknown`, `event=quarantined`, `event=claims_quarantined`,
    `event=channel_held_for_reconciliation`, `event=protection_required_failed`, `unhandled error`); Container Insights
    `RunningTaskCount` (ClusterName, ServiceName) and `AWS/SQS` DLQ depth. OK.
