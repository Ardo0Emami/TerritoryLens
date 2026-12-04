import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'
import { DeliveryBadge, ErrorNotice, QueryState, Utc } from '../lib/ui'
import { useMe } from '../lib/useMe'

type Decision = components['schemas']['Decision']

/** Delivery status (doc 05): polls every 3 s while the CRM note is pending, stops on any other
 *  state, and (TanStack default) while the tab is hidden. */
export function DecisionStatus() {
  const { id = '' } = useParams()
  const me = useMe().data
  const qc = useQueryClient()
  const key = ['t', me?.tenant.id, 'decision', id]
  const q = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => unwrap(api.GET('/v1/decisions/{decision_id}', { params: { path: { decision_id: id } }, signal })),
    refetchInterval: (query) => (query.state.data?.delivery.state === 'pending' ? 3000 : false),
  })
  const retry = useMutation({
    mutationFn: (outboxId: string) => unwrap(api.POST('/v1/outbox/{outbox_id}/retry', { params: { path: { outbox_id: outboxId } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: key }),
  })
  return (
    <>
      <h1 tabIndex={-1}>Delivery status</h1>
      <QueryState q={q} back="/" loading={<p role="status">Loading decision</p>}>
        {(d: Decision) => {
          const dl = d.delivery
          return (
            <>
              <p className="lede">
                {d.action === 'prioritize' ? 'Prioritized' : 'Deferred'} provider {d.provider_id} in {d.territory_id} on <Utc iso={d.created_at} />
              </p>
              <section aria-labelledby="dlv">
                <h2 id="dlv">CRM note</h2>
                <p role="status"><DeliveryBadge state={dl.state} /> {dl.message && <span>{dl.message}</span>}</p>
                <dl className="facts">
                  <dt>Attempts</dt><dd className="num">{dl.attempts}</dd>
                  {dl.last_attempt_at && <><dt>Last attempt</dt><dd><Utc iso={dl.last_attempt_at} /></dd></>}
                  <dt>Updated</dt><dd><Utc iso={dl.updated_at} /></dd>
                  {dl.receipt_id && <><dt>CRM receipt</dt><dd>{dl.receipt_id}</dd></>}
                </dl>
                {dl.state === 'pending' && <p className="muted">Checking again every 3 seconds.</p>}
                {dl.state === 'failed' && dl.outbox_id && (me?.roles.includes('operator')
                  ? <button disabled={retry.isPending} onClick={() => retry.mutate(dl.outbox_id!)}>Retry delivery</button>
                  : <p className="muted">An operator can retry this delivery.</p>)}
                {retry.isError && <ErrorNotice error={retry.error} />}
              </section>
              <section aria-labelledby="rec">
                <h2 id="rec">Decision record</h2>
                <dl className="facts">
                  <dt>Policy</dt><dd>{d.versions.policy_version}</dd>
                  <dt>Model</dt><dd>{d.versions.model_version}</dd>
                  <dt>Features / decision</dt><dd>{d.versions.feature_version} / {d.versions.decision_version}</dd>
                  <dt>Snapshot as of</dt><dd><Utc iso={d.snapshot_as_of} /></dd>
                  <dt>Evidence</dt><dd>{d.evidence_ids.length ? d.evidence_ids.join(', ') : 'none'}</dd>
                </dl>
                <p className="muted">These values are the ones recorded at decision time. They never change.</p>
              </section>
              <p><Link to={`/t/${d.territory_id}`}>Back to {d.territory_id}</Link></p>
            </>
          )
        }}
      </QueryState>
    </>
  )
}
