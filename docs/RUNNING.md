# Running TerritoryLens

Prerequisites: Docker Desktop (or Docker Engine with the Compose plugin) running, and Git. Nothing else is installed on the host; Python, uv, Node, pnpm and make all live in the `toolbox` container.

## Windows (PowerShell)

```powershell
git clone <repo-url> TerritoryLens
cd TerritoryLens
Copy-Item .env.example .env
docker compose -f infra/compose/compose.yaml build toolbox
powershell -File scripts/tl.ps1 verify-unit
```

## Linux / macOS

```sh
git clone <repo-url> TerritoryLens
cd TerritoryLens
cp .env.example .env
docker compose -f infra/compose/compose.yaml build toolbox
scripts/tl.sh verify-unit
```

Expected: all unit tests pass (decision-core oracle and golden scenario tests included) and the command exits 0. The first run builds the image and pulls PostgreSQL 17, so it takes a few minutes. If a registry download fails with `failed to copy`, run the command again.

Other targets use the same wrapper, for example `scripts/tl.sh lint typecheck`, or `verify` for everything. Run `docker compose -f infra/compose/compose.yaml down` to stop PostgreSQL (`down -v` also deletes its data).

## Coming in later steps

- `demo` (seeded local product): placeholder, added in B5. Today it only prints a message.
- `verify-e2e` (browser tests): placeholder, added in B5.
- kind smoke test (`smoke-k8s`): not yet implemented.
