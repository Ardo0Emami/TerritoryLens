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
`make demo` · `make verify` · `make verify-unit|verify-int|verify-e2e` · PowerShell mirrors in `scripts/*.ps1`.

## Reporting
Each AC is `PASS`, `FAIL` or `UNRUN` with command and evidence path in `docs/implementation-status.md`. No cloud provisioning, live credentials or GitHub publication without explicit authorization.
