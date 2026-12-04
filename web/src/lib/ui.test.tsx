import type { ComponentProps } from 'react'
import { render as rtlRender, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { DeliveryBadge, ReadinessCell } from './ui'
import { PreviewBody } from '../screens/PreviewPanel'

const ctx = { territoryId: 'north-1', providerId: 1042, snapshot: 'snap', onStale: () => {} }
const render = (ui: React.ReactElement) => rtlRender(<QueryClientProvider client={new QueryClient()}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>)

test('a blocked row names the reason, its UTC until time and when it was evaluated', () => {
  render(<ReadinessCell r={{ status: 'blocked', reasons: ['COOLDOWN_ACTIVE'], until: '2026-01-08T10:00:00Z', evaluated_at: '2026-01-06T10:15:00Z' }} />)
  expect(screen.getByText(/Blocked/)).toBeInTheDocument()
  expect(screen.getByText('Cooldown active until 2026-01-08 10:00 UTC')).toBeInTheDocument()
  expect(screen.getByText('2026-01-06 10:15 UTC')).toBeInTheDocument()
})

test('a scorer outage keeps the snapshot context, claims nothing and disables prioritize', () => {
  render(
    <PreviewBody
      remainingS={null}
      ctx={ctx}
      p={{ status: 'score_unavailable', reasons: ['SCORER_TIMEOUT'], preview_ref: null, can_prioritize: false, evaluated_at: '2026-01-06T10:15:00Z', historical_context: { snapshot_as_of: '2026-01-05T12:00:00Z', rank: 3, score: 73 } }}
    />,
  )
  expect(screen.getByRole('alert')).toHaveTextContent('Live check unavailable')
  expect(screen.getByText(/rank 3, score 73/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Prioritize' })).toHaveAttribute('aria-disabled', 'true')
})

test('an eligible preview is not eligible once expired', () => {
  const p: ComponentProps<typeof PreviewBody>['p'] = { status: 'eligible', preview_ref: 'x', expires_at: '2026-01-06T10:17:00Z', eval_time: '2026-01-06T10:15:00Z', known_cut: '2026-01-06T10:15:00Z', reasons: [], reevaluate_at: null, evidence: [], contributions: [], versions: { policy_version: 'v4', model_version: 'm', feature_version: 'f1', decision_version: 'd1' }, scorer: { mode: 'local' }, can_prioritize: true, historical_context: { snapshot_as_of: '2026-01-05T12:00:00Z', rank: 3, score: 73 } }
  render(<PreviewBody p={p} remainingS={0} ctx={ctx} />)
  expect(screen.getByText('This preview expired')).toBeInTheDocument()
})

test('an eligible live preview enables Prioritize, and it asks for confirmation before recording', async () => {
  const p: ComponentProps<typeof PreviewBody>['p'] = { status: 'eligible', preview_ref: 'x', expires_at: '2026-01-06T10:17:00Z', eval_time: '2026-01-06T10:15:00Z', known_cut: '2026-01-06T10:15:00Z', reasons: [], reevaluate_at: null, evidence: [], contributions: [], versions: { policy_version: 'v4', model_version: 'm', feature_version: 'f1', decision_version: 'd1' }, scorer: { mode: 'local' }, can_prioritize: true, historical_context: { snapshot_as_of: '2026-01-05T12:00:00Z', rank: 3, score: 73 } }
  render(<PreviewBody p={p} remainingS={60} ctx={ctx} />)
  const b = screen.getByRole('button', { name: 'Prioritize' })
  expect(b).toHaveAttribute('aria-disabled', 'false')
  await userEvent.click(b)
  expect(screen.getByRole('heading', { name: 'Confirm prioritize' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Defer' })).toBeEnabled()
})

test('delivery states are named in text, not by colour alone', () => {
  render(<><DeliveryBadge state="synced" /><DeliveryBadge state="unknown" /></>)
  expect(screen.getByText(/Synced/)).toBeInTheDocument()
  expect(screen.getByText(/Unknown/)).toBeInTheDocument()
})
