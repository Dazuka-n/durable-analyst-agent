# API image. Build context is the repo root:
#   docker build -f infra/docker/Dockerfile -t durable-analyst-api .
# Multi-stage: uv resolves the locked deps in the builder, runtime gets only the venv + src.

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Deps only, no project install: the layer stays cached across src/ edits and the build
# does not need README.md (hatchling reads it). src/ goes on PYTHONPATH instead.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.15-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src \
    HOST=0.0.0.0 PORT=8000
RUN useradd --system --uid 10001 --no-create-home app
WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv /app/.venv
COPY --chown=app:app src ./src
COPY --chown=app:app migrations ./migrations
USER app
EXPOSE 8000
# slim has no curl; stdlib is enough for a liveness probe.
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8000')).read()" || exit 1
CMD ["python", "-m", "durable_analyst"]
