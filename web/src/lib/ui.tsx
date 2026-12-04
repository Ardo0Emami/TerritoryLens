import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ApiError } from '../api/client'
import { formatUtc, reasonText, type Readiness } from './format'

export const Utc = ({ iso }: { iso: string }) => <time dateTime={iso}>{formatUtc(iso)}</time>

const STATUS: Record<string, [string, string]> = {
  eligible: ['Eligible', '✓'],
  blocked: ['Blocked', '✕'],
  needs_review: ['Needs review', '!'],
  score_unavailable: ['Score unavailable', '?'],
}

/** Text + glyph + colour: status is never colour alone. */
export const StatusBadge = ({ status }: { status: string }) => (
  <span className={`badge badge-${status}`}>
    <span aria-hidden="true">{STATUS[status]?.[1]}</span> {STATUS[status]?.[0] ?? status}
  </span>
)

const DELIVERY: Record<string, [string, string]> = {
  pending: ['Pending', '…'],
  synced: ['Synced', '✓'],
  deferred: ['Deferred', '–'],
  failed: ['Failed', '✕'],
  unknown: ['Unknown', '?'],
}

/** Delivery state: text + glyph + colour, like readiness. */
export const DeliveryBadge = ({ state }: { state: string }) => (
  <span className={`badge badge-d-${state}`}>
    <span aria-hidden="true">{DELIVERY[state]?.[1]}</span> {DELIVERY[state]?.[0] ?? state}
  </span>
)

/** Rank is a different visual vocabulary (square plate) from readiness (pill). */
export const RankPlate = ({ rank }: { rank: number | null }) => <span className="plate">{rank == null ? 'unranked' : `#${rank}`}</span>

export const Reasons = ({ reasons, until }: { reasons: string[]; until?: string | null }) => (
  <>{reasons.map((r) => <span key={r} className="reason">{reasonText(r, until)}</span>)}</>
)

export const ReadinessCell = ({ r, evaluatedLabel = 'evaluated' }: { r: Pick<Readiness, 'status' | 'reasons'> & { until?: string | null; evaluated_at?: string }; evaluatedLabel?: string }) => (
  <>
    <StatusBadge status={r.status} />
    <Reasons reasons={r.reasons} until={r.until} />
    {r.evaluated_at && <span className="muted">{evaluatedLabel} <Utc iso={r.evaluated_at} /></span>}
  </>
)

export function Notice({ kind, title, children, action }: { kind: 'alert' | 'status'; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="notice" role={kind}>
      <strong>{title}</strong>
      {children && <p>{children}</p>}
      {action}
    </div>
  )
}

/** Maps an ApiError to the state catalog of doc 05 section 3. */
export function ErrorNotice({ error, onRetry, back }: { error: unknown; onRetry?: () => void; back?: string }) {
  const backLink = back ? <Link to={back}>Back to list</Link> : null
  const retry = onRetry && <button onClick={onRetry}>Try again</button>
  if (error instanceof ApiError) {
    const { code, status, details } = error
    if (code === 'feature_inactive') return <Notice kind="status" title="Briefing is turned off for your organization" />
    if (status === 403) return <Notice kind="alert" title="Your role cannot do this" action={backLink}>{details.required_role ? `This needs the ${String(details.required_role)} role.` : error.message}</Notice>
    if (status === 404) return <Notice kind="alert" title="This item is not available to you" action={backLink} />
    if (status === 409) return <Notice kind="alert" title="This changed while you were working">{error.message} Nothing was committed.{retry}</Notice>
    if (status === 410) return <Notice kind="status" title="This list has expired" action={retry}>{error.message}</Notice>
    if (status === 429) return <Notice kind="status" title="Too many requests" action={retry}>Wait {String(details.retry_after_s ?? 'a few')} seconds, then try again.</Notice>
    return <Notice kind="alert" title="Something went wrong" action={retry}>{error.message} Reference: {error.traceId ?? 'none'}</Notice>
  }
  return <Notice kind="alert" title="Cannot reach the server" action={retry}>Check your connection. Reference: none</Notice>
}

type Q<T> = { isPending: boolean; isError: boolean; error: unknown; data: T | undefined; refetch: () => unknown }
/** One wrapper so loading and error states are never forgotten. */
export function QueryState<T>({ q, loading, back, children }: { q: Q<T>; loading: ReactNode; back?: string; children: (d: T) => ReactNode }) {
  if (q.isPending) return <div aria-busy="true">{loading}</div>
  if (q.isError || q.data === undefined) return <ErrorNotice error={q.error} onRetry={() => void q.refetch()} back={back} />
  return <>{children(q.data)}</>
}
