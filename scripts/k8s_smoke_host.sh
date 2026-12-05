#!/bin/sh
# Host-side: scripts/tl.sh smoke-k8s | smoke-k8s-down | release-k8s   (kind cluster tl-kind)
set -e
cd "$(dirname "$0")/.."
docker build -q -t tl-k8s -f infra/docker/k8s.Dockerfile infra/docker >/dev/null
exec docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "$(pwd):/work" tl-k8s sh scripts/k8s_smoke.sh "$1"
