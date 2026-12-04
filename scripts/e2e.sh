#!/bin/sh
# Browser tests need sibling compose services, so this runs on the host (the toolbox cannot bind-mount the repo).
set -e
cd "$(dirname "$0")/.."
C="docker compose -f infra/compose/compose.yaml"
$C up -d --build web
until curl -sf http://127.0.0.1:8080/readyz >/dev/null; do sleep 2; done
curl -sf -XPOST http://127.0.0.1:8080/_demo/reset >/dev/null
$C run --rm --no-deps toolbox sh -c "cd web && pnpm install --frozen-lockfile >/dev/null && cd .. && uv run python tests/e2e/bulk_seed.py"
$C --profile e2e run --rm playwright
