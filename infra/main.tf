# VOIZ Pacer: production infrastructure (remediated after INC-2411; NOT deployed or validated against AWS)
#
# What changed vs. the 24-Nov deployment (see infra/README.md for the full matrix):
#   * region ap-south-1 (Mumbai); every resource encrypted with an in-region customer-managed KMS key
#   * RDS private (no public access, ingress only from the pacer tasks), Multi-AZ, backups, deletion protection,
#     TLS enforced, master password generated and stored by RDS in Secrets Manager (never in code or state)
#   * ECS tasks in private subnets without public IPs; egress only HTTPS (vendor API, AWS APIs via NAT) + Postgres
#   * separate execution and task roles, resource-scoped; task role may update its own task protection
#   * SQS visibility 960 s (> 600 s call + waits), long polling, KMS, dead-letter queue
#   * real health check (python -m pacer.health), stopTimeout 120 s, drain deadline 100 s, immutable image digest,
#     deployment circuit breaker; NO CPU autoscaling and a single active dialer (see service block)
#   * log retention + KMS, metric filters on the pacer's event= log lines, five alarms to an SNS topic
#
# Prerequisites supplied by the platform team (not created here): a VPC in ap-south-1 with >= 2 private subnets
# in different AZs for the app and >= 2 for the database, a NAT gateway route for the app subnets, the vendor API
# key stored out-of-band into the Secrets Manager secret declared below, and an image pushed to ECR in ap-south-1.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.70"
    }
  }
  # Remote, encrypted, locked state (bucket/table created by the platform bootstrap; state must never be committed):
  # backend "s3" {
  #   bucket         = "<org>-tfstate-ap-south-1"
  #   key            = "voiz-pacer/prod.tfstate"
  #   region         = "ap-south-1"
  #   encrypt        = true
  #   dynamodb_table = "<org>-tf-locks"
  # }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Service            = "voiz-pacer"
      Environment        = var.environment
      DataClassification = "borrower-pii"
      ManagedBy          = "terraform"
    }
  }
}

# ---------------------------------------------------------------- inputs
variable "region" {
  type    = string
  default = "ap-south-1"
  validation {
    condition     = contains(["ap-south-1", "ap-south-2"], var.region)
    error_message = "Borrower data must stay in India: ap-south-1 (Mumbai) or ap-south-2 (Hyderabad, DR)."
  }
}

variable "environment" {
  type    = string
  default = "prod"
}

variable "vpc_id" { type = string }

variable "app_subnet_ids" {
  description = "Private subnets (>= 2 AZs) with a NAT route for outbound HTTPS to the telephony vendor."
  type        = list(string)
  validation {
    condition     = length(var.app_subnet_ids) >= 2
    error_message = "Use at least two private subnets in different AZs."
  }
}

variable "db_subnet_ids" {
  description = "Private, isolated subnets (>= 2 AZs) for RDS; no internet route needed."
  type        = list(string)
  validation {
    condition     = length(var.db_subnet_ids) >= 2
    error_message = "Multi-AZ RDS needs at least two subnets in different AZs."
  }
}

variable "image" {
  description = "Container image pinned by digest, e.g. <acct>.dkr.ecr.ap-south-1.amazonaws.com/voiz-pacer@sha256:<64 hex>."
  type        = string
  validation {
    condition     = can(regex("@sha256:[0-9a-f]{64}$", var.image))
    error_message = "Deploy an immutable image digest, never a mutable tag such as :latest."
  }
}

variable "trunk_channels" {
  description = "SIP channels licensed on the trunk (shared by all tasks)."
  type        = number
  default     = 40
}

variable "alarm_email" {
  description = "Optional on-call email for the SNS alarm topic (empty = no subscription created)."
  type        = string
  default     = ""
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  name       = "voiz-pacer"
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  log_group  = "/ecs/${local.name}"
  metrics_ns = "VOIZ/Pacer"
}

