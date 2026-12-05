import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Link, Route, Routes, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ApiError, api, unwrap } from '../api/client'
import type { components } from '../api/schema'
import { reasonText } from '../lib/format'
import { ErrorNotice, Notice, QueryState, StatusBadge, Utc } from '../lib/ui'
import { useMe } from '../lib/useMe'

type PolicyList = components['schemas']['PolicyList']
type Draft = components['schemas']['PolicyDraft']
type Sim = components['schemas']['SimulationView']
type Result = components['schemas']['SimulationResult']

const KEY = ['policies']
const usePolicies = () => useQuery({ queryKey: KEY, queryFn: () => unwrap(api.GET('/v1/policies')) })
const nextVersion = (v: string) => `v${Number(v.slice(1)) + 1}`
const signed = (n = 0) => (n > 0 ? `+${n}` : n < 0 ? `−${n * -1}` : '0')
const bp = (n: number) => (n / 10000).toFixed(4)
const hours = (h: number) => `${h} h`

/** Operators only: a rep sees the forbidden state (doc 05). */
export function Policies() {
  const roles = useMe().data?.roles ?? []
  if (!roles.includes('operator'))
    return <><h1 tabIndex={-1}>Policies</h1><ErrorNotice error={new ApiError(403, 'forbidden', 'Operators only.', undefined, { required_role: 'operator' })} back="/" /></>
  return (
    <Routes>
      <Route index element={<PolicyHome />} />
      <Route path=":policyId/simulate" element={<Simulate />} />
      <Route path=":policyId/publish" element={<Publish />} />
    </Routes>
  )
}

/** A conflict is announced and focused: the operator must read what changed. */
function Alert({ title, children }: { title: string; children?: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => ref.current?.focus(), [])
  return <div className="notice" role="alert" tabIndex={-1} ref={ref}><strong>{title}</strong>{children && <p>{children}</p>}</div>
}

function PolicyHome() {
  const q = usePolicies()
  const qc = useQueryClient()
  const nav = useNavigate()
  const [cooldown, setCooldown] = useState('72')
  const create = useMutation({
    mutationFn: (p: PolicyList) => unwrap(api.POST('/v1/policies/{id}/drafts', { params: { path: { id: p.policy_id } }, body: { cooldown_hours: Number(cooldown) } })),
    onSuccess: (d, p) => { void qc.invalidateQueries({ queryKey: KEY }); nav(`/policies/${p.policy_id}/simulate?draft=${d.draft_id}`) },
  })
  return (
    <>
      <h1 tabIndex={-1}>Policies</h1>
      <QueryState q={q} back="/" loading={<p role="status">Loading policies</p>}>
        {(p) => (
          <>
            <section aria-labelledby="live">
              <h2 id="live">Live policy {p.published.policy_version}</h2>
              <dl className="facts">
                <dt>Cooldown</dt><dd className="num">{hours(p.published.cooldown_hours)}</dd>
                <dt>Feed freshness limit</dt><dd className="num">{p.published.freshness_max_age_minutes} min</dd>
                {p.published.published_at && <><dt>Published</dt><dd><Utc iso={p.published.published_at} /></dd></>}
              </dl>
              <p className="muted">Readiness previews use this policy. Existing snapshots keep the policy they were built with.</p>
            </section>
            <section aria-labelledby="drafts">
              <h2 id="drafts">Drafts</h2>
              {p.drafts.length === 0 && <p>No drafts yet. Start one to compare a different cooldown.</p>}
              <ul className="picker">
                {p.drafts.map((d) => (
                  <li key={d.draft_id}><Link to={`/policies/${p.policy_id}/simulate?draft=${d.draft_id}`}>Draft {d.draft_id.slice(0, 8)} · {hours(d.cooldown_hours)} (version {d.draft_version}, based on {d.base_policy_version})</Link></li>
                ))}
              </ul>
              <form className="filters" onSubmit={(e) => { e.preventDefault(); create.mutate(p) }}>
                <label>New draft cooldown (hours)
                  <input type="number" min={0} max={720} step={1} required value={cooldown} onChange={(e) => setCooldown(e.target.value)} />
                </label>
                <button disabled={create.isPending}>Create draft</button>
              </form>
              {create.isError && <ErrorNotice error={create.error} />}
            </section>
          </>
        )}
      </QueryState>
    </>
  )
}

