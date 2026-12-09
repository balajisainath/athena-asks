# Athena Asks - news mentor. Works with Docker and Podman (use `podman build --format docker` to keep HEALTHCHECK).
#   podman build --format docker -t localhost/news-mentor:dev .
#   podman build --format docker --build-arg EXTRAS="anthropic azure" -t nmcrprod.azurecr.io/news-mentor:1.0 .
# Fully qualified image names so Podman never prompts for a registry. Pin UV_IMAGE to a version for releases.
ARG PYTHON_IMAGE=docker.io/library/python:3.12-slim
ARG UV_IMAGE=ghcr.io/astral-sh/uv:latest

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
# Optional provider/secret-backend extras: anthropic, azure, aws, redis (space separated).
ARG EXTRAS="anthropic"
COPY pyproject.toml uv.lock ./
RUN set -eu; flags=""; for e in $EXTRAS; do flags="$flags --extra $e"; done; \
    uv sync --frozen --no-dev --no-install-project $flags
COPY app ./app
COPY config ./config
COPY context_packs ./context_packs
COPY web ./web

FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="athena-asks" \
      org.opencontainers.image.description="Socratic news mentor for 14-18 year olds (FastAPI)"
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin mentor
WORKDIR /app
COPY --from=build --chown=10001:10001 /app /app
# APP_ENV=container: secrets are files under /run/secrets (podman/docker secrets, K8s secret volumes).
ENV PATH="/app/.venv/bin:${PATH}" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 APP_ENV=container
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]
# One worker: sessions live in memory unless sessions.backend=redis. Scale out with Redis, not workers.
# No uvicorn access log: request paths contain session ids. The app logs one content-free line per turn instead.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--no-access-log"]
