import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { api, ApiError, unwrap } from '../api/client'
import { formatUtc, normalize } from '../lib/format'
import { Notice, QueryState, RankPlate, ReadinessCell, Utc } from '../lib/ui'
import { useMe } from '../lib/useMe'

export function TerritoryList() {
  const { territoryId = '' } = useParams()
  const me = useMe().data
  const qc = useQueryClient()
  const [params, setParams] = useSearchParams()
  const filters = normalize(params.getAll('specialty')) // the URL is the only filter state
  const key = ['t', me?.tenant.id, 'terr', territoryId, 'recs', { specialty: filters }] as const
  const caption = useRef<HTMLTableCaptionElement>(null)
  const [restarted, setRestarted] = useState(false)

  const q = useInfiniteQuery({
    queryKey: key,
    initialPageParam: undefined as string | undefined,
    // signal aborts the superseded request when the key changes; no placeholderData, so old rows never show.
    queryFn: ({ pageParam, signal }) =>
      unwrap(api.GET('/v1/territories/{territory_id}/recommendations', { params: { path: { territory_id: territoryId }, query: { specialty: filters, cursor: pageParam, limit: 50 } }, signal })),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  })

  useEffect(() => { if (restarted && q.data) caption.current?.focus() }, [restarted, q.data])

  async function loadMore() {
    const r = await q.fetchNextPage()
    if (r.error instanceof ApiError && r.error.status === 410) {
      await qc.resetQueries({ queryKey: key }) // restart at page 1, filters kept
      setRestarted(true)
    }
  }

  function apply(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const v = String(new FormData(e.currentTarget).get('specialty') ?? '')
    setRestarted(false)
    setParams(normalize(v.split(',')).map((s) => ['specialty', s] as [string, string]))
  }

  const territory = me?.territories.find((t) => t.id === territoryId)
  return (
    <>
      <h1 tabIndex={-1}>{territory?.name ?? territoryId}</h1>
      <form className="filters" onSubmit={apply} key={filters.join(',')}>
        <label>Specialty<input name="specialty" defaultValue={filters.join(', ')} placeholder="cardiology, oncology" /></label>
        <button type="submit">Apply</button>
        {filters.length > 0 && <button type="button" onClick={() => setParams({})}>Clear filters</button>}
      </form>
      <QueryState
        q={{ ...q, data: q.data?.pages, isError: q.isError && !q.data }}
        back="/"
        loading={<><p role="status">Loading recommendations</p><table className="grid"><tbody>{[0, 1, 2, 3, 4].map((i) => <tr key={i} className="skel">{[0, 1, 2, 3, 4].map((c) => <td key={c} />)}</tr>)}</tbody></table></>}
      >
        {(pages) => {
          const snap = pages[0]!.snapshot
          const rows = pages.flatMap((p) => p.items)
          const newer = me?.territories.find((t) => t.id === territoryId)?.snapshot
          const outdated = newer && newer.generation > snap.generation
          if (!rows.length)
            return filters.length
              ? <Notice kind="status" title="No providers match these filters" action={<button onClick={() => setParams({})}>Clear filters</button>} />
              : <Notice kind="status" title={`No recommendations in this snapshot (as of ${formatUtc(snap.as_of)})`} />
          const more = Boolean(pages.at(-1)!.next_cursor)
          return (
            <>
              {outdated && <Notice kind="status" title={`Showing the snapshot from ${formatUtc(snap.as_of)}`}>A newer snapshot exists.<button onClick={() => void qc.resetQueries({ queryKey: key })}>Refresh</button></Notice>}
              {restarted && <Notice kind="status" title="This list expired and was restarted">Showing page 1 of the current snapshot with your filters kept.</Notice>}
              <div className="scroll" role="region" aria-label="Recommendations" tabIndex={0}>
                <table className="grid">
                  <caption ref={caption} tabIndex={-1}>
                    {territory?.name ?? territoryId}: {rows.length} providers{filters.length ? `, specialty ${filters.join(', ')}` : ''}.
                    <span className="muted"> From snapshot <Utc iso={snap.as_of} />, policy {snap.policy_version}.</span>
                  </caption>
                  <thead>
                    <tr><th scope="col">Provider</th><th scope="col">Specialty</th><th scope="col">Snapshot rank</th><th scope="col">Score</th><th scope="col">Current readiness</th></tr>
                  </thead>
                  <tbody>
                    {rows.map((r) => (
                      <tr key={r.provider_id}>
                        <th scope="row"><Link to={`/t/${territoryId}/providers/${r.provider_id}?snapshot=${encodeURIComponent(snap.ref)}`}>{r.name ?? `Provider ${r.provider_id}`}</Link><span className="muted">ID {r.provider_id}</span></th>
                        <td>{r.specialty}</td>
                        <td><RankPlate rank={r.rank} /></td>
                        <td className="num">{r.score}</td>
                        <td>{r.current_readiness ? <ReadinessCell r={r.current_readiness} /> : <span className="muted">Not recorded</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p role="status">{rows.length} providers shown{more ? ', more available' : ''}</p>
              {more && <button onClick={() => void loadMore()} disabled={q.isFetchingNextPage}>{q.isFetchingNextPage ? 'Loading' : 'Load more'}</button>}
              {q.isFetchNextPageError && !(q.error instanceof ApiError && q.error.status === 410) && <Notice kind="alert" title="Could not load the next page">{q.error instanceof ApiError ? `${q.error.message} Reference: ${q.error.traceId}` : 'Network error'}</Notice>}
            </>
          )
        }}
      </QueryState>
    </>
  )
}
