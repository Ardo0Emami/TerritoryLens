#!/bin/sh
# Run make targets inside the toolbox container: scripts/tl.sh verify-unit
cd "$(dirname "$0")/.." || exit 1
exec docker compose -f infra/compose/compose.yaml run --rm --build toolbox make "$@"
