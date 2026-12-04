# Host-side: scripts/tl.ps1 smoke-import (LocalStack + crm_mock from Compose, real worker process)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$c = @('compose', '-f', 'infra/compose/compose.yaml')
docker @c up -d --wait crm_mock localstack
if ($LASTEXITCODE) { exit $LASTEXITCODE }
docker @c run --rm --build toolbox uv run python scripts/smoke_import.py
exit $LASTEXITCODE
