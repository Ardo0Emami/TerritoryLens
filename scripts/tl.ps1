# Run make targets inside the toolbox container: scripts/tl.ps1 verify-unit
# Browser tests (verify-e2e, and the last step of verify) run on the host via scripts/e2e.ps1.
Set-Location (Join-Path $PSScriptRoot '..')
$e2e = $false
$perf = $false
$k8s = @{ 'smoke-k8s' = 'up'; 'smoke-k8s-down' = 'down'; 'release-k8s' = 'release' }
if ($k8s.ContainsKey($args[0])) { & (Join-Path $PSScriptRoot 'k8s_smoke.ps1') $k8s[$args[0]]; exit $LASTEXITCODE }
if ($args[0] -eq 'smoke-import') { & (Join-Path $PSScriptRoot 'smoke_import.ps1'); exit $LASTEXITCODE }
if ($args[0] -in 'demo', 'demo-stop', 'demo-reset', 'demo-replay') { & (Join-Path $PSScriptRoot 'demo.ps1') $args[0]; exit $LASTEXITCODE }
$targets = @(foreach ($a in $args) {
  if ($a -eq 'ac05-perf') { $perf = $true } elseif ($a -eq 'verify-e2e') { $e2e = $true } elseif ($a -eq 'verify') { $e2e = $true; 'lint'; 'typecheck'; 'verify-unit'; 'verify-int'; 'web-check' } else { $a }
})
if ($targets) {
  docker compose -f infra/compose/compose.yaml run --rm --build toolbox make @targets
  if ($LASTEXITCODE) { exit $LASTEXITCODE }
}
if ($perf) { & (Join-Path $PSScriptRoot 'e2e.ps1') perf; if ($LASTEXITCODE) { exit $LASTEXITCODE } }
if ($e2e) { & (Join-Path $PSScriptRoot 'e2e.ps1'); exit $LASTEXITCODE }
