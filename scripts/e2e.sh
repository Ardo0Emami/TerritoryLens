#!/bin/sh
# Browser tests need sibling compose services, so this runs on the host (the toolbox cannot bind-mount the repo).
set -e
# usage: e2e.sh [perf]  (perf = AC-05 10,000-provider run, writes evidence/ac05/ac05-perf.json)
cd "$(dirname "$0")/.."
C="docker compose -f infra/compose/compose.yaml"
$C up -d --build web dispatcher simulator
until curl -sf http://127.0.0.1:8080/readyz >/dev/null; do sleep 2; done
curl -sf -XPOST http://127.0.0.1:8080/_demo/reset >/dev/null
$C run --rm --no-deps toolbox sh -c "cd web && pnpm install --frozen-lockfile >/dev/null && cd .. && BULK_COUNT=${BULK_COUNT:-60} uv run python tests/e2e/bulk_seed.py"
mkdir -p evidence
if [ "$1" = perf ]; then
  $C --profile e2e run --rm -e AC05_PERF=1 -e BULK_COUNT=10000 playwright npx playwright test ac05-perf
  curl -sf -XPOST http://127.0.0.1:8080/_demo/reset >/dev/null
else
  $C --profile e2e run --rm playwright
fi