# ---------------------------------------------------------------- encryption key (in-region, rotated)
data "aws_iam_policy_document" "kms" {
  statement {
    sid       = "AccountAdmin"
    actions   = ["kms:*"]
    resources = ["*"] # key policies always use "*" (= this key)
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
  }
  statement {
    sid       = "CloudWatchLogs"
    actions   = ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
    resources = ["*"]
    principals {
      type        = "Service"
      identifiers = ["logs.${var.region}.amazonaws.com"]
    }
    condition {
      test     = "ArnLike"
      variable = "kms:EncryptionContext:aws:logs:arn"
      values   = ["arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:${local.log_group}"]
    }
  }
  statement {
    sid       = "SnsAlarmsFromCloudWatch"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey*"]
    resources = ["*"]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }
  }
}

resource "aws_kms_key" "pacer" {
  description             = "voiz-pacer data at rest (RDS, SQS, logs, secrets, SNS)"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.kms.json
}

resource "aws_kms_alias" "pacer" {
  name          = "alias/${local.name}"
  target_key_id = aws_kms_key.pacer.key_id
}

# ---------------------------------------------------------------- network: least-privilege paths
resource "aws_security_group" "app" {
  name        = "${local.name}-app"
  description = "Pacer tasks: no inbound; outbound HTTPS (vendor + AWS APIs via NAT) and Postgres to RDS only"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_egress_rule" "app_https" {
  security_group_id = aws_security_group.app.id
  description       = "HTTPS to the telephony vendor API and AWS endpoints (narrow to vendor CIDRs if published)"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "app_db" {
  security_group_id            = aws_security_group.app.id
  description                  = "Postgres to the pacer database only"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.db.id
}

resource "aws_security_group" "db" {
  name        = "${local.name}-db"
  description = "Pacer RDS: inbound Postgres from pacer tasks only; no outbound"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "db_from_app" {
  security_group_id            = aws_security_group.db.id
  description                  = "Postgres from pacer tasks"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.app.id
}

# ---------------------------------------------------------------- database
resource "aws_db_subnet_group" "pacer" {
  name       = "${local.name}-db"
  subnet_ids = var.db_subnet_ids
}

resource "aws_db_parameter_group" "pacer" {
  name   = "${local.name}-pg16"
  family = "postgres16"
  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }
  parameter {
    name  = "log_min_duration_statement"
    value = "1000" # slow-query log (ms); statement text only, no parameter values
  }
}

resource "aws_db_instance" "pacer" {
  identifier                          = "${local.name}-db"
  engine                              = "postgres"
  engine_version                      = "16"
  instance_class                      = "db.t4g.medium"
  allocated_storage                   = 50
  max_allocated_storage               = 200
  storage_type                        = "gp3"
  db_name                             = "pacer"
  username                            = "pacer_admin"
  manage_master_user_password         = true # RDS generates + rotates it in Secrets Manager; never in code/state
  master_user_secret_kms_key_id       = aws_kms_key.pacer.arn
  iam_database_authentication_enabled = true
  db_subnet_group_name                = aws_db_subnet_group.pacer.name
  vpc_security_group_ids              = [aws_security_group.db.id]
  parameter_group_name                = aws_db_parameter_group.pacer.name
  publicly_accessible                 = false
  multi_az                            = true
  storage_encrypted                   = true
  kms_key_id                          = aws_kms_key.pacer.arn
  backup_retention_period             = 14
  backup_window                       = "20:30-21:30" # UTC = 02:00-03:00 IST, outside calling hours
  maintenance_window                  = "sun:21:30-sun:22:30"
  copy_tags_to_snapshot               = true
  deletion_protection                 = true
  skip_final_snapshot                 = false
  final_snapshot_identifier           = "${local.name}-db-final"
  auto_minor_version_upgrade          = true
  performance_insights_enabled        = true
  performance_insights_kms_key_id     = aws_kms_key.pacer.arn
  enabled_cloudwatch_logs_exports     = ["postgresql"]
  monitoring_interval                 = 60
  monitoring_role_arn                 = aws_iam_role.rds_monitoring.arn
}

data "aws_iam_policy_document" "rds_monitoring_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["monitoring.rds.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "rds_monitoring" {
  name               = "${local.name}-rds-monitoring"
  assume_role_policy = data.aws_iam_policy_document.rds_monitoring_assume.json
}

resource "aws_iam_role_policy_attachment" "rds_monitoring" {
  role       = aws_iam_role.rds_monitoring.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonRDSEnhancedMonitoringRole"
}

# ---------------------------------------------------------------- secrets (values set out-of-band, never in Terraform)
resource "aws_secretsmanager_secret" "vendor_api_key" {
  name        = "${local.name}/vendor-api-key"
  description = "Telephony vendor API key. Set with `aws secretsmanager put-secret-value` after rotation; not in state."
  kms_key_id  = aws_kms_key.pacer.arn
}

# ---------------------------------------------------------------- dial queue
# The queue carries borrower ids only (no PII) and is a HINT: the DB claim decides whether a call happens, so a
# duplicate or redelivered message is rejected by the claim. Visibility (960 s) > dial timeout (600 s) + rate wait
# (65 s) + channel/claim waits, so a message is not redelivered while its call is in progress. Retention 1 h: the
# scheduler re-enqueues due borrowers when its 20-min enqueue lease expires, so older messages are only stale.
resource "aws_sqs_queue" "dial_dlq" {
  name                      = "${local.name}-dial-dlq"
  message_retention_seconds = 1209600 # 14 days for investigation
  kms_master_key_id         = aws_kms_key.pacer.arn
}

resource "aws_sqs_queue" "dial_queue" {
  name                       = "${local.name}-dial-queue"
  visibility_timeout_seconds = 960
  message_retention_seconds  = 3600
  receive_wait_time_seconds  = 20 # long polling
  kms_master_key_id          = aws_kms_key.pacer.arn
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dial_dlq.arn
    maxReceiveCount     = 5
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "dial_dlq" {
  queue_url = aws_sqs_queue.dial_dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.dial_queue.arn]
  })
}

