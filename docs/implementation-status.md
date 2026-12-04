# Implementation status
Updated: 2026-12-03T00:00:00Z · Commit: uncommitted · Gate: A (in progress)
## Next unresolved item
A1 scaffold done pending commit; next is A2 decision core (`scripts/tl.ps1 verify-unit`).
## Acceptance
| AC | Status | Command | Evidence |
| --- | --- | --- | --- |
| AC-01 | UNRUN | `uv run pytest packages/decision -m ac01` | UNRUN: not implemented yet |
| AC-02 | UNRUN | `make verify-int` | UNRUN: not implemented yet |
| AC-03 | UNRUN | `make verify-unit verify-int` | UNRUN: not implemented yet |
| AC-04 | UNRUN | `make verify` | UNRUN: not implemented yet |
| AC-05 | UNRUN | `pnpm -C web exec playwright test keyboard-journey axe` | UNRUN: not implemented yet |
| AC-06 | UNRUN | `make verify-int` | UNRUN: not implemented yet |
| AC-07 | UNRUN | `uv run pytest tests/integration -m ac07` | UNRUN: not implemented yet |
| AC-08 | UNRUN | `uv run pytest tests/integration -m ac08` | UNRUN: not implemented yet |
| AC-09 | UNRUN | `uv run pytest tests/integration -m ac09` | UNRUN: not implemented yet |
| AC-10 | UNRUN | `uv run pytest tests/integration -m ac10` | UNRUN: not implemented yet |
| AC-11 | UNRUN | `uv run pytest tests/integration -m ac11` | UNRUN: not implemented yet |
| AC-12 | UNRUN | `uv run pytest tests/pipelines -m ac12` | UNRUN: not implemented yet |
| AC-13 | UNRUN | `make verify-parity` | UNRUN: not implemented yet |
| AC-14 | UNRUN | `make verify-int` | UNRUN: not implemented yet |
| AC-15 | UNRUN | `uv run pytest tests/integration -m ac15` | UNRUN: not implemented yet |
| AC-16 | UNRUN | `uv run pytest -m ac16` | UNRUN: not implemented yet |
| AC-17 | UNRUN | `uv run pytest -m ac17` | UNRUN: not implemented yet |
| AC-18 | UNRUN | `make demo && make verify` | UNRUN: not implemented yet |
| AC-19 | UNRUN | `make smoke-k8s` | UNRUN: not implemented yet |
| AC-20 | UNRUN | `uv run pytest tests/e2e -m ac20` | UNRUN: not implemented yet |
| AC-21 | UNRUN | `TL_CLOUD_OK=1 make smoke-cloud` | UNRUN: not implemented yet |
| AC-22 | UNRUN | `make benchmark` | UNRUN: not implemented yet |
| AC-23 | UNRUN | `uv run python scripts/check_acceptance.py` | UNRUN: not implemented yet |
## Gates
A: in progress | B: not started | C: not started | D: not started | E: not started
## Decisions (material, one line each, link to ADR or doc)
- Toolchain runs only in the `toolbox` container (00 Toolchain decision); host needs Docker and Git.
## Environment notes (versions, ports, known local blockers)
- Pins: python 3.12, uv 0.9.5, node 22.11.0, pnpm 9.15.0, kind v0.25.0, docker CLI 27, postgres 17.2.
- Postgres published on 127.0.0.1:5432; Python venv lives in the container at /opt/venv.
- Run targets with `scripts/tl.ps1 <target>` (Windows) or `scripts/tl.sh <target>`.
## Resume
Prompt: "Resume from docs/implementation-status.md."
