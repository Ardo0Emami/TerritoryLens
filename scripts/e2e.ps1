# Browser tests need sibling compose services, so this runs on the host (the toolbox cannot bind-mount the repo).
# usage: e2e.ps1 [perf]  (perf = AC-05 10,000-provider run, writes evidence/ac05/ac05-perf.json)
param([string]$Mode = '')
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
function Step { & $args[0] @($args | Select-Object -Skip 1); if ($LASTEXITCODE) { exit $LASTEXITCODE } }
$c = @('compose', '-f', 'infra/compose/compose.yaml')
Step docker @c up -d --build web dispatcher simulator
do { Start-Sleep 2; try { $ok = (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8080/readyz).StatusCode -eq 200 } catch { $ok = $false } } until ($ok)
Invoke-WebRequest -UseBasicParsing -Method Post http://127.0.0.1:8080/_demo/reset | Out-Null
$n = if ($Mode -eq 'perf') { 10000 } else { 60 }
Step docker @c run --rm --no-deps toolbox sh -c "cd web && pnpm install --frozen-lockfile >/dev/null && cd .. && BULK_COUNT=$n uv run python tests/e2e/bulk_seed.py"
New-Item -ItemType Directory -Force evidence | Out-Null
if ($Mode -eq 'perf') {
  Step docker @c --profile e2e run --rm -e AC05_PERF=1 -e BULK_COUNT=10000 playwright npx playwright test ac05-perf
  Invoke-WebRequest -UseBasicParsing -Method Post http://127.0.0.1:8080/_demo/reset | Out-Null
} else { Step docker @c --profile e2e run --rm playwright }
