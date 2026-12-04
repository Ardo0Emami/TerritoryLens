# Run make targets inside the toolbox container: scripts/tl.ps1 verify-unit
Set-Location (Join-Path $PSScriptRoot '..')
docker compose -f infra/compose/compose.yaml run --rm --build toolbox make @args
exit $LASTEXITCODE
