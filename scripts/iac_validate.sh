#!/bin/sh
# terraform fmt -check + init -backend=false + validate for every module and the disposable env, in
# the pinned Docker Hub image. Never touches a backend or credentials. Works from the host or the
# toolbox (the toolbox shares its /work mount via --volumes-from; the host bind-mounts the repo).
set -e
cd "$(dirname "$0")/.."
IMG=hashicorp/terraform:1.9.8
if [ -n "$HOSTNAME" ] && [ -f /.dockerenv ] && [ -d /work ]; then M="--volumes-from $HOSTNAME"; else M="-v $(pwd):/work"; fi
T() { docker run --rm $M -w /work/infra/terraform "$@"; }
T "$IMG" fmt -check -recursive -diff
# the root loads every module, so one validate covers them all (TF_DATA_DIR keeps .terraform/ out of git)
docker run --rm $M -w /work/infra/terraform/envs/disposable -e TF_DATA_DIR=/tmp/tfdata --entrypoint sh "$IMG"   -c "terraform init -backend=false -input=false >/dev/null && terraform validate"
