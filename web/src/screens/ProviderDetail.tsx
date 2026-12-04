import { useQuery } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { api, unwrap } from '../api/client'
import { QueryState, RankPlate, ReadinessCell, Utc } from '../lib/ui'
import { useMe } from '../lib/useMe'
import { Contributions, EvidenceTable, PreviewPanel } from './PreviewPanel'

export function ProviderDetail() {
  const { territoryId = '', providerId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const snapshot = params.get('snapshot') ?? ''
  const tenant = useMe().data?.tenant.id
  const opener = useRef<HTMLButtonElement>(null)
  const [nonce, setNonce] = useState(0)
  const q = useQuery({
    queryKey: ['t', tenant, 'terr', territoryId, 'detail', snapshot, Number(providerId)],
    queryFn: ({ signal }) => unwrap(api.GET('/v1/providers/{provider_id}/recommendation-detail', { params: { path: { provider_id: Number(providerId) }, query: { snapshot_ref: snapshot } }, signal })),
  })
  const back = `/t/${territoryId}`
  const open = params.get('panel') === 'preview'

  return (
    <>
      <p><Link to={back}>Back to list</Link></p>
      <h1 tabIndex={-1}>Provider {providerId}</h1>
      <QueryState q={q} back={back} loading={<p role="status">Loading provider detail</p>}>
        {(d) => (
          <>
            <p className="lede">{d.provider.name} <span className="muted">{d.provider.specialty}</span></p>
            <p className="notice-fixed">Rank and score describe the snapshot, not today. Readiness below is the latest recorded value.</p>
            <section aria-labelledby="snap">
              <h2 id="snap">Snapshot evidence (historical)</h2>
              <p><RankPlate rank={d.rank} /> <span className="num">score {d.score ?? 'none'}</span> <span className="muted">From snapshot <Utc iso={d.snapshot.as_of} />, policy {d.snapshot.policy_version}, model {d.snapshot.model_version}, features {d.snapshot.feature_version}</span></p>
              <Contributions rows={d.contributions} />
              <EvidenceTable rows={d.evidence} label="Snapshot evidence (historical)" />
              <p className="muted">Coverage window <Utc iso={d.coverage.window_start} /> to <Utc iso={d.coverage.window_end} />, {d.coverage.complete ? 'complete' : 'incomplete'}.</p>
            </section>
            <section aria-labelledby="rec">
              <h2 id="rec">Recorded readiness</h2>
              {d.latest_readiness ? <><ReadinessCell r={d.latest_readiness} /> <span className="muted">recorded <Utc iso={d.latest_readiness.recorded_at} />, policy {d.latest_readiness.policy_version}</span></> : <p className="muted">No readiness recorded.</p>}
              {d.delivery
                ? <p>Latest decision: <Link to={`/decisions/${d.delivery.decision_id}`}>delivery {d.delivery.state}</Link> <span className="muted">updated <Utc iso={d.delivery.updated_at} /></span></p>
                : <p className="muted">No decision recorded for this provider.</p>}
            </section>
            <button ref={opener} onClick={() => { setNonce((n) => n + 1); setParams((p) => (p.set('panel', 'preview'), p)) }}>Preview</button>
            {open && (
              <PreviewPanel
                key={nonce}
                territoryId={territoryId}
                providerId={Number(providerId)}
                snapshot={snapshot}
                nonce={nonce}
                onRetry={() => setNonce((n) => n + 1)}
                onClose={() => { setParams((p) => (p.delete('panel'), p)); opener.current?.focus() }}
              />
            )}
          </>
        )}
      </QueryState>
    </>
  )
}
