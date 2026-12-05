# 05 · Web UI

## Purpose

Defines the browser app in `web/`: screens and navigation, data fetching and cache scoping, the required UI states, how rank and current readiness are presented as separate concepts, accessibility, and the Playwright journeys that prove AC-02, AC-04, AC-05 and AC-06. Consumes only the contracts in [04](04-api-contracts.md) through the generated client.

## Scope / non-goals

In scope: React 19 + TypeScript strict + Vite + React Router + TanStack Query, `openapi-fetch` client over `web/src/api/schema.d.ts`. Not in scope: visual branding, tenant switching, offline mode, any outreach or clinical recommendation text (the product never sends outreach or recommends treatment; copy says "planning item" and "informational CRM note").

## 1. Screen inventory

| Screen | Route | Roles | Data |
| --- | --- | --- | --- |
| Territory list | `/t/:territoryId?specialty=..` | rep, operator | `listRecommendations` (paged), `/v1/me` |
| Provider detail | `/t/:territoryId/providers/:providerId?snapshot=<ref>` | rep, operator | `recommendation-detail` |
| Preview/decision panel | same route + `?panel=preview` (modal dialog over detail) | rep | `decision-preview`, `POST /v1/decisions` |
| Delivery status | `/decisions/:decisionId` | rep, operator | `GET /v1/decisions/{id}` (polled while `pending`) |
| Policy comparison/simulation | `/policies/:policyId/simulate?draft=<id>` | operator | `GET /v1/policies`, simulation POST + result poll |
| Publish | `/policies/:policyId/publish?draft=<id>&v=<n>` | operator | `POST /v1/policies/{id}/publish` |
| Not available | `*` | any | none |

`/` redirects to the first territory in `/v1/me`. The tenant is never in the URL; it comes from `/v1/me` and scopes every cache key. Operator-only screens are hidden from reps in the nav and, if opened directly, render the forbidden state (the API is the enforcement point). The briefing action appears on the delivery screen only when `features.briefing` is `on`; otherwise it is omitted from the nav and a direct call renders feature inactive.

```mermaid
flowchart TD
  ROOT["/"] --> LIST["Territory list /t/:territoryId"]
  LIST -->|"open provider link"| DETAIL["Provider detail"]
  DETAIL -->|"Preview button"| PANEL["Preview/decision panel (dialog)"]
  PANEL -->|"Esc / Close: focus back to Preview button"| DETAIL
  PANEL -->|"Prioritize or Defer: 201"| STATUS["Delivery status /decisions/:id"]
  STATUS -->|"Back to list"| LIST
  DETAIL -->|"Back"| LIST
  LIST -->|"operator nav"| SIM["Policy comparison /policies/:id/simulate"]
  SIM -->|"result complete: Publish"| PUB["Publish"]
  PUB -->|"200"| LIST
  PUB -->|"409 policy_version_conflict"| SIM
  ANY["any screen"] -->|"401"| LOGIN["Sign-in (OIDC redirect or demo picker)"]
```

Sign-in: production redirects to the OIDC provider (authorization code with PKCE; the token is held in memory only). Demo mode shows a picker of fictitious principals under a persistent "Local demo identity" banner (driven by `auth_mode` from `/v1/me`). Before any identity exists the UI detects demo mode by probing `GET /_demo/seed` (405 when the demo routes are mounted, 404 otherwise); the chosen key is kept in `localStorage` as `tl.principal` and sent as `X-Demo-Principal`.

Build status (C3): decisions and the delivery status screen are live (Prioritize and Defer call `POST /v1/decisions`; they stay `aria-disabled` with the reason while no live eligible preview exists). Policy screens (D1) are live for operators: `/policies` (live version, drafts, create), `/policies/:policyId/simulate?draft=&result=` (edit the draft cooldown, submit a simulation, job state badge, the denominator, status and reason counts with deltas, top-20 overlap as "N of M", changed providers) and `/policies/:policyId/publish?draft=&v=` (review, reason, publish; `policy_version_conflict` and `draft_version_conflict` render as a focused `role=alert` with "Reload policy"). A rep sees the forbidden state. `:policyId` is the policy id returned by `GET /v1/policies` (the brand id).

## 2. Data fetching

**Client:** one `openapi-fetch` client; middleware adds `Authorization` (or `X-Demo-Principal`), a fresh `X-Request-ID` per call, and maps non-2xx bodies to `ApiError {status, code, message, trace_id, details}` from the 04 envelope.

**Query keys** always lead with scope; the tenant id comes from `/v1/me`:

```ts
const k = {
  me:       () => ['me'] as const,
  recs:     (t: string, terr: string, f: NormalizedFilters) => ['t', t, 'terr', terr, 'recs', f] as const,
  detail:   (t: string, terr: string, snap: string, p: number) => ['t', t, 'terr', terr, 'detail', snap, p] as const,
  preview:  (t: string, terr: string, snap: string, p: number, nonce: number) => ['t', t, 'terr', terr, 'preview', snap, p, nonce] as const,
  decision: (t: string, id: string) => ['t', t, 'decision', id] as const,
  policies: (t: string) => ['t', t, 'policies'] as const,
  sim:      (t: string, resultId: string) => ['t', t, 'sim', resultId] as const,
};
```
`NormalizedFilters = { specialty: string[] }` with the same normalization as the server (trim, case-fold, de-duplicate, sort) so equal filters share a cache entry and the key never contains a cursor.

**URL is the filter state.** Filters live in `useSearchParams`; the component derives the normalized filters from the URL and nothing else holds filter state. Changing a filter calls `setSearchParams` (replace for typing, push for committed changes), which changes the query key. Back/forward restores filters. The cursor and `limit` are not in the URL (cursors expire; page size is fixed at 50).

**Paging:** `useInfiniteQuery` on `k.recs`; `getNextPageParam = last.next_cursor ?? undefined`. A "Load more" button (not infinite scroll) fetches the next page; the first page's `snapshot.ref` is held in the query and reused for detail links so detail reads the same snapshot the row came from.

**Discarding stale responses on filter change:**
1. The key changes, so TanStack Query renders only data for the current key; a late response for an old key writes to its own cache entry and never to the visible one.
2. `signal` from the query context is passed to `openapi-fetch`, aborting the old request when the key changes.
3. `placeholderData` is not used for list filters, so rows for the previous filter are never shown under the new one; a loading state is shown instead.
4. Preview results are tied to `{providerId, snapshotRef, nonce}`; `nonce` increments on each Preview click. A response is rendered only if its key equals the current key; the "Prioritize" control reads `preview.data` from the current key, so a stale preview can never enable it.
5. Mutations send the `preview_ref` from the rendered preview only, and each decision gets one `Idempotency-Key` (UUID) generated when the confirmation is opened and reused for retries of the same attempt; a new attempt after `409` generates a new key after a new preview.

**Cache hygiene:** on sign-out, `401`, or `/v1/me` tenant change: `queryClient.clear()`. Defaults: `staleTime` 30 s for list/detail, 0 for preview and decision; `retry: false` for 4xx, at most 2 retries with backoff for network/5xx on reads, none on mutations; `refetchOnWindowFocus: false` for preview.

**Polling:** delivery status polls every 3 s while `delivery.state` is `pending`, stops on `synced`, `failed`, `deferred`, `unknown`, and when the tab is hidden. Simulation polls every `poll_after_ms` until `complete` or `failed`.

## 3. UI state catalog

Every data region implements all applicable states through one `<QueryState>` wrapper so none is forgotten; a per-screen test enumerates the states.

| State | Trigger | Presentation | Action | ARIA |
| --- | --- | --- | --- | --- |
| Loading | query pending | skeleton rows (same column count); no spinner-only | none | container `aria-busy="true"`, status text "Loading recommendations" |
| Empty (no data) | `items: []`, no filters | "No recommendations in this snapshot (as of 2026-01-05 12:00 UTC)" | none | `role="status"` |
| Empty (filtered) | `items: []`, filters set | "No providers match these filters" | "Clear filters" | `role="status"` |
| Error | network, 5xx, `internal_error`, `service_unavailable`, unexpected 4xx | message + "Reference: `trace_id`" | "Try again" | `role="alert"` |
| Forbidden | `403 forbidden` | "Your role cannot do this" naming `required_role` | back link | `role="alert"` |
| Not available | `404 not_found` (also out-of-scope) | "This item is not available to you" (identical for absent and out-of-scope) | back link | `role="alert"` |
| Stale data | snapshot `as_of` older than the active snapshot, `410 cursor_expired`/`snapshot_removed`, or `preview_expired` | banner "Showing the snapshot from 2026-01-05 12:00 UTC. A newer one exists / This list has expired" with timestamp; for 410 the list restarts at page 1 with filters kept and a status announcement | "Refresh" | `role="status"`, focus moves to table caption after restart |
| Conflict / retry | `409 dependency_changed`, `preview_expired`, `preview_consumed`, `idempotency_key_reuse`, `policy_version_conflict`, `draft_version_conflict` | inline in the panel/screen: what changed (`details.changed`, `current_version`), nothing committed | "Re-run preview" (decision) / "Reload policy" (publish) | `role="alert"`, focus to the message |
| Preview not eligible | `409 preview_not_eligible`, or preview `blocked`/`needs_review` | status badge with reasons and `until` time | Prioritize disabled; Defer stays enabled | button `aria-disabled="true"` with `aria-describedby` reason |
| Feature inactive | `403 feature_inactive` | "Briefing is turned off for your organization" | none | `role="status"` |
| Scorer unavailable | preview `200` with `status: score_unavailable` (`SCORER_TIMEOUT`/`SCORER_UNAVAILABLE`) | typed panel "Live check unavailable" + timestamped snapshot context; no eligibility claim | Prioritize disabled; "Retry preview"; Defer enabled | `role="alert"`; Prioritize `aria-disabled` with reason |
| Rate limited | `429` | "Too many requests, retry in N s" | auto-enabled after `retry_after_s` | `role="status"` |