# ---------------------------------------------------------------- logs (PII-free since CP3; retention bounded)
resource "aws_cloudwatch_log_group" "pacer" {
  name              = local.log_group
  retention_in_days = 30 # operational logs only; audit trail lives in the DB (call_attempts) / S3 archive
  kms_key_id        = aws_kms_key.pacer.arn
}

# ---------------------------------------------------------------- IAM: execution role (ECS agent) vs task role (app)
data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${local.name}-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "execution_managed" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy" # ECR pull + logs
}

data "aws_iam_policy_document" "execution_secrets" {
  statement {
    sid       = "ReadInjectedSecrets"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.vendor_api_key.arn, aws_db_instance.pacer.master_user_secret[0].secret_arn]
  }
  statement {
    sid       = "DecryptInjectedSecrets"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.pacer.arn]
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  name   = "inject-secrets"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets.json
}

resource "aws_iam_role" "task" {
  name               = "${local.name}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

data "aws_iam_policy_document" "task" {
  statement {
    sid       = "DialQueue"
    actions   = ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes"]
    resources = [aws_sqs_queue.dial_queue.arn]
  }
  statement {
    sid       = "QueueEncryption"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.pacer.arn]
  }
  statement {
    sid       = "OwnTaskScaleInProtection" # CP4 lifecycle: protect while calls are in flight
    actions   = ["ecs:UpdateTaskProtection", "ecs:GetTaskProtection"]
    resources = ["arn:${local.partition}:ecs:${var.region}:${local.account_id}:task/${aws_ecs_cluster.voiz.name}/*"]
  }
  statement {
    sid       = "DatabaseIamAuth"
    actions   = ["rds-db:connect"]
    resources = ["arn:${local.partition}:rds-db:${var.region}:${local.account_id}:dbuser:${aws_db_instance.pacer.resource_id}/pacer_app"]
  }
  statement {
    sid       = "EcsExecForDrain" # operator drain trigger during deploys (touch /tmp/pacer-drain)
    actions   = ["ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel", "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"]
    resources = ["*"] # these actions do not support resource-level permissions
  }
}

