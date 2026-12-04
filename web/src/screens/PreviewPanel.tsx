import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'
import { ErrorNotice, Notice, Reasons, StatusBadge, Utc } from '../lib/ui'
import { useMe } from '../lib/useMe'

type Preview = components['schemas']['PreviewScored'] | components['schemas']['PreviewUnavailable']
type Evidence = components['schemas']['Evidence']
type Contribution = components['schemas']['Contribution']

export const EvidenceTable = ({ rows, label }: { rows: Evidence[]; label: string }) =>
  rows.length ? (
    <table className="grid">
      <caption>{label}</caption>
      <thead><tr><th scope="col">Evidence</th><th scope="col">Label</th><th scope="col">Occurred</th><th scope="col">Known</th><th scope="col">Source</th></tr></thead>
      <tbody>{rows.map((e) => <tr key={e.id}><th scope="row">{e.id}</th><td>{e.label}</td><td><Utc iso={e.occurred_at} /></td><td><Utc iso={e.known_at} /></td><td>{e.source}</td></tr>)}</tbody>
    </table>
  ) : <p className="muted">{label}: none.</p>

export const Contributions = ({ rows }: { rows: Contribution[] }) => (
  <table className="grid">
    <caption>Score contributions (basis points)</caption>
    <thead><tr><th scope="col">Feature</th><th scope="col">Value</th><th scope="col">Weight</th><th scope="col">Weighted</th></tr></thead>
    <tbody>{rows.map((c) => <tr key={c.feature}><th scope="row">{c.feature}</th><td className="num">{c.feature_bp}</td><td className="num">{c.weight_bp}</td><td className="num">{c.weighted.toLocaleString('en-US')}</td></tr>)}</tbody>
  </table>
)

/** Decisions arrive with C3: both buttons are focusable but inactive, with the reason attached. */
export function DecisionButtons({ canPrioritize }: { canPrioritize: boolean }) {
  const why = canPrioritize ? 'Recording decisions is not available in this build yet.' : 'This provider is not eligible for a live prioritize decision.'
  return (
    <div className="actions">
      <button aria-disabled="true" aria-describedby="why-p">Prioritize</button>
      <span id="why-p" className="muted">{why}</span>
      <button aria-disabled="true" aria-describedby="why-d">Defer</button>
      <span id="why-d" className="muted">Recording decisions is not available in this build yet.</span>
    </div>
  )
}

export function PreviewBody({ p, remainingS }: { p: Preview; remainingS: number | null }) {
  const ctx = p.historical_context
  const context = (
    <p className="muted">Snapshot context (historical): rank {ctx.rank ?? 'none'}, score {ctx.score ?? 'none'}, as of <Utc iso={ctx.snapshot_as_of} />.</p>
  )
  if (p.status === 'score_unavailable')
    return (
      <>
        <Notice kind="alert" title="Live check unavailable">
          The scorer did not answer at <Utc iso={p.evaluated_at} />. No eligibility claim is made.
        </Notice>
        {context}
        <DecisionButtons canPrioritize={false} />
      </>
    )
  const expired = remainingS !== null && remainingS <= 0
  return (
    <>
      <p><StatusBadge status={p.status} /> <Reasons reasons={p.reasons} until={p.reevaluate_at} /></p>
      {p.reevaluate_at && <p>Blocked until <Utc iso={p.reevaluate_at} /></p>}
      <p className="muted">Live check at <Utc iso={p.eval_time} />. Policy {p.versions.policy_version}, known cut <Utc iso={p.known_cut} />.</p>
      {expired
        ? <Notice kind="status" title="This preview expired">Run the preview again before acting.</Notice>
        : <p className="muted">Preview expires in {remainingS}s.</p>}
      {context}
      <EvidenceTable rows={p.evidence} label="Live preview evidence" />
      <Contributions rows={p.contributions} />
      <DecisionButtons canPrioritize={p.can_prioritize && !expired} />
    </>
  )
}

export function PreviewPanel({ territoryId, providerId, snapshot, nonce, onClose, onRetry }: { territoryId: string; providerId: number; snapshot: string; nonce: number; onClose: () => void; onRetry: () => void }) {
  const tenant = useMe().data?.tenant.id
  const dlg = useRef<HTMLDialogElement>(null)
  const h = useRef<HTMLHeadingElement>(null)
  const q = useQuery({
    queryKey: ['t', tenant, 'terr', territoryId, 'preview', snapshot, providerId, nonce],
    queryFn: ({ signal }) => unwrap(api.POST('/v1/providers/{provider_id}/decision-preview', { params: { path: { provider_id: providerId } }, body: { territory_id: territoryId, snapshot_ref: snapshot }, signal })),
    staleTime: 0, gcTime: 0, retry: false,
  })
  useEffect(() => { dlg.current?.showModal(); h.current?.focus() }, [])

  // Countdown runs on elapsed browser time against the server's own TTL: server and browser clocks may differ.
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t) }, [])
  const d = q.data
  const remainingS = d && d.status !== 'score_unavailable' ? Math.ceil((Date.parse(d.expires_at) - Date.parse(d.eval_time)) / 1000 - (now - q.dataUpdatedAt) / 1000) : null

  return (
    <dialog ref={dlg} aria-labelledby="pv" onClose={onClose}>
      <h2 id="pv" ref={h} tabIndex={-1}>Live preview</h2>
      {q.isPending && <p role="status" aria-busy="true">Running live check</p>}
      {q.isError && <ErrorNotice error={q.error} onRetry={onRetry} />}
      {d && <PreviewBody p={d} remainingS={remainingS} />}
      <div className="actions">
        {d?.status === 'score_unavailable' && <button onClick={onRetry}>Retry preview</button>}
        <button onClick={() => dlg.current?.close()}>Close</button>
      </div>
    </dialog>
  )
}
