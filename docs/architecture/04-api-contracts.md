# 04 · HTTP API contracts

## Purpose

Defines the HTTP surface of `tl_api`: how callers are authenticated and authorized, the error model, every endpoint's request/response shape and conflict cases, and the signed cursor and preview tokens. Implements spec §5 and the authN/Z part of §6. Names follow [00](00-index-and-conventions.md).

## Scope / non-goals

In scope: `/v1` routes, headers, errors, tokens, input bounds, OpenAPI generation and drift check. Not in scope: RLS DDL and tenancy tables (doc 02), decision/readiness semantics (03), commit transaction and outbox internals (06), simulation maths (09), briefing internals (10). Where this doc names a behaviour owned elsewhere it states only the HTTP-visible effect.

## 1. Authentication

One FastAPI dependency, `authenticate() -> Actor`, runs first on every route except `GET /healthz` and `GET /readyz`. `Actor = (principal_id, subject, issuer, auth_mode)`.

**Production (`APP_ENV=production`)**: `Authorization: Bearer <JWT>`.
- Signature verified against the issuer's JWKS (cached, refreshed on unknown `kid`, at most once per 60 s). Allowed algorithms: `RS256`, `ES256`. `none` and HS* are rejected.
- `iss` must be in `OIDC_ISSUERS` (exact match), `aud` must contain `OIDC_AUDIENCE`, `exp` required, `nbf` honoured, 60 s leeway.
- `sub` + `iss` map to `principals(issuer, subject)`. An unknown or disabled principal gets `401 unauthenticated` (never auto-provisioned).
- Any failure returns `401` with `WWW-Authenticate: Bearer` and code `unauthenticated` (single code, no oracle on which check failed; the reason is logged with `trace_id`).

**Local demo identity**: header `X-Demo-Principal: <key>` (resolves to `principals(issuer='demo', subject=<key>)`); accepted only if `APP_ENV in {demo, test}` **and** `DEMO_AUTH=enabled`. Hard guards:
- Startup: if `APP_ENV=production` and `DEMO_AUTH` is set to anything, or the demo dependency module is importable by the router factory, the process exits non-zero before binding a port. The demo dependency is only registered when both conditions hold; in production the header is ignored and the request fails normal OIDC (`401`).
- `GET /v1/me` returns `auth_mode: "demo"` so the UI shows a persistent "Local demo identity" banner.
- Demo keys resolve to fictitious seeded principals only; they gain no membership the DB does not hold.
- Non-production only, with the demo identity: `X-Eval-Time: <ISO-8601 Z>` overrides the preview `eval_time` (used by Playwright for the golden times). Ignored and logged as `400 invalid_request` in production.

Service roles (`svc_import`, `svc_snapshot`, `svc_delivery`) never use `/v1` except `POST /v1/snapshots/{territory_id}/rollback` (`svc_snapshot` or `operator`, §7.11).

## 2. Authorization pipeline

```mermaid
flowchart LR
  A[authenticate] --> B[open txn as tl_app]
  B --> C[resolve memberships server-side]
  C --> D{operation allowed for any membership?}
  D -- no --> F403[403 forbidden]
  D -- yes --> E[resolve resource inside tenant context]
  E -- not visible --> N404[404 not_found]
  E -- visible --> G[handler]
```

1. **Resolve membership server-side** on every request from `memberships` + `territory_assignments` (no claims in the token, no client-supplied tenant header, no cache across requests). Result: `AuthContext {principal_id, roles_by_tenant, territories_by_tenant}`.
2. **Operation check** (role only, no resource lookup): `rep` routes need a `rep` membership; `operator` routes need an `operator` membership. Failure is `403 forbidden`. This reveals nothing about resources.
3. **Tenant establishment**: tenant is derived server-side, never from the caller: the principal's single tenant (`principals.home_tenant_id`, Q2; migration `0002`). `tl_app` cannot read across tenants under RLS, so resources are never looked up globally: `territory_id`, `snapshot_ref`, `preview_ref` and other ids are resolved inside that tenant and are simply absent (`404`) elsewhere. `provider_id` is tenant-scoped (1042 exists in both tenants), so provider routes require a `snapshot_ref` (detail) or `territory_id` (preview) within the actor's tenant.
4. `SET LOCAL app.tenant_id` (transaction-local) then query as `tl_app` under RLS. The explicit `tenant_id` predicate stays in every query; RLS is the backstop.
5. **Scope check**: the resource's territory/brand must be in the actor's assignments. Failure is `404 not_found` (see §4).
6. **Re-check points** (the same `authorize(ctx, action, resource)` function at each): every list page (including cursor continuation), detail read, preview, commit (inside the transaction, doc 06), decision read, simulation/job result read, **idempotent replay** (the stored result is returned only if the actor is still authorized for it), and every cache hit (HTTP `Cache-Control: private, no-store`; server-side caches key on `principal_id` + tenant and run steps 1-5 before serving).