const jobText: Record<Sim['state'], [string, string]> = {
  queued: ['Queued', '…'], running: ['Running', '…'], complete: ['Complete', '✓'], failed: ['Failed', '✕'],
}
const JobBadge = ({ state }: { state: Sim['state'] }) => (
  <span className={`badge badge-job-${state}`}><span aria-hidden="true">{jobText[state][1]}</span> {jobText[state][0]}</span>
)

function Simulate() {
  const { policyId = '' } = useParams()
  const [sp, setSp] = useSearchParams()
  const draftId = sp.get('draft') ?? ''
  const resultId = sp.get('result')
  const qc = useQueryClient()
  const q = usePolicies()
  const draft = q.data?.drafts.find((d) => d.draft_id === draftId)
  const [cooldown, setCooldown] = useState<string | null>(null)

  const save = useMutation({
    mutationFn: (d: Draft) => unwrap(api.PUT('/v1/policies/{id}/drafts/{draft_id}', { params: { path: { id: policyId, draft_id: d.draft_id } }, body: { cooldown_hours: Number(cooldown), draft_version: d.draft_version } })),
    onSuccess: () => { setCooldown(null); void qc.invalidateQueries({ queryKey: KEY }) },
  })
  const submit = useMutation({
    mutationFn: (d: Draft) => unwrap(api.POST('/v1/policies/{id}/simulation', { params: { path: { id: policyId } }, body: { draft_id: d.draft_id, draft_version: d.draft_version } })),
    onSuccess: (r) => setSp({ draft: draftId, result: r.result_id }),
  })
  const sim = useQuery({
    queryKey: ['simulation', resultId],
    enabled: !!resultId,
    queryFn: ({ signal }) => unwrap(api.GET('/v1/simulations/{result_id}', { params: { path: { result_id: resultId! } }, signal })),
    refetchInterval: (query) => (query.state.data && ['queued', 'running'].includes(query.state.data.state) ? query.state.data.poll_after_ms : false),
  })

  return (
    <>
      <h1 tabIndex={-1}>Compare draft policy</h1>
      <p><Link to="/policies">Back to policies</Link></p>
      <QueryState q={q} back="/policies" loading={<p role="status">Loading draft</p>}>
        {(p) => !draft ? <ErrorNotice error={new ApiError(404, 'not_found', '')} back="/policies" /> : (
          <>
            <section aria-labelledby="draft">
              <h2 id="draft">Draft, version {draft.draft_version}</h2>
              <form className="filters" onSubmit={(e: FormEvent) => { e.preventDefault(); save.mutate(draft) }}>
                <label>Cooldown (hours)
                  <input type="number" min={0} max={720} step={1} required value={cooldown ?? String(draft.cooldown_hours)} onChange={(e) => setCooldown(e.target.value)} />
                </label>
                <button disabled={save.isPending || cooldown === null}>Save draft</button>
              </form>
              <p className="muted">Based on {draft.base_policy_version}, live cooldown {hours(p.published.cooldown_hours)}. Saving creates a new draft version; earlier simulations keep the version they ran with.</p>
              {save.isError && (save.error instanceof ApiError && save.error.code === 'draft_version_conflict'
                ? <Alert title="This draft changed while you were working">Someone saved a newer version. Reload to see it; nothing of yours was saved. <button onClick={() => { save.reset(); setCooldown(null); void qc.invalidateQueries({ queryKey: KEY }) }}>Reload draft</button></Alert>
                : <ErrorNotice error={save.error} />)}
            </section>
            <section aria-labelledby="run">
              <h2 id="run">Simulation</h2>
              <p>Runs the {p.published.policy_version} policy and this draft over the same providers, snapshot and time, and compares the outcome.</p>
              <button disabled={submit.isPending || cooldown !== null} aria-disabled={cooldown !== null} onClick={() => cooldown === null && submit.mutate(draft)}>Compare with {p.published.policy_version}</button>
              {cooldown !== null && <p className="muted">Save the draft first: the simulation uses the saved version.</p>}
              {submit.isError && (submit.error instanceof ApiError && submit.error.code === 'draft_version_conflict'
                ? <Alert title="This draft changed while you were working">Reload the draft, then run the comparison again.</Alert>
                : <ErrorNotice error={submit.error} onRetry={() => submit.mutate(draft)} />)}
              {resultId && <QueryState q={sim} back="/policies" loading={<p role="status">Loading simulation</p>}>{(s) => <SimView sim={s} draft={draft} live={p.published.policy_version} policyId={policyId} />}</QueryState>}
            </section>
          </>
        )}
      </QueryState>
    </>
  )
}