Rules: a state never disappears silently; error text never shows raw server messages beyond the envelope `message`; `ApiError.code` drives the state, not HTTP status alone.

## 4. Rank versus current readiness

Two distinct columns and two distinct visual vocabularies, never merged into one score or one badge.

| Concept | Column / label | Source | Content |
| --- | --- | --- | --- |
| Rank | "Snapshot rank" | `items[].rank`, `score`, `snapshot.as_of`, `policy_version` | "#3 · score 73", caption "From snapshot 2026-01-05 12:00 UTC, policy v4" |
| Current readiness | "Current readiness" | `items[].current_readiness` (list), preview (panel) | status text badge + reasons + evaluated time + "until" time |

- Status badges are text plus icon plus colour (never colour alone): `eligible`, `blocked`, `needs_review`, `score_unavailable`; reasons shown by `ReasonCode` with plain-language labels ("Cooldown active until 2026-01-08 10:00 UTC").
- All instants render with `formatUtc(iso)` -> `2026-01-06 10:15 UTC` inside `<time datetime="2026-01-06T10:15:00Z">`. No local timezone conversion anywhere; a tooltip is not the only place a time appears.
- Evidence labels name their origin: **Snapshot evidence (historical)** on the detail page, **Live preview evidence** in the panel, **Recorded readiness** on the list. Each evidence row shows `occurred_at` and `known_at` in UTC with the source.
- The detail page has a fixed notice: "Rank and score describe the snapshot, not today. Readiness below is the latest recorded value." The UI never recomputes or displays a live score from snapshot data.
- Golden example row: rank "#3 · score 73" and readiness "Blocked · Cooldown active until 2026-01-08 10:00 UTC · evaluated 2026-01-06 10:15 UTC" can coexist; sorting is always by snapshot order and readiness never reorders rows.
- The panel shows "Live check at <eval_time>" and the preview expiry countdown (`expires_at`); at expiry the panel moves to the stale state and disables Prioritize.

## 5. Accessibility design

**Semantics.** The list is a real `<table>` with `<caption>` (territory, snapshot as-of, filter summary, row count), `<thead>`, `<th scope="col">`, and `<th scope="row">` for the provider name cell containing an `<a>` to the detail route. Rows are not clickable as a whole. Columns: Provider, Specialty, Snapshot rank, Score, Current readiness. Below 640 px the table sits in a `role="region"` scroll container with `tabindex="0"`, `aria-label`, and the same semantic table (no card re-layout that drops header association).

**Keyboard paths.** Tab order: skip link -> nav -> filters -> table links -> "Load more". The specialty filter is a text field (comma-separated values, since the API exposes no facet list) with an "Apply" button; the result count is announced through the polite status region. Detail: "Preview" button; Enter/Space activates. Panel: `<dialog>` opened with `showModal()` (native focus trap and Esc); initial focus on the dialog heading; Tab cycles buttons (Prioritize, Defer, Close); Esc closes.

**Focus restoration.** Before opening an overlay store `document.activeElement`. On close, restore focus to that element; if it was unmounted (e.g. list restarted), focus the table caption (`tabindex="-1"`). After a successful decision the app navigates to delivery status and focuses its `<h1>`. After a 410 restart, focus goes to the table caption. Every route change moves focus to the page `<h1>` and updates `document.title`.

**Visible focus and contrast.** A global `:focus-visible` outline of 3 px with at least 3:1 contrast against both adjacent colours, never removed; text contrast at least 4.5:1; touch targets at least 24x24 px.

**Live regions.** One polite `role="status"` for result counts ("50 providers shown, more available") and async completion; `role="alert"` only for errors and conflicts.

**Axe gates.** `@axe-core/playwright` runs on each screen and on each state in §3 that has a distinct DOM (loading, empty, error, forbidden, stale banner, conflict, scorer unavailable, dialog open), with tags `wcag2a, wcag2aa, wcag21a, wcag21aa`. CI fails on any `serious` or `critical` violation; results are attached as JSON. Axe cannot prove keyboard behaviour, so the keyboard journey (AC-05) is a separate test that uses only `page.keyboard`.

## 6. Playwright journeys

