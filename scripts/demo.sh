#!/bin/sh
# Host-side demo control (compose cannot be driven from inside the toolbox): scripts/tl.sh demo|demo-stop|demo-reset|demo-replay
set -e
cd "$(dirname "$0")/.."
C="docker compose -f infra/compose/compose.yaml"
U=http://127.0.0.1:8080
up() {
  $C up -d --build web dispatcher simulator
  until curl -sf $U/readyz >/dev/null; do sleep 2; done
  curl -sf -XPOST $U/_demo/${1:-seed} >/dev/null
}
case "$1" in
  demo|demo-reset)
    if [ "$1" = demo ]; then up seed; else up reset; fi
    echo "TerritoryLens demo: $U"
    echo "Principals (pick one in the UI, or send X-Demo-Principal): rep-north, op-north, rep-south, op-south, rep-unassigned, no-membership"
    echo "Seeded: Monday 2026-01-05 snapshot. Run 'demo-replay' to walk the golden timeline." ;;
  demo-stop) $C down ;;
  demo-replay)
    up reset
    $C run --rm --no-deps toolbox uv run python scripts/demo_replay.py ;;
  *) echo "usage: demo.sh demo|demo-stop|demo-reset|demo-replay" >&2; exit 2 ;;
esac
