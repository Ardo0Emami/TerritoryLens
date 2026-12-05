#!/bin/sh
# Runs INSIDE the tl-k8s tools container (scripts/k8s_smoke.ps1 | k8s_smoke.sh start it on the host):
#   up        kind cluster tl-kind, images, kind overlay, migrate, readyz, snapshot+audit Jobs, rank 3
#   release   api v1 -> v2 -> `kubectl rollout undo` -> v1 serving (needs `up` first)
#   down      delete the cluster
# Idempotent: reuses the cluster and the Secret; batch Jobs are deleted and recreated each run.
set -eu
CL=tl-kind
OV=infra/k8s/overlays/kind
EV=evidence/smoke-k8s
K="kubectl --context kind-$CL"
cd /work

connect() {
  docker network connect kind "$(hostname)" 2>/dev/null || true
  kind export kubeconfig --name "$CL" --internal >/dev/null
}

build() { # name package tag
  docker build -q -t "$1:$3" --build-arg "PACKAGE=$2" --build-arg "RELEASE=$3" -f infra/docker/service.Dockerfile . >/dev/null
}

rand() { tr -dc 'a-z0-9' </dev/urandom | head -c 24; }

runjob() { # patch suspend=false, wait for completion, keep the log as evidence
  $K patch "job/$1" --type merge -p '{"spec":{"suspend":false}}' >/dev/null
  i=0
  until [ "$($K get "job/$1" -o jsonpath='{.status.succeeded}')" = 1 ]; do
    [ "$($K get "job/$1" -o jsonpath='{.status.conditions[?(@.type=="Failed")].status}')" = True ] && { $K logs "job/$1" --tail=40; echo "job $1 failed" >&2; exit 1; }
    i=$((i + 1)); [ "$i" -gt 240 ] && { echo "job $1 timed out" >&2; exit 1; }
    sleep 3
  done
  $K logs "job/$1" >"$EV/$1.log"
  echo "job/$1 complete"
}

portfwd() {
  $K port-forward svc/api 18080:8080 >/dev/null 2>&1 &
  PF=$!
  trap 'kill $PF 2>/dev/null || true' EXIT
  i=0; until curl -sf http://127.0.0.1:18080/healthz >/dev/null; do i=$((i + 1)); [ "$i" -gt 30 ] && { echo "port-forward failed" >&2; exit 1; }; sleep 1; done
}

up() {
  mkdir -p "$EV"
  kind get clusters | grep -qx "$CL" || kind create cluster --name "$CL" --wait 180s
  connect
  build tl-api tl-api dev; build tl-worker tl-worker dev; build tl-crm-mock tl-crm-mock dev
  # only our images are loaded; postgres and localstack are pulled by the node
  # (kind load of multi-platform Hub images fails on Docker's containerd image store)
  kind load docker-image --name "$CL" tl-api:dev tl-worker:dev tl-crm-mock:dev >/dev/null
  if ! $K get secret tl-secrets >/dev/null 2>&1; then
    p=$(rand) # per-cluster random; the Secret never touches git
    $K create secret generic tl-secrets \
      --from-literal=POSTGRES_PASSWORD="$p" \
      --from-literal=DATABASE_URL="postgresql+psycopg://tl_app:$p@postgres:5432/tl" \
      --from-literal=WORKER_DATABASE_URL="postgresql+psycopg://tl_worker:$p@postgres:5432/tl" \
      --from-literal=MIGRATION_DATABASE_URL="postgresql+psycopg://tl_migrator:$p@postgres:5432/tl" \
      --from-literal=CURSOR_HMAC_KEYS="k1:$(rand)" \
      --from-literal=CRM_CLIENT_SECRET="$(rand)" \
      --from-literal=CRM_MOCK_CONTROL_TOKEN="$(rand)" \
      --from-literal=AWS_ACCESS_KEY_ID=test --from-literal=AWS_SECRET_ACCESS_KEY=test # LocalStack accepts any
  fi
  $K delete job migrate provision snapshot audit --ignore-not-found --wait >/dev/null
  $K apply -k "$OV" >/dev/null
  $K rollout status deploy/postgres deploy/localstack deploy/crm-mock --timeout=900s
  runjob migrate
  runjob provision
  # worker and dispatcher crashed while the database and queue did not exist yet: skip the backoff
  $K rollout restart deploy/worker deploy/dispatcher >/dev/null
  $K rollout status deploy/api deploy/worker deploy/dispatcher --timeout=300s
  portfwd
  curl -sf http://127.0.0.1:18080/readyz | tee "$EV/readyz.json"; echo
  curl -sf -XPOST http://127.0.0.1:18080/_demo/seed >/dev/null
  runjob snapshot
  runjob audit
  curl -sf http://127.0.0.1:18080/_demo/clock -H 'content-type: application/json' \
    -d '{"now":"2026-01-05T12:00:00Z","sync":true}' >/dev/null
  curl -sf -H 'X-Demo-Principal: rep-north' http://127.0.0.1:18080/v1/territories/north-1/recommendations >"$EV/recommendations.json"
  rank=$(jq -r '.items[] | select(.provider_id == 1042) | .rank' "$EV/recommendations.json")
  [ "$rank" = 3 ] || { echo "FAIL: provider 1042 rank is '$rank', want 3" >&2; exit 1; }
  echo "{\"status\":\"PASS\",\"provider_1042_rank\":3,\"snapshot_generation\":$(jq '.snapshot.generation' "$EV/recommendations.json")}" | tee "$EV/summary.json"
}

release() {
  connect
  id=$(date -u +%Y%m%dT%H%M%SZ); d=evidence/release/$id; mkdir -p "$d"
  build tl-api tl-api v1; build tl-api tl-api v2
  kind load docker-image --name "$CL" tl-api:v1 tl-api:v2 >/dev/null
  portfwd
  state() { printf '%s %s' "$($K get deploy/api -o jsonpath='{.spec.template.spec.containers[0].image}')" "$($K exec deploy/api -- printenv TL_RELEASE)"; }
  $K set image deploy/api api=tl-api:v1 >/dev/null; $K rollout status deploy/api --timeout=180s; v1=$(state)
  $K set image deploy/api api=tl-api:v2 >/dev/null; $K rollout status deploy/api --timeout=180s; v2=$(state)
  $K rollout undo deploy/api >/dev/null; $K rollout status deploy/api --timeout=180s
  after=$(state)
  # the port-forward targets the pod it started on: restart it so /readyz hits the rolled-back pod
  kill $PF; $K port-forward svc/api 18080:8080 >/dev/null 2>&1 & PF=$!; sleep 3
  ready=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18080/readyz)
  printf '{"unit":"api","deployed_v1":"%s","after_v2":"%s","after_undo":"%s","readyz":%s}\n' "$v1" "$v2" "$after" "$ready" | tee "$d/api.json"
  [ "$v1" = "tl-api:v1 v1" ] && [ "$v2" = "tl-api:v2 v2" ] && [ "$after" = "$v1" ] && [ "$ready" = 200 ] || { echo "FAIL: rollback did not restore v1" >&2; exit 1; }
  echo "rollback PASS"
}

down() { kind delete cluster --name "$CL"; }

"${1:?usage: k8s_smoke.sh up|release|down}"
