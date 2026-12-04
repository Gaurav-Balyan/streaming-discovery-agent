# Agent B (Streaming Discovery Agent) as a container image (Phase 8b).
# Runs in Azure Container Apps behind its HTTPS ingress, or locally:
#   docker build -t streaming-discovery-agent .
#   docker run --rm -p 127.0.0.1:8010:8010 --env-file .env -e DISCOVERY_PUBLIC_URL=http://127.0.0.1:8010 streaming-discovery-agent
# Only the runtime goes in: no tests, evals, logs, .env or local state (.dockerignore).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN grep -v '^pytest' requirements.txt > /tmp/requirements.txt \
 && pip install -r /tmp/requirements.txt \
 && rm /tmp/requirements.txt

COPY discovery_agent/ discovery_agent/
COPY config/ config/
COPY schemas/ schemas/

# Not root. The catalog cache + circuit breaker live in .state (lost on a restart: a cache, not data).
RUN useradd --create-home --uid 10001 agent && mkdir -p /app/.state && chown agent /app/.state
USER agent

# Inside the container it listens on every interface; config.check_host() allows that only with an https
# DISCOVERY_PUBLIC_URL (Azure) or http://127.0.0.1:<port> (a local test). Request lines go to stdout.
ENV DISCOVERY_HOST=0.0.0.0 \
    DISCOVERY_PORT=8010 \
    REQUEST_LOG=- \
    STATE_DIR=/app/.state
EXPOSE 8010

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/healthz', timeout=3)"

CMD ["python", "-m", "discovery_agent"]
