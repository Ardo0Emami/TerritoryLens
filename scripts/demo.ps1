# Host-side demo control: scripts/tl.ps1 demo|demo-stop|demo-reset|demo-replay
param([Parameter(Mandatory)][string]$Cmd)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$c = @('compose', '-f', 'infra/compose/compose.yaml')
$u = 'http://127.0.0.1:8080'
function Step { & $args[0] @($args | Select-Object -Skip 1); if ($LASTEXITCODE) { exit $LASTEXITCODE } }
function Up($what) {
  Step docker @c up -d --build web dispatcher simulator
  do { Start-Sleep 2; try { $ok = (Invoke-WebRequest -UseBasicParsing "$u/readyz").StatusCode -eq 200 } catch { $ok = $false } } until ($ok)
  Invoke-WebRequest -UseBasicParsing -Method Post "$u/_demo/$what" | Out-Null
}
switch ($Cmd) {
  { $_ -in 'demo', 'demo-reset' } {
    Up $(if ($Cmd -eq 'demo') { 'seed' } else { 'reset' })
    "TerritoryLens demo: $u"
    'Principals (pick one in the UI, or send X-Demo-Principal): rep-north, op-north, rep-south, op-south, rep-unassigned, no-membership'
    "Seeded: Monday 2026-01-05 snapshot. Run 'demo-replay' to walk the golden timeline."
  }
  'demo-stop' { Step docker @c down }
  'demo-replay' { Up 'reset'; Step docker @c run --rm --no-deps toolbox uv run python scripts/demo_replay.py }
  default { Write-Error 'usage: demo.ps1 demo|demo-stop|demo-reset|demo-replay'; exit 2 }
}
