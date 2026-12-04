# TerritoryLens

Synthetic territory planner for life-sciences field ops. Spec: `docs/TerritoryLens-Claude-Code-Specification.md`. Design (source of truth): `docs/architecture/` — start at `00-index-and-conventions.md` (canonical names, accepted decisions, env switching) and `14-implementation-plan.md` (work packages). Handoff: `docs/implementation-status.md`.

## Owner rules (always)
- Coding subagents invoke the `ponytail:ponytail` skill; UI work also invokes `frontend-design:frontend-design`.
- Unit tests test behaviour, not implementation details. Oracles use hand-calculated literals.
- No AWS/Snowflake yet: local adapters by default; switching to production is `.env` only — no code change, no rebuild. All adapters ship in the same image.
- Commit only after the change passes its tests. Commit messages never mention AI, Claude, or co-authors.

## Durable engineering rules
- `tl_decision` is pure: stdlib only, no I/O, no clock; integer basis-point arithmetic; inputs carry `as_of`, `eval_time`, `known_cut`.
- All instants UTC. Every tenant table leads with `tenant_id` and has RLS; app roles are non-owner `NOBYPASSRLS`; tenant set per transaction.
- No ORM sessions in commit paths; no network I/O inside DB transactions.
- Demo identity, fault, clock and reset controls exist only when `APP_ENV` is `demo` or `test`.
- New names go into doc 00 before use. Never hardcode secrets.

## Commands
Host needs only Docker + Git. Every target runs inside the `toolbox` container (Python 3.12, uv, Node 22, pnpm, GNU make): `scripts/tl.ps1 <target>` (Windows) or `./scripts/tl.sh <target>`, e.g. `demo`, `verify`, `verify-unit`, `verify-int`, `verify-e2e`. Run guide: `docs/RUNNING.md` (keep it current with every step).

## Reporting
Each AC is `PASS`, `FAIL` or `UNRUN` with command and evidence path in `docs/implementation-status.md`. Every commit is pushed to `origin` (https://github.com/Ardo0Emami/TerritoryLens). The spec and `docs/architecture/14-implementation-plan.md` stay untracked. No cloud provisioning or live credentials without explicit authorization.