Run against the Compose stack with the golden fixture and `DEMO_AUTH=enabled`. Test-only controls from 04: `X-Eval-Time` (sets preview `eval_time`), `CURSOR_TTL_SECONDS`, and `SCORER_FAULT=timeout|unavailable` (local adapter fault injection; ignored in production mode).

| Journey (file in `web/e2e/`) | Steps and assertions |
| --- | --- |
| **AC-02** `golden-late-touch.spec.ts` | Sign in as `t-north` rep. Open territory list: provider 1042 shows "#3 · score 73" and the tie provider immediately after. At eval_time 2026-01-06T10:05Z the preview for 1042 is not blocked by the digital touch; at 10:15Z the preview shows `blocked`, "Cooldown active until 2026-01-08 10:00 UTC" (the `reevaluate_at` time), evidence ID `e-1042-dt1`, touch occurred 10:00 UTC / known 10:10 UTC; rank text is unchanged in every case. The Thursday and Friday rows need a fresher feed checkpoint and policy v5 publication than the B3 seed provides, so they stay in `tests/integration/test_golden_cuts.py` until D1. |
| **AC-04** `list-filters.spec.ts` | 50 rows on page 1 (count `tbody tr`); "Load more" appends the next page with no duplicate or skipped provider ids, including the tied pair; changing the specialty filter updates the URL, resets to page 1, and the old cursor is not sent (request log); expired cursor (injected 410) shows the stale banner and restarts at page 1 with filters kept; a tampered cursor (injected 400) produces the error state, not a rendered page; `t-south` rep cannot open a `t-north` territory URL: "not available" state. |
| **AC-05** `keyboard-journey.spec.ts` (axe runs in `axe.spec.ts`; the API row cap in `tests/integration/test_page_cap_10k.py`) | Keyboard-only (no `click`): Tab to a provider link, Enter to open detail, Tab to Preview, Enter to open the dialog, Tab to Defer (focusable but inactive until C3, so no delivery status yet); close the dialog with Esc and assert focus returned to Preview. Axe: zero serious/critical on list, detail, panel open, delivery, simulation, publish. Scale: seeded tenant with 10,000 providers; the first page response has at most 50 rows; test records response bytes, `PerformanceNavigationTiming`/`resource` timings and environment (browser version, OS, CPU count, compose profile) to `test-results/ac05-perf.json`. |
| **AC-06** `preview-states.spec.ts` | Valid preview: eligible, evidence labelled "Live preview evidence", Prioritize inactive (C3). Commit and delivery states wait for C3. Outage: `SCORER_FAULT` is an API start-up setting, so the spec injects the typed `score_unavailable` response with `page.route` (the real fault path is `tests/integration/test_preview_outage.py`); the panel shows the "Live check unavailable" panel with timestamped snapshot context, Prioritize `aria-disabled`, and a forced click sends no `POST /v1/decisions`. Blocked/stale: blocked preview disables Prioritize; waiting past the preview TTL shows the stale state and Prioritize is disabled; a conflict (policy published in between) shows `dependency_changed` and "Re-run preview". Stale response: delay the response for filter A with `page.route`, switch to filter B, release A; the table still shows B's results and A's rows never appear. |

## Failure modes

| Failure | UI behaviour |
| --- | --- |
| Token expires mid-session | `401` -> clear caches, sign-in; in demo mode, re-pick principal |
| Network drop during commit | UI shows "Status unknown, retry"; retry reuses the same `Idempotency-Key`, so a replay returns the original decision |
| Double click on Prioritize | button disabled while the mutation is pending; the same key also protects the server |
| Role removed mid-session | next call returns `403`/`404`; forbidden or not-available state; caches cleared for that scope |
| Operator publishes while a rep previews | rep's commit returns `409 dependency_changed`; re-preview uses the new policy |

## Acceptance mapping

| AC | Proof |
| --- | --- |
| AC-02 (browser view) | `web/e2e/golden-late-touch.spec.ts` (core proof in `tests/integration/test_golden_cuts.py`, doc 03; stale feed in `test_stale_feed_preview.py`) |
| AC-04 (UI) | `web/e2e/list-filters.spec.ts`; CI type-drift job from doc 04 |
| AC-05 | `web/e2e/keyboard-journey.spec.ts`, `web/e2e/axe.spec.ts` and `ac05-perf.json` artifact |
| AC-06 | `web/e2e/preview-states.spec.ts`; `web/src/hooks/usePreview.test.ts` (stale response ignored, state catalog) |

## Open questions

1. `SCORER_FAULT` and `X-Eval-Time` are test-only controls added by this design; confirm the local-only gating is acceptable.
2. OIDC sign-in uses authorization code with PKCE and in-memory tokens; confirm no refresh-token persistence is wanted.
