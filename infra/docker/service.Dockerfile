# One image per Python service from the same file: --build-arg PACKAGE=tl-api|tl-worker|tl-crm-mock.
# Workspace packages install editable under /app, so seed/mock fixtures resolve at /app/tests/fixtures.
# Build context: the repo root. No secrets or env values are baked in; config is runtime-only.
FROM python:3.12.16-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /usr/local/bin/uv
ARG PACKAGE
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY packages packages
COPY services services
COPY pipelines pipelines
RUN uv sync --frozen --no-dev --package "${PACKAGE}"

FROM python:3.12.16-slim-bookworm
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin tl
WORKDIR /app
COPY --from=build /app /app
COPY tests/fixtures tests/fixtures
ARG RELEASE=dev
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TL_RELEASE=${RELEASE}
USER 10001