function SimView({ sim, draft, live, policyId }: { sim: Sim; draft: Draft; live: string; policyId: string }) {
  const r = sim.result
  const moved = sim.draft_version !== draft.draft_version
  return (
    <div className="sim" aria-live="polite">
      <p role="status"><JobBadge state={sim.state} /> {sim.state === 'queued' && 'Waiting for a worker. Checking again every second.'}{sim.state === 'running' && 'Evaluating providers. Checking again every second.'}</p>
      <dl className="facts">
        <dt>Draft version simulated</dt><dd className="num">{sim.draft_version}</dd>
        <dt>Evaluated at</dt><dd><Utc iso={sim.pinned.eval_time} /></dd>
        <dt>Model</dt><dd>{sim.pinned.model_version}</dd>
      </dl>
      {sim.state === 'failed' && <Notice kind="alert" title="The simulation failed">{sim.error?.message}</Notice>}
      {moved && <Notice kind="status" title={`This result is for draft version ${sim.draft_version}`}>The draft is now version {draft.draft_version}. Run the comparison again to see it.</Notice>}
      {r && <ResultView r={r} live={live} />}
      {r && !moved && (
        <p className="actions">
          <Link className="btn" to={`/policies/${policyId}/publish?draft=${draft.draft_id}&v=${draft.draft_version}`}>Review and publish as {nextVersion(live)}</Link>
        </p>
      )}
    </div>
  )
}

function ResultView({ r, live }: { r: Result; live: string }) {
  const statuses = Object.keys(r.baseline.counts)
  const reasons = Object.keys(r.baseline.reasons).filter((k) => r.baseline.reasons[k] || r.candidate.reasons[k])
  const o = r.overlap
  const rows = Math.max(r.top20.baseline.length, r.top20.candidate.length)
  const base = `${live} (${hours(r.baseline.cooldown_hours)})`
  const cand = `Draft (${hours(r.candidate.cooldown_hours)})`
  return (
    <>
      <p className="denominator">
        <strong className="num">{r.denominator}</strong> providers evaluated under both policies. Every provider is counted once in each column.
      </p>
      <div className="scroll"><table className="grid">
        <caption>Readiness of {r.denominator} providers</caption>
        <thead><tr><th scope="col">Status</th><th scope="col">{base}</th><th scope="col">{cand}</th><th scope="col">Change</th></tr></thead>
        <tbody>
          {statuses.map((s) => (
            <tr key={s}><th scope="row"><StatusBadge status={s} /></th><td className="num">{r.baseline.counts[s]}</td><td className="num">{r.candidate.counts[s]}</td><td className="num">{signed(r.delta.counts[s])}</td></tr>
          ))}
        </tbody>
      </table></div>
      {reasons.length > 0 && (
        <div className="scroll"><table className="grid">
          <caption>Providers by reason (a provider can have more than one)</caption>
          <thead><tr><th scope="col">Reason</th><th scope="col">{base}</th><th scope="col">{cand}</th><th scope="col">Change</th></tr></thead>
          <tbody>
            {reasons.map((k) => (
              <tr key={k}><th scope="row">{reasonText(k)}</th><td className="num">{r.baseline.reasons[k]}</td><td className="num">{r.candidate.reasons[k]}</td><td className="num">{signed(r.delta.reasons[k])}</td></tr>
            ))}
          </tbody>
        </table></div>
      )}
      <h3>Top-20 overlap</h3>
      <p className="denominator">
        <strong className="num">{o.intersection} of {o.union}</strong> providers in either top-20 list are in both (Jaccard {bp(o.jaccard_bp)}). {live}: {o.baseline_size} eligible listed, draft: {o.candidate_size}.
      </p>
      <h3>Changed providers</h3>
      {r.changed_providers.length === 0 ? <p>No provider changes status or reason.</p> : (
        <ul>
          {r.changed_providers.map((c) => (
            <li key={c.provider_id}>Provider {c.provider_id}: <StatusBadge status={c.from_status} /> to <StatusBadge status={c.to_status} /> {c.reason && <span className="reason">{reasonText(c.reason, c.reevaluate_at)}</span>}</li>
          ))}
        </ul>
      )}
      <div className="scroll"><table className="grid">
        <caption>Top-20 ranking by score</caption>
        <thead><tr><th scope="col">Rank</th><th scope="col">{base}</th><th scope="col">{cand}</th></tr></thead>
        <tbody>
          {Array.from({ length: rows }, (_, i) => {
            const a = r.top20.baseline[i], b = r.top20.candidate[i]
            return <tr key={i}><th scope="row">#{i + 1}</th><td>{a ? `Provider ${a.provider_id} · score ${a.score}` : '–'}</td><td>{b ? `Provider ${b.provider_id} · score ${b.score}` : '–'}</td></tr>
          })}
        </tbody>
      </table></div>
    </>
  )
}

