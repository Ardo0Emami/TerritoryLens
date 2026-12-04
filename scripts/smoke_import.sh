#!/bin/sh
# Host-side: scripts/tl.sh smoke-import (LocalStack + crm_mock from Compose, real worker process)
cd "$(dirname "$0")/.." || exit 1
docker compose -f infra/compose/compose.yaml up -d --wait crm_mock localstack || exit $?
exec docker compose -f infra/compose/compose.yaml run --rm --build toolbox uv run python scripts/smoke_import.py