resource "aws_iam_role_policy" "task" {
  name   = "pacer-app"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task.json
}

# ---------------------------------------------------------------- ECS
resource "aws_ecs_cluster" "voiz" {
  name = "voiz"
  setting {
    name  = "containerInsights"
    value = "enabled"
  }
  configuration {
    execute_command_configuration {
      kms_key_id = aws_kms_key.pacer.arn
      logging    = "OVERRIDE" # audit every ECS Exec session (deploy drain) to the encrypted log group
      log_configuration {
        cloud_watch_log_group_name     = aws_cloudwatch_log_group.pacer.name
        cloud_watch_encryption_enabled = true
      }
    }
  }
}

resource "aws_ecs_task_definition" "pacer" {
  family                   = local.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512  # I/O-bound asyncio service; headroom for 40 calls + health probes (not load-tested)
  memory                   = 1024 # SQLite stand-in in memory today; Postgres adapter needs far less
  task_role_arn            = aws_iam_role.task.arn
  execution_role_arn       = aws_iam_role.execution.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  volume {
    name = "tmp" # writable scratch for the health status / drain files; root filesystem is read-only
  }

  container_definitions = jsonencode([{
    name                   = "pacer"
    image                  = var.image
    essential              = true
    user                   = "10001"
    readonlyRootFilesystem = true
    stopTimeout            = 120 # Fargate maximum; the app drains for DRAIN_DEADLINE_S (100 s) first
    linuxParameters        = { initProcessEnabled = true }
    mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]
    environment = [
      { name = "MAX_CONCURRENCY", value = tostring(var.trunk_channels) },
      { name = "TRUNK_CHANNELS", value = tostring(var.trunk_channels) },
      { name = "RUN_SCHEDULER", value = "true" },
      { name = "DRAIN_DEADLINE_S", value = "100" },
      { name = "REQUIRE_TASK_PROTECTION", value = "true" },
      { name = "PACER_HEALTH_FILE", value = "/tmp/pacer-health.json" },
      { name = "PACER_DRAIN_FILE", value = "/tmp/pacer-drain" },
      { name = "STALL_ALERT_S", value = "300" },
      { name = "DB_HOST", value = aws_db_instance.pacer.address },
      { name = "DB_NAME", value = "pacer" },
      { name = "DB_SSLMODE", value = "verify-full" },
      { name = "SQS_QUEUE_URL", value = aws_sqs_queue.dial_queue.url },
    ]
    secrets = [
      { name = "VENDOR_API_KEY", valueFrom = aws_secretsmanager_secret.vendor_api_key.arn },
      { name = "DB_USER", valueFrom = "${aws_db_instance.pacer.master_user_secret[0].secret_arn}:username::" },
      { name = "DB_PASSWORD", valueFrom = "${aws_db_instance.pacer.master_user_secret[0].secret_arn}:password::" },
    ]
    healthCheck = {
      command     = ["CMD", "python", "-m", "pacer.health"]
      interval    = 30
      timeout     = 5
      retries     = 3
      startPeriod = 60
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.pacer.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "pacer"
        mode                  = "non-blocking"
        max-buffer-size       = "4m"
      }
    }
  }])
}

resource "aws_ecs_service" "pacer" {
  name                   = local.name
  cluster                = aws_ecs_cluster.voiz.id
  task_definition        = aws_ecs_task_definition.pacer.arn
  launch_type            = "FARGATE"
  enable_execute_command = true # used only for the deploy drain trigger
  propagate_tags         = "SERVICE"

  # ONE active dialer. The application's claim/budget logic is correct across processes only when they share one
  # Postgres database; this repo still runs an in-memory SQLite stand-in per task (no Postgres/SQS adapters yet).
  # Two tasks today would each believe they own all 40 channels and 30 starts/min (the 24-Nov failure mode).
  # Raise desired_count (for HA, not throughput) only after the shared-store adapters exist.
  desired_count = 1

  # No overlap between old and new task during a deploy (two dialers never run at once). The old task must drain
  # first: see infra/README.md "Deploy procedure". Cost: a short dialing gap per deploy, preferred over double dials.
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = var.app_subnet_ids
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = false
  }
}