## 3. Conventions

| Item | Rule |
| --- | --- |
| Base path | `/v1`; JSON `application/json; charset=utf-8`; unknown request fields rejected (`extra=forbid`) |
| Times | ISO-8601 UTC with `Z`; rank/score are integers; features and weights are basis-point integers |
| IDs | territory: text (`north-1`, doc 00); decision/simulation: UUID strings; `provider_id`: integer; `*_ref`, cursors: opaque strings |
| Idempotency | `Idempotency-Key` header on `POST /v1/decisions` (both actions) |
| Request ID | see §9 |
| Caching | all responses `Cache-Control: private, no-store` |

## 4. Error envelope and catalog

```json
{ "error": { "code": "dependency_changed", "message": "Policy changed since preview.",
             "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736", "details": { "changed": ["policy_version"] } } }
```

`code` is stable and machine-readable; `message` is human text safe to display (never echoes secrets, SQL, or other tenants' data); `details` is an object, possibly empty, with a code-specific shape documented in OpenAPI via `ErrorEnvelope`. FastAPI's default 422/HTTPException bodies are replaced by exception handlers so every non-2xx uses this envelope.

| HTTP | `code` | When | `details` |
| --- | --- | --- | --- |
| 400 | `invalid_request` | malformed header/JSON, `X-Eval-Time` in production | `{field?}` |
| 400 | `cursor_invalid` | bad signature, malformed, or bound to a different tenant/territory/principal/sort/filters | `{}` (no reason given) |
| 400 | `preview_invalid` | preview ref tampered, malformed, or bound to another scope | `{}` |
| 401 | `unauthenticated` | missing/invalid token, unknown principal | `{}` |
| 403 | `forbidden` | operation not allowed for the actor's roles | `{required_role}` |
| 403 | `feature_inactive` | flagged feature (briefing) off for the tenant | `{feature}` |
| 404 | `not_found` | resource absent **or** outside actor's tenant/territory | `{}` |
| 404 | `route_not_found` | unknown path | `{}` |
| 409 | `idempotency_key_reuse` | same key, different canonical request | `{}` (original decision id is not disclosed) |
| 409 | `dependency_changed` | commit recheck found changed policy/model/provider state/feed/scope | `{changed: [..]}` |
| 409 | `preview_expired` | preview TTL passed or evaluation older than freshness limit | `{expired_at}` |
| 409 | `preview_not_eligible` | preview status is not `eligible` (blocked, needs_review, score_unavailable) | `{status, reasons}` |
| 409 | `preview_consumed` | preview already used by a different idempotency key | `{}` |
| 409 | `draft_version_conflict` | publish or simulation: the draft changed since the candidate draft version | `{current_draft_version}` |
| 409 | `policy_version_conflict` | publish `expected_prior_version` differs from the current policy pointer (never auto-rebased) | `{current_version}` |
| 409 | `generation_conflict` | snapshot rollback `expected_generation` differs from the current pointer generation | `{current_generation}` |
| 409 | `outbox_not_retryable` | outbox retry requested for an item not in `failed` | `{state}` |
| 409 | `simulation_not_ready` | publish with a required simulation not `complete` (only if requested by the body) | `{state}` |
| 410 | `cursor_expired` | cursor `exp` passed | `{restart: {href}}` |
| 410 | `snapshot_removed` | pinned snapshot no longer retained | `{restart: {href}}` |
| 413 | `payload_too_large` | body over limit | `{max_bytes}` |
| 422 | `validation_error` | schema/bounds violation | `{fields: [{loc, msg}]}` |
| 429 | `rate_limited` | per-principal limit | `{retry_after_s}` + `Retry-After` |
| 500 | `internal_error` | unhandled | `{}` |
| 503 | `service_unavailable` | DB or required dependency down | `{}` + `Retry-After` |

Scorer outage is **not** an HTTP error: preview returns `200` with `status: "score_unavailable"` (§7.3).

### 403 vs 404 privacy strategy

- **403** only when the *operation* is disallowed for a caller who may know it exists: wrong role (`rep` calling publish), or a feature turned off. Evaluated first, from memberships alone.
- **404** for any resource the actor cannot see: another tenant's, an unassigned territory's, or nonexistent. Same body, same timing class (the lookup is a single scoped query, so absent and out-of-scope are indistinguishable). No `403` is ever returned for an out-of-scope resource ID.
- A cursor, `snapshot_ref` or `preview_ref` from another scope is `400` (`cursor_invalid`/`preview_invalid`) when the signature or binding fails, `404` when it verifies but the actor has since lost access.
- A user with no assignments at all sees `200` with empty lists on collection routes and `404` on any id route.

## 5. Endpoint index

| Method and path | Roles | Success | Spec row |
| --- | --- | --- | --- |
| `GET /v1/me` | any | 200 | extension |
| `GET /v1/territories/{id}/recommendations` | rep, operator (assigned) | 200 | yes |
| `GET /v1/providers/{id}/recommendation-detail` | rep, operator | 200 | yes |
| `POST /v1/providers/{id}/decision-preview` | rep | 200 | yes |
| `POST /v1/decisions` | rep | 201 / 200 replay | yes |
| `GET /v1/decisions/{id}` | rep (own tenant scope), operator | 200 | yes |
| `GET /v1/policies` | operator | 200 | extension |
| `POST /v1/policies/{id}/simulation` | operator | 202 | yes |
| `GET /v1/simulations/{result_id}` | operator | 200 | yes ("result read") |
| `POST /v1/policies/{id}/publish` | operator | 200 | yes |
| `POST /v1/decisions/{id}/briefing` | rep, flagged | 200 | yes |
| `POST /v1/snapshots/{territory_id}/rollback` | svc_snapshot, operator | 200 | extension |
| `POST /v1/outbox/{id}/retry` | operator | 200 | extension (doc 06) |
| `GET /healthz` | none | 200 | ops (liveness) |
| `GET /readyz` | none | 200 / 503 | ops (readiness) |
| `GET /health/status` | operator | 200 | ops (doc 11 degraded modes) |
| `POST /_demo/seed`, `/_demo/reset`, `/_demo/clock` | none (reset wipes principals) | 200 | mounted only when `APP_ENV in {demo, test}` and `DEMO_CONTROLS`; 404 otherwise (doc 11). Scorer faults are `SCORER_FAULT` (env), not a route |

## 6. Bounded inputs

| Input | Bound |
| --- | --- |
| `limit` | integer 1-50, default 50 (also the maximum for any list) |
| `specialty` filter | repeatable, at most 10 values, each 1-64 chars `[A-Za-z0-9 &/-]`; normalized (trimmed, case-folded, de-duplicated, sorted) |
| Query string | 2 KiB; `cursor` 512 chars; `snapshot_ref` 256 chars; `preview_ref` 512 chars (the signed token is about 254 characters with demo ids) |
| JSON body | 16 KiB (`/simulation` 64 KiB); depth 8; arrays at most 100 items |
| `reason` (defer) | 0-280 chars, control characters rejected |
| `Idempotency-Key` | 8-64 chars `[A-Za-z0-9_-]` |
| `X-Request-ID` | 8-64 chars `[A-Za-z0-9._-]`, otherwise replaced |
| Draft rule set / population | caps in doc 09; the HTTP layer enforces body size and returns `422` for cap violations |

Content-Length is checked before parsing (`413`); chunked bodies are cut at the limit.

## 7. Endpoint contracts

### 7.1 `GET /v1/me`

`200`: `{ "principal": {"id", "display_name"}, "auth_mode": "oidc|demo", "tenant": {"id","name","brand"}, "roles": ["rep","operator"], "territories": [{"id","name","snapshot": {"ref","as_of","policy_version","generation"}}], "active_policy_version": "v4", "features": {"preview_cache": "off", "challenger": "off", "briefing": "off"} }` (flag values per 00). Territory list contains only assigned territories. Every `snapshot.generation` in the API is the pointer generation while that snapshot is live (it also advances on rollback, so readers see a rollback); for a snapshot that is no longer live it is the snapshot's own creation sequence (doc 08). A principal with memberships in several tenants gets the tenant of the first membership by `tenant_id`; tenant switching is out of scope (open question 1).

### 7.2 `GET /v1/territories/{id}/recommendations`

Query: `specialty` (repeat), `limit`, `cursor`. Path `{id}` is the territory.

`200`:
```json
{ "snapshot": {"id": "...", "ref": "<snapshot_ref>", "as_of": "2026-01-05T12:00:00Z",
               "policy_version": "v4", "model_version": "baseline-1", "generation": 12},
  "items": [ { "rank": 3, "provider_id": 1042, "name": "Dr. Synthetic Example", "specialty": "cardiology",
               "score": 73,
               "current_readiness": { "status": "blocked", "reasons": ["COOLDOWN_ACTIVE"],
                                      "evaluated_at": "2026-01-06T10:15:00Z", "until": "2026-01-08T10:00:00Z",
                                      "source": "recorded" } } ],
  "next_cursor": "<cursor>|null", "limit": 50 }
```
- First page (no cursor) pins the active snapshot from `snapshot_pointer`. Later pages use the snapshot in the cursor, even after a newer publication.
- `rank` is the snapshot rank (position in `snapshot_rows` order), never recomputed from readiness. `current_readiness` is evaluated for the page's providers at `eval_time` (server clock; `X-Eval-Time` in demo/test) from recorded facts: `event_revisions`, `provider_state.restrictions`, the `crm_events` feed checkpoint and the active policy. No readiness column is stored; `source` is always `recorded`. It never reorders rows.
- Errors: `400 cursor_invalid`, `410 cursor_expired`, `410 snapshot_removed` (both with `details.restart.href` = the same URL without `cursor`, filters preserved), `404 not_found`, `422 validation_error`.

### 7.3 `GET /v1/providers/{id}/recommendation-detail`

Query: `snapshot_ref` (required, from the list; fixes tenant, territory, snapshot). Never infers a live score.

`200`:
```json
{ "provider": {"id": 1042, "name": "...", "specialty": "..."},
  "snapshot": {"as_of": "2026-01-05T12:00:00Z", "policy_version": "v4", "feature_version": "f1",
               "decision_version": "d1", "model_version": "baseline-1", "generation": 12},
  "rank": 3, "score": 73,
  "contributions": [ {"feature": "interest", "feature_bp": 8000, "weight_bp": 5000, "weighted": 40000000},
                     {"feature": "follow_up_due", "feature_bp": 5000, "weight_bp": 3500, "weighted": 17500000},
                     {"feature": "coverage_gap", "feature_bp": 10000, "weight_bp": 1500, "weighted": 15000000} ],
  "evidence": [ {"id": "ev_...", "label": "Inbound contact", "kind": "event",
                 "occurred_at": "...Z", "known_at": "...Z", "source": "crm_export"} ],
  "coverage": {"window_start": "2025-12-22T12:00:00Z", "window_end": "2026-01-05T12:00:00Z", "complete": true},
  "latest_readiness": {"status": "blocked", "reasons": ["COOLDOWN_ACTIVE"], "recorded_at": "...Z", "policy_version": "v4"},
  "delivery": {"decision_id": "...", "state": "pending", "updated_at": "...Z"},
  "as_of_notice": "historical" }
```
`latest_readiness` and `delivery` are `null` when none recorded. Errors: a bad `snapshot_ref` is `400 invalid_request`; out of scope or unknown provider is `404`; removed snapshot is `410 snapshot_removed`.

### 7.4 `POST /v1/providers/{id}/decision-preview`

Request: `{ "territory_id": "...", "snapshot_ref": "..." }`. Server resolves actor, tenant, scope; builds the bounded typed package (provider state, events with `known_at <= known_cut`, policy, feed state; size cap in doc 03); invokes the scorer (§8.3); validates response schema and `decision_version`.

`200` (scored): `{ "status": "eligible|blocked|needs_review", "preview_ref": "<token>", "expires_at": "...Z", "eval_time", "known_cut", "reasons": [..], "reevaluate_at": "...Z|null", "evidence": [..], "contributions": [..], "versions": {"policy_version","model_version","feature_version","decision_version"}, "scorer": {"mode": "local|lambda"}, "can_prioritize": true, "historical_context": {"snapshot_as_of","rank","score"} }`.
`can_prioritize` is `true` only when `status=eligible`. Blocked and needs-review previews still return a `preview_ref` (usable for audit only; commit rejects with `preview_not_eligible`).

`200` (outage, scorer timeout/unavailable/invalid schema): `{ "status": "score_unavailable", "reasons": ["SCORER_TIMEOUT"|"SCORER_UNAVAILABLE"], "preview_ref": null, "can_prioritize": false, "evaluated_at": "...Z", "historical_context": {"snapshot_as_of", "rank", "score", "latest_readiness": {...}} }`. Context is explicitly timestamped as historical.

Errors: `403 forbidden` (not rep), `404 not_found`, `422`. No conflicts.

### 7.5 `POST /v1/decisions`

Headers: `Idempotency-Key` (required, `422` if missing). Body:
```json
{ "action": "prioritize", "provider_id": 1042, "territory_id": "...", "snapshot_ref": "...", "preview_ref": "..." }
{ "action": "defer",      "provider_id": 1042, "territory_id": "...", "snapshot_ref": "...", "reason": "Visiting next week" }
```
`preview_ref` is required for `prioritize` and forbidden for `defer`. The canonical request (action, tenant, territory, provider, snapshot, preview id, trimmed reason; keys sorted) is hashed (SHA-256) into the payload digest.

- `201`: `{ "decision_id", "action", "provider_id", "snapshot_as_of", "created_at", "delivery": {"state": "pending|deferred", "updated_at"}, "versions": {...} }`. `defer` is `delivery.state = deferred` and creates no outbox row.
- `200` + `Idempotent-Replayed: true`: same key, same digest, original body returned (after re-authorization, §2).
- `409 idempotency_key_reuse`: same `(tenant, actor, key)`, different digest.
- `409 dependency_changed`: commit recheck (doc 06) found policy/model/provider-state/feed/scope changed; `details.changed` names which. Client must preview again.
- `409 preview_expired`, `preview_not_eligible`, `preview_consumed`; `400 preview_invalid`.
- `403 forbidden`, `404 not_found`, `422`.
Rollback or failed validation returns the error and leaves no decision or outbox row.

### 7.6 `GET /v1/decisions/{id}`

`200`: decision body as in 7.5. `delivery` is `{"state": "pending|synced|deferred|failed|unknown", "attempts": 2, "last_attempt_at": "...Z"|null, "updated_at": "...Z", "message": "CRM accepted the note."|null, "receipt_id": "rcpt-4"|null, "outbox_id": "..."|null, "error_class": "..."|null}` (`outbox_id` is what an operator passes to retry). The body also carries `territory_id`, `state_version` and `evidence_ids`. `404` if outside scope. Delivery text contains no CRM payload content.

### 7.7 `GET /v1/policies`

`200`: `{ "policy_id": "br-north", "published": {"policy_version": "v4", "cooldown_hours": 48, "freshness_max_age_minutes": 1440, "checksum", "published_at"}, "drafts": [ {"draft_id", "draft_version": 3, "base_policy_version": "v4", "cooldown_hours": 72, "checksum"} ] }`. Operator only (rep: `403`). `{id}` in every policy path is the `policy_id` (the brand id); another brand or tenant is `404`.

Drafts: `POST /v1/policies/{id}/drafts` `{ "cooldown_hours": 72 }` -> `201` draft (version 1, based on the live version); `PUT /v1/policies/{id}/drafts/{draft_id}` `{ "cooldown_hours", "draft_version" }` -> `200` with `draft_version + 1` and a new checksum, `409 draft_version_conflict` if the stored version differs, `422` outside 0..720.

### 7.8 `POST /v1/policies/{id}/simulation` and `GET /v1/simulations/{result_id}`

Request: `{ "draft_id": "...", "draft_version": 3 }` (both required). The population is the operator's assigned territories' current snapshot rows; `eval_time` is the server clock (`X-Eval-Time` in demo/test); the model is `baseline-1`. `429 too_many_requests` with more than 3 active jobs for the brand; `422 population_too_large` over `SIM_MAX_POPULATION`.
`202`: `{ "result_id": "<opaque scoped id>", "state": "queued", "pinned": {"draft_version", "manifest_id", "model_version", "eval_time", "population_digest"}, "poll_after_ms": 1000 }` with `Location: /v1/simulations/{result_id}`. Errors: `403`, `404` (policy/draft/territory out of scope), `409 draft_version_conflict` (draft version moved), `422`.

`GET` `200`: `{ "result_id", "state": "queued|running|failed|complete", "pinned": {...}, "baseline_policy_version", "draft_id", "draft_version", "candidate_checksum", "result": null | SimulationResult (doc 09: `denominator`, `baseline`/`candidate` with `counts` and `reasons`, `delta`, `top20`, `overlap` with `jaccard_bp`, `changed_providers`), "result_digest", "error": null | {"code","message"}, "poll_after_ms" }`. Jaccard = |A∩B| / |A∪B| over the two top-20 provider-id sets, returned as basis points; **if both sets are empty it is 10000** (identical). `result_id` embeds tenant and principal's scope in a signed token; another operator in the same tenant sees it only when assigned to the same brand.

### 7.9 `POST /v1/policies/{id}/publish`

Request: `{ "draft_id": "...", "candidate_draft_version": 3, "checksum": "sha256:...", "expected_prior_version": "v4", "reason": "..." }` (`candidate_draft_version` and `expected_prior_version` required; `reason` 1-500 chars). Atomically (doc 09): validate draft, write `policy_versions` row and audit, advance `policy_pointer`.
`200`: `{ "policy_version": "v5", "previous_version": "v4", "published_at": "...Z", "audit_id": "..." }`. `409 policy_version_conflict` if the pointer is not `v4`; `409 draft_version_conflict` if the draft version moved. Existing snapshots keep their policy; the next preview uses `v5`.

### 7.10 `POST /v1/decisions/{id}/briefing`

Request: `{}`. `200`: `{ "source": "model|fallback", "fallback_reason": null, "items": [{"text": "...", "evidence_ref": "ev_1"}], "generated_at": "...Z" }` (shape per doc 10; `fallback_reason` is one of `provider_unavailable|provider_error|timeout|unknown_ids|invalid_schema` when `source=fallback`). `403 feature_inactive` when flag off; `404` out of scope.

### 7.11 `POST /v1/snapshots/{territory_id}/rollback`

Roles `svc_snapshot` or `operator`, audited (`snapshot.rollback`). Request: `{ "target_snapshot_id": "...", "expected_generation": 12, "reason": "..." }`. `200`: `{ "snapshot_id": "...", "previous_generation": 12, "generation": 13 }`; the pointer moves to the historical snapshot and `generation` still increments; live policy and eligibility are untouched (doc 08). Errors: `403`, `404` (territory or target out of scope), `409 generation_conflict`, `422` (target not a published snapshot of the same scope). Re-applying an identical rollback is a no-op `200`.

### 7.12 `POST /v1/outbox/{id}/retry`

Operator only, audited. Request `{}`. Resets a `failed` outbox item to `pending` with `attempts=0` (doc 06). `200`: `{ "state": "pending" }`; `404` out of scope; `409 outbox_not_retryable` if the item is not `failed`.

### 7.13 Health and operations

`GET /healthz`: process up, `200`, no auth. `GET /readyz`: DB reachable, migration head compatible, `snapshot_pointer` present; `200` with a `degraded` list, `503` only when serving is impossible; no auth. `GET /health/status` (operator): typed degraded modes `scorer_unavailable`, `feed_stale`, `crm_unavailable`, `dlq_nonempty`, `parity_blocked` (doc 11). The `/_demo/*` routes are mounted only when `APP_ENV in {demo, test}` and `DEMO_CONTROLS`. Implemented `/readyz` checks DB reachability only (migration head and `snapshot_pointer` presence need a cross-tenant read that RLS denies to `tl_app`; added with the worker probe).

## 8. Tokens

### 8.1 Keyset cursor

Format: `base64url(payload).base64url(HMAC-SHA256(key[kid], payload))`. Keys come from `CURSOR_HMAC_KEYS` (`kid:secret` list; newest signs, all verify; rotation without invalidating live cursors beyond their TTL).

```json
{ "v": 1, "kid": "k2", "iat": 1767614400, "exp": 1767615300,
  "t": "<tenant_id>", "r": "<territory_id>", "p": "<principal_id>", "s": "<snapshot_id>",
  "sort": "score_desc_provider_asc", "f": "<filters sha256 hex>",
  "l": [73, 1042] }
```
Keys are short so a cursor stays under the 512-character bound. `snapshot_ref` and `preview_ref` use the same envelope (`typ: snap|preview`).
- TTL 15 minutes (`CURSOR_TTL_SECONDS`, overridable only in test).
- `filters_sha256` = SHA-256 of canonical JSON of **normalized** filters (§6). A different filter set on a follow-up request fails `cursor_invalid`.
- Verification order: signature (constant-time), `v`, then binding against the request (tenant from resolved context, territory from the path, principal, sort, filters), then `exp`. Binding mismatch and bad signature both give `400 cursor_invalid`; only a correctly signed, correctly bound, expired cursor gives `410 cursor_expired`. Then authorization is re-run (§2.6), then the snapshot is checked (`410 snapshot_removed`).
- Query (ordering `score DESC, provider_id ASC`, index `(tenant_id, snapshot_id, territory_id, score DESC, provider_id)`):
```sql
WHERE tenant_id=:t AND snapshot_id=:s AND territory_id=:terr [AND specialty = ANY(:specs)]
  AND rank IS NOT NULL AND (score < :S OR (score = :S AND provider_id > :P))
ORDER BY score DESC, provider_id ASC LIMIT :limit + 1
```
`limit+1` detects the next page; `next_cursor` is `null` when fewer rows come back. Ties never repeat or skip rows because `(score, provider_id)` is a total order within a snapshot.
- Restart signal: `410` with `details.restart.href` = `/v1/territories/{id}/recommendations?<normalized filters>` (no cursor). The UI restarts from page 1 on the current snapshot and tells the user.

### 8.2 Preview reference

`preview_ref = base64url(preview_id).base64url(HMAC-SHA256(key, preview_id || tenant_id || principal_id || territory_id || provider_id))`. The signed token only locates the `previews` row; the row is authoritative.

`previews` row binds: `tenant_id, preview_id, actor_id` (the caller's `principal_id`), `territory_id, provider_id, snapshot_id, as_of, eval_time, known_cut, status, policy_version, model_version, feature_version, decision_version, provider_state_version, feed_checkpoint_id, expires_at, consumed_by_key`.
- **TTL 120 s** (`PREVIEW_TTL_SECONDS`) and a freshness limit: `eval_time` older than 120 s at commit is `preview_expired` even if the row has not expired. The earlier boundary wins and is enforced in the commit transaction, not only at issue.
- Single principal, single provider, single territory: commit with a different principal or provider gives `400 preview_invalid`.
- Dependency binding: the commit transaction (doc 06) re-reads the active policy, model, provider state version and feed checkpoint and compares to the row; any difference is `409 dependency_changed` listing what changed.
- One use: the first successful commit stores `consumed_by_key`; the same key replays, any other key gets `preview_consumed`.
- Only `status=eligible` rows authorize prioritize.

### 8.3 Preview sequence (local adapter vs Lambda, timeout path)

Scorer deadline `SCORER_TIMEOUT_MS=2000` (API total budget 2500 ms). No retry on timeout. The local adapter calls `tl_decision` in-process through the same request/response schema; a deadline is enforced with a worker thread and `future.result(timeout)` so both adapters expose the same failure types (`SCORER_TIMEOUT`, `SCORER_UNAVAILABLE`). No DB transaction is open while the scorer runs.

```mermaid
sequenceDiagram
  participant UI as Browser
  participant API as tl_api
  participant DB as PostgreSQL
  participant S as Scorer adapter
  participant L as Lambda alias live
  UI->>API: POST decision-preview (territory_id, snapshot_ref)
  API->>DB: txn 1 resolve membership, scope, build package
  DB-->>API: package + versions
  Note over API,DB: txn 1 closed before scorer call
  alt SCORER_MODE=local
    API->>S: score(package) in-process, deadline 2000 ms
    S-->>API: result
  else SCORER_MODE=lambda
    API->>L: Invoke(package) read timeout 2000 ms
    L-->>API: result
  end
  alt valid response and schema/version match
    API->>DB: txn 2 insert previews row (TTL 120 s)
    API-->>UI: 200 status + preview_ref + evidence
  else timeout / error / invalid schema
    API->>DB: read snapshot context + latest readiness
    API-->>UI: 200 score_unavailable, SCORER_TIMEOUT, preview_ref null, historical_context
  end
```

### 8.4 List paging sequence

```mermaid
sequenceDiagram
  participant UI as Browser
  participant API as tl_api
  participant DB as PostgreSQL
  UI->>API: GET recommendations?specialty=cardiology
  API->>DB: resolve membership + territory scope
  API->>DB: read snapshot_pointer, query page 1 (LIMIT 51)
  DB-->>API: rows
  API-->>UI: 200 items[50], snapshot{ref}, next_cursor C1
  Note over DB: new snapshot published (generation 13)
  UI->>API: GET ...?specialty=cardiology&cursor=C1
  API->>API: verify HMAC, bindings, exp
  API->>DB: re-resolve membership + scope
  API->>DB: page query on cursor snapshot (score < S OR tie, provider_id > P)
  DB-->>API: rows from generation 12
  API-->>UI: 200 items[50], next_cursor C2
  UI->>API: GET ...?cursor=C2 (after 15 min)
  API-->>UI: 410 cursor_expired, details.restart.href
  UI->>API: GET recommendations (restart, filters kept)
```

## 9. Request ID and trace propagation

- Inbound `traceparent` is honoured; otherwise a new OTel trace starts. `X-Request-ID` is used if valid, else a UUID4 is generated. The envelope's `trace_id` is the 32-hex OTel trace id.
- Every response carries `X-Request-ID` and `traceparent`; error envelopes carry `trace_id`; the UI displays `trace_id` on error states.
- Structured logs include `request_id`, `trace_id`, `principal_id`, `tenant_id`, route, status. Tokens, cursors and idempotency keys are never logged in full.
- The context is forwarded to the Lambda payload (`trace: {traceparent}`) and stored on `outbox` rows and `import_jobs`/`simulations` so the worker continues the same trace.

## 10. OpenAPI generation and drift check

- Routes declare `response_model`, explicit `operation_id` (e.g. `listRecommendations`), and `responses={401,403,404,409,410,413,422,429}` using `ErrorEnvelope`. Every code in §4 appears in the relevant operation's description or schema examples.
- `python -m tl_api.export_openapi` writes `services/api/openapi.json` (sorted keys, stable output). It is committed.
- CI job `api-contract`: (1) regenerate `services/api/openapi.json` and `git diff --exit-code`; (2) run `pnpm --dir web openapi-typescript ../services/api/openapi.json -o src/api/schema.d.ts` and `git diff --exit-code web/src/api/schema.d.ts`; (3) `tsc --noEmit`. A schema change without a regenerated `schema.d.ts` fails the build. The web client uses only `openapi-fetch` typed against `schema.d.ts`; no hand-written response types.
- A pytest check asserts every route in the app appears in the §5 table and has the envelope responses declared.

## Failure modes

| Failure | Behaviour |
| --- | --- |
| JWKS unreachable | cached keys used until their max age (1 h), then `503 service_unavailable` |
| HMAC key rotated out | outstanding cursors give `cursor_invalid`; UI restarts the list |
| Snapshot retention removes pinned snapshot | `410 snapshot_removed` with restart |
| Lambda cold start over 2 s | treated as timeout: `score_unavailable`; no prioritize |
| Idempotent replay after access revoked | `404`, original result not disclosed |
| Clock skew between API instances | cursor/preview `exp` checks allow 5 s skew only on cursors; preview TTL has no leeway |

## Acceptance mapping

| AC | Proof |
| --- | --- |
| AC-04 (HTTP) | `tests/integration/test_pagination.py`: 50-row page, tie ordering across pages (two providers at 73), pagination stable across a publication, filter normalization, expired/tampered/cross-tenant/cross-territory cursors; CI `api-contract` job for type drift |
| AC-05 (HTTP) | `tests/integration/test_page_cap_10k.py`: 10,000 providers in one tenant, response has at most 50 rows; payload bytes recorded |
| AC-06 (HTTP) | `tests/integration/test_preview_outage.py`: valid preview, `SCORER_TIMEOUT` and `SCORER_UNAVAILABLE` return `score_unavailable`, outage and stale preview cannot commit prioritize |
| AC-02 (HTTP) | `tests/integration/test_golden_cuts.py`: at the two Tuesday cuts (`X-Eval-Time` 10:05Z and 10:15Z) snapshot detail and preview show rank 3, status, evidence ID `e-1042-dt1` and `reevaluate_at`; `tests/integration/test_stale_feed_preview.py` covers stale feeds |
| Authz (supports AC-07, AC-08) | `tests/integration/test_rls_isolation.py` (403 vs 404 matrix), `tests/e2e/test_env_gating.py` (demo identity refused with `APP_ENV=production` at startup) |

## Open questions

1. Multi-tenant principals: `/v1/me` picks one tenant; confirm single-tenant principals only for the demo.
2. `Idempotency-Key` is required for `defer` too (spec requires it only for prioritize); registered in 00, owner to confirm.