function Publish() {
  const { policyId = '' } = useParams()
  const [sp] = useSearchParams()
  const draftId = sp.get('draft') ?? ''
  const v = Number(sp.get('v'))
  const qc = useQueryClient()
  const q = usePolicies()
  const [reason, setReason] = useState('')
  // the prior version the operator reviewed; a later change is a conflict, never a silent rebase
  const prior = useRef<string | null>(null)
  if (q.data && prior.current === null) prior.current = q.data.published.policy_version
  const draft = q.data?.drafts.find((d) => d.draft_id === draftId)
  const reviewed = prior.current ?? ''
  const pub = useMutation({
    mutationFn: (d: Draft) => unwrap(api.POST('/v1/policies/{id}/publish', { params: { path: { id: policyId } }, body: { draft_id: d.draft_id, candidate_draft_version: v, checksum: d.checksum, expected_prior_version: reviewed, reason: reason.trim() } })),
    onSuccess: () => void qc.invalidateQueries({ queryKey: KEY }),
  })
  const err = pub.error instanceof ApiError ? pub.error : null
  const reload = () => { pub.reset(); prior.current = null; void qc.invalidateQueries({ queryKey: KEY }) }
  return (
    <>
      <h1 tabIndex={-1}>Publish policy</h1>
      <p><Link to={`/policies/${policyId}/simulate?draft=${draftId}`}>Back to comparison</Link></p>
      <QueryState q={q} back="/policies" loading={<p role="status">Loading policy</p>}>
        {(p) => {
          if (pub.isSuccess) return (
            <Notice kind="status" title={`Published ${pub.data.policy_version}`}>
              {pub.data.policy_version} replaced {pub.data.previous_version}. New previews use {pub.data.policy_version} now; existing snapshots keep {pub.data.previous_version}. <Link to="/policies">Back to policies</Link>
            </Notice>
          )
          if (!draft) return <ErrorNotice error={new ApiError(404, 'not_found', '')} back="/policies" />
          const changed = draft.draft_version !== v
          return (
            <form onSubmit={(e) => { e.preventDefault(); pub.mutate(draft) }}>
              <p className="lede">Publish draft {draft.draft_id.slice(0, 8)} as <strong>{nextVersion(reviewed)}</strong>, replacing {reviewed}.</p>
              <dl className="facts">
                <dt>Cooldown</dt><dd className="num">{hours(p.published.cooldown_hours)} now, {hours(draft.cooldown_hours)} after</dd>
                <dt>Draft version</dt><dd className="num">{v}</dd>
                <dt>Checksum</dt><dd>{draft.checksum}</dd>
              </dl>
              {changed && <Alert title={`The draft is now version ${draft.draft_version}`}>You reviewed version {v}. Go back, run the comparison for the new version, and publish from there.</Alert>}
              {err?.code === 'policy_version_conflict' && (
                <Alert title="The live policy changed while you were reviewing">It is now {String(err.details.current_version)}. Nothing was published. <button type="button" onClick={reload}>Reload policy</button></Alert>
              )}
              {err?.code === 'draft_version_conflict' && (
                <Alert title="The draft changed while you were reviewing">{err.message} Nothing was published. <button type="button" onClick={reload}>Reload policy</button></Alert>
              )}
              {pub.isError && err?.code !== 'policy_version_conflict' && err?.code !== 'draft_version_conflict' && <ErrorNotice error={pub.error} onRetry={() => pub.mutate(draft)} />}
              <div className="confirm">
                <label>Reason for the change
                  <textarea required maxLength={500} rows={3} value={reason} onChange={(e) => setReason(e.target.value)} />
                </label>
                <p className="actions"><button disabled={pub.isPending || changed || !reason.trim()}>Publish {nextVersion(reviewed)}</button></p>
                <p className="muted">Recorded in the audit log with your name, the prior and new version, and this reason.</p>
              </div>
            </form>
          )
        }}
      </QueryState>
    </>
  )
}