# No aws_appautoscaling_* resources: capacity is the trunk (40 channels, 30 starts/min), not CPU. See infra/README.md.

# ---------------------------------------------------------------- alarms (log metric filters on emitted events)
resource "aws_sns_topic" "alerts" {
  name              = "${local.name}-alerts"
  kms_master_key_id = aws_kms_key.pacer.arn
}

resource "aws_sns_topic_subscription" "oncall" {
  count     = var.alarm_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

locals {
  log_metrics = {
    VendorRejected    = "\"event=vendor_rejected\""
    DispatchStall     = "\"event=dispatch_stall\""
    UncertainOutcomes = "?\"event=worker_error\" ?\"event=call_unknown\" ?\"event=quarantined\" ?\"event=claims_quarantined\" ?\"event=channel_held_for_reconciliation\" ?\"event=protection_required_failed\" ?\"unhandled error\""
  }
}

resource "aws_cloudwatch_log_metric_filter" "events" {
  for_each       = local.log_metrics
  name           = "${local.name}-${each.key}"
  log_group_name = aws_cloudwatch_log_group.pacer.name
  pattern        = each.value
  metric_transformation {
    name          = each.key
    namespace     = local.metrics_ns
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "vendor_429_storm" {
  alarm_name          = "${local.name}-vendor-429-storm"
  alarm_description   = "Vendor rejected >= 10 call starts in 5 min (normal: < 1 per 5 min). Check trunk budget config, task count, vendor limits."
  namespace           = local.metrics_ns
  metric_name         = "VendorRejected"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 10
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  depends_on          = [aws_cloudwatch_log_metric_filter.events]
}

resource "aws_cloudwatch_metric_alarm" "dispatch_stall" {
  alarm_name          = "${local.name}-dispatch-stall"
  alarm_description   = "In window, eligible work and free channels, but no call started for 5 min (app event). Check vendor status, worker errors, DB."
  namespace           = local.metrics_ns
  metric_name         = "DispatchStall"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  depends_on          = [aws_cloudwatch_log_metric_filter.events]
}

resource "aws_cloudwatch_metric_alarm" "uncertain_outcomes" {
  alarm_name          = "${local.name}-uncertain-outcomes"
  alarm_description   = "Worker error, unknown call outcome, quarantine, channel held for reconciliation or protection failure. Reconcile against vendor CDRs before any redial."
  namespace           = local.metrics_ns
  metric_name         = "UncertainOutcomes"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  depends_on          = [aws_cloudwatch_log_metric_filter.events]
}

resource "aws_cloudwatch_metric_alarm" "pacer_not_running" {
  alarm_name          = "${local.name}-not-running"
  alarm_description   = "No running pacer task for 3 min (crash loop, failed deploy, unhealthy task replaced)."
  namespace           = "ECS/ContainerInsights"
  metric_name         = "RunningTaskCount"
  dimensions          = { ClusterName = aws_ecs_cluster.voiz.name, ServiceName = aws_ecs_service.pacer.name }
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "dial_dlq" {
  alarm_name          = "${local.name}-dial-dlq"
  alarm_description   = "Dial messages failed 5 receives. Inspect, fix, then redrive (messages hold borrower ids only)."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.dial_dlq.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

output "dial_queue_url" { value = aws_sqs_queue.dial_queue.url }
output "db_endpoint" { value = aws_db_instance.pacer.address }
output "alerts_topic_arn" { value = aws_sns_topic.alerts.arn }
