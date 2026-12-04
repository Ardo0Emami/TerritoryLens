import { useMutation } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, unwrap } from '../api/client'
import { ErrorNotice } from '../lib/ui'

type Action = 'prioritize' | 'defer'
type Props = {
  territoryId: string
  providerId: number
  snapshot: string
  previewRef: string | null
  canPrioritize: boolean
  prioritizeWhy: string
  onStale: () => void
}

/** Prioritize and Defer (doc 05 sections 3 and 5). One Idempotency-Key per attempt: generated when
 *  the confirmation opens and reused if the same attempt is retried; a new attempt gets a new key. */
export function DecisionButtons({ territoryId, providerId, snapshot, previewRef, canPrioritize, prioritizeWhy, onStale }: Props) {
  const nav = useNavigate()
  const [open, setOpen] = useState<{ action: Action; key: string } | null>(null)
  const [reason, setReason] = useState('')
  const commit = useMutation({
    mutationFn: ({ action, key }: { action: Action; key: string }) =>
      unwrap(api.POST('/v1/decisions', {
        params: { header: { 'Idempotency-Key': key } },
        body: action === 'prioritize'
          ? { action, provider_id: providerId, territory_id: territoryId, snapshot_ref: snapshot, preview_ref: previewRef }
          : { action, provider_id: providerId, territory_id: territoryId, snapshot_ref: snapshot, reason: reason.trim() || null },
      })),
    onSuccess: (d) => nav(`/decisions/${d.decision_id}`),
  })
  const begin = (action: Action) => { commit.reset(); setReason(''); setOpen({ action, key: crypto.randomUUID?.() ?? [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, '0')).join('') }) }
  const pending = commit.isPending

  return (
    <>
      <div className="actions">
        <button
          aria-disabled={!canPrioritize} aria-describedby="why-p" disabled={pending}
          onClick={() => canPrioritize && begin('prioritize')}
        >Prioritize</button>
        <span id="why-p" className="muted">{canPrioritize ? 'Records a decision and sends an informational note to the CRM.' : prioritizeWhy}</span>
        <button aria-describedby="why-d" disabled={pending} onClick={() => begin('defer')}>Defer</button>
        <span id="why-d" className="muted">Records that you will not act now. No CRM note is sent.</span>
      </div>
      {open && (
        <form className="confirm" aria-labelledby="confirm-h" onSubmit={(e) => { e.preventDefault(); commit.mutate(open) }}>
          <h3 id="confirm-h">{open.action === 'prioritize' ? 'Confirm prioritize' : 'Confirm defer'}</h3>
          {open.action === 'defer' && (
            <label>Reason (optional, up to 280 characters)
              <input value={reason} maxLength={280} onChange={(e) => setReason(e.target.value)} />
            </label>
          )}
          <div className="actions">
            <button type="submit" disabled={pending}>{pending ? 'Recording' : open.action === 'prioritize' ? 'Record prioritize' : 'Record defer'}</button>
            <button type="button" disabled={pending} onClick={() => setOpen(null)}>Cancel</button>
          </div>
        </form>
      )}
      {commit.isError && <ErrorNotice error={commit.error} onRetry={onStale} />}
    </>
  )
}
