# Browser tests need sibling compose services, so this runs on the host (the toolbox cannot bind-mount the repo).
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
function Step { & $args[0] @($args | Select-Object -Skip 1); if ($LASTEXITCODE) { exit $LASTEXITCODE } }
$c = @('compose', '-f', 'infra/compose/compose.yaml')
Step docker @c up -d --build web
do { Start-Sleep 2; try { $ok = (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8080/readyz).StatusCode -eq 200 } catch { $ok = $false } } until ($ok)
Invoke-WebRequest -UseBasicParsing -Method Post http://127.0.0.1:8080/_demo/reset | Out-Null
Step docker @c run --rm --no-deps toolbox sh -c 'cd web && pnpm install --frozen-lockfile >/dev/null && cd .. && uv run python tests/e2e/bulk_seed.py'
Step docker @c --profile e2e run --rm playwright
