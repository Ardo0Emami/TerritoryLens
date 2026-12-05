# Host-side: scripts/tl.ps1 smoke-k8s | smoke-k8s-down | release-k8s   (kind cluster tl-kind)
param([Parameter(Mandatory)][ValidateSet('up', 'release', 'down')][string]$Cmd)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
docker build -q -t tl-k8s -f infra/docker/k8s.Dockerfile infra/docker | Out-Null
if ($LASTEXITCODE) { exit $LASTEXITCODE }
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "${PWD}:/work" tl-k8s sh scripts/k8s_smoke.sh $Cmd
exit $LASTEXITCODE
