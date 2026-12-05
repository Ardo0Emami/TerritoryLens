#!/bin/sh
# Run make targets inside the toolbox container: scripts/tl.sh verify-unit
# Browser tests (verify-e2e, and the last step of verify) run on the host via scripts/e2e.sh.
cd "$(dirname "$0")/.." || exit 1
case "$1" in smoke-k8s) exec sh scripts/k8s_smoke_host.sh up ;; smoke-k8s-down) exec sh scripts/k8s_smoke_host.sh down ;; release-k8s) exec sh scripts/k8s_smoke_host.sh release ;; esac
case "$1" in smoke-import) exec sh scripts/smoke_import.sh ;; esac
case "$1" in demo|demo-stop|demo-reset|demo-replay) exec sh scripts/demo.sh "$1" ;; esac
e2e=0; perf=0; targets=""
for a in "$@"; do
  case "$a" in
    ac05-perf) perf=1 ;;
    verify-e2e) e2e=1 ;;
    verify) e2e=1; targets="$targets lint typecheck verify-unit verify-int web-check" ;;
    *) targets="$targets $a" ;;
  esac
done
if [ -n "$targets" ]; then
  # shellcheck disable=SC2086
  docker compose -f infra/compose/compose.yaml run --rm --build toolbox make $targets || exit $?
fi
[ "$perf" = 1 ] && { sh scripts/e2e.sh perf || exit $?; }
[ "$e2e" = 1 ] && exec sh scripts/e2e.sh
exit 0
