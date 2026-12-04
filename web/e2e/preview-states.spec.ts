import { expect, test } from '@playwright/test'
import { DT_10_05, DT_10_15, envelope, setClock, signInAs } from './helpers'

const open = async (page: import('@playwright/test').Page) => {
  await signInAs(page, 'rep-north')
  await page.goto('/t/north-1')
  await page.getByRole('link', { name: 'Dr. Synthetic 1042' }).click()
  await page.getByRole('button', { name: 'Preview' }).click()
  return page.getByRole('dialog')
}
const PREVIEW = /decision-preview/

test('valid preview is labelled live; Prioritize asks for confirmation and sends nothing until then', async ({ page, request }) => {
  const posts: string[] = []
  page.on('request', (r) => r.method() === 'POST' && posts.push(r.url()))
  await setClock(request, DT_10_05)
  const d = await open(page)
  await expect(d.getByText('Eligible')).toBeVisible()
  await expect(d.getByText('Live preview evidence').or(d.getByText(/Live preview evidence: none/))).toBeVisible()
  const prioritize = d.getByRole('button', { name: 'Prioritize' })
  await expect(prioritize).toHaveAttribute('aria-disabled', 'false')
  await prioritize.click()
  await expect(d.getByRole('heading', { name: 'Confirm prioritize' })).toBeVisible()
  await d.getByRole('button', { name: 'Cancel' }).click()
  expect(posts.filter((u) => u.includes('/v1/decisions'))).toEqual([])
})

test('blocked preview explains why Prioritize is disabled while Defer stays available', async ({ page, request }) => {
  await setClock(request, DT_10_15)
  const d = await open(page)
  await expect(d.getByRole('button', { name: 'Defer' })).toBeEnabled()
  await expect(d.getByRole('button', { name: 'Prioritize' })).toHaveAttribute('aria-disabled', 'true')
})

test('blocked preview explains why Prioritize is disabled', async ({ page, request }) => {
  await setClock(request, DT_10_15)
  const d = await open(page)
  await expect(d.getByRole('button', { name: 'Prioritize' })).toHaveAttribute('aria-disabled', 'true')
  await expect(d).toContainText('not eligible for a live prioritize decision')
})

test('a preview expires after its TTL and says so', async ({ page, request }) => {
  await page.clock.install()
  await setClock(request, DT_10_05)
  const d = await open(page)
  await expect(d).toContainText('Preview expires in')
  await page.clock.fastForward(125_000)
  await expect(d.getByText('This preview expired')).toBeVisible()
  await expect(d.getByRole('button', { name: 'Prioritize' })).toHaveAttribute('aria-disabled', 'true')
})

// SCORER_FAULT is an API start-up setting, so the outage response is injected at the network edge;
// the real fault path is covered by tests/integration/test_preview_outage.py.
test('scorer outage: typed panel, snapshot context kept, Prioritize inactive, nothing posted', async ({ page, request }) => {
  await page.route(PREVIEW, (r) =>
    r.fulfill({ json: { status: 'score_unavailable', reasons: ['SCORER_TIMEOUT'], preview_ref: null, can_prioritize: false, evaluated_at: DT_10_05, historical_context: { snapshot_as_of: '2026-01-05T12:00:00Z', rank: 3, score: 73, latest_readiness: null } } }),
  )
  const posts: string[] = []
  page.on('request', (r) => r.url().includes('/v1/decisions') && posts.push(r.url()))
  await setClock(request, DT_10_05)
  const d = await open(page)
  await expect(d.getByRole('alert')).toContainText('Live check unavailable')
  await expect(d).toContainText('rank 3, score 73')
  await expect(d).toContainText('2026-01-05 12:00 UTC')
  await expect(d.getByRole('button', { name: 'Retry preview' })).toBeVisible()
  const prioritize = d.getByRole('button', { name: 'Prioritize' })
  await expect(prioritize).toHaveAttribute('aria-disabled', 'true')
  await prioritize.click({ force: true })
  await expect(d.getByRole('heading', { name: /Confirm/ })).toHaveCount(0)
  expect(posts).toEqual([])
})

test('a conflict is shown inline with a way to try again', async ({ page, request }) => {
  await page.route(PREVIEW, (r) => r.fulfill({ status: 409, json: envelope('dependency_changed', 'Policy changed since preview.', { changed: ['policy_version'] }) }))
  await setClock(request, DT_10_05)
  const d = await open(page)
  await expect(d.getByRole('alert')).toContainText('This changed while you were working')
  await expect(d.getByRole('button', { name: 'Try again' })).toBeVisible()
})
