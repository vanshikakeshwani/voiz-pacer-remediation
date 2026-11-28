# VOIZ pacer runtime image (stdlib service + IANA tz data).
# Pinned minor/patch base; in CI pin by digest too (FROM python:3.12.8-slim-bookworm@sha256:<digest>) and push to an
# ECR repository with IMMUTABLE tags; the ECS task definition then references the image digest (infra/main.tf).
FROM python:3.12.8-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PACER_HEALTH_FILE=/tmp/pacer-health.json \
    PACER_DRAIN_FILE=/tmp/pacer-drain

WORKDIR /app

# Only runtime dependency: tzdata, so ZoneInfo("Asia/Kolkata") never depends on OS packages (slim images and
# Windows hosts may lack /usr/share/zoneinfo). Tests (pytest) are not installed in the runtime image.
COPY requirements-runtime.txt .
RUN pip install --no-cache-dir -r requirements-runtime.txt

# Application code only (see .dockerignore: no .env, tests, bench, logs, infra, VCS metadata).
COPY pacer/ ./pacer/

# Unprivileged user. /tmp (world-writable; mounted as a volume when the root FS is read-only) holds the health
# status and drain files.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin pacer
USER 10001

# Mirrors the ECS task-definition health check; exit 1 only when the process/loops are stuck (see pacer/health.py).
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD ["python", "-m", "pacer.health"]

# Exec form: python receives SIGTERM directly and pacer.lifecycle drains. ECS also sets initProcessEnabled (tini).
STOPSIGNAL SIGTERM
ENTRYPOINT ["python", "-m", "pacer.main"]
