import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import { setClock, signInAs } from './helpers'

const FRI_10 = '2026-01-09T10:00:00Z'
const FRI_10_05 = '2026-01-09T10:05:00Z'

// The Fri 10:00 sync moves the shared feed checkpoint, so restore the seeded Monday sync for later specs.
test.afterAll(async ({ playwright }) => {
  const ctx = await playwright.request.newContext({ baseURL: process.env.BASE_URL ?? 'http://localhost:8080' })
  await ctx.post('/_demo/clock', { data: { now: '2026-01-05T11:30:00Z', sync: true } })
  await ctx.dispose()
})

// Policy v4 timeline (the v5 publish arrives in D1): after the Fri 10:00 sync the 48 h cooldown from
// Tue 10:00 is over, so 1042 is eligible; the dispatcher then delivers the CRM note.
test('Friday: sync, preview, prioritize, and delivery reaches synced', async ({ page, request }) => {
  expect((await request.post('/_demo/clock', { data: { now: FRI_10, sync: true } })).ok()).toBe(true)
  await setClock(request, FRI_10_05)
  await signInAs(page, 'rep-north')
  await page.goto('/t/north-1')
  await page.getByRole('link', { name: 'Dr. Synthetic 1042' }).click()
  await page.getByRole('button', { name: 'Preview' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('Eligible')).toBeVisible()

  await dialog.getByRole('button', { name: 'Prioritize' }).click()
  await dialog.getByRole('button', { name: 'Record prioritize' }).click()

  await expect(page).toHaveURL(/\/decisions\/[0-9a-f-]{36}$/)
  await expect(page.getByRole('heading', { name: 'Delivery status' })).toBeFocused()
  await expect(page.getByText('Prioritized provider 1042 in north-1')).toBeVisible()
  const status = page.getByRole('region', { name: 'CRM note' })
  await expect(status).toContainText('Synced', { timeout: 45_000 }) // polls every 3 s while pending
  await expect(status).toContainText('CRM accepted the note.')
  await expect(status).toContainText(/rcpt-\d+/)
  await expect(page.getByText('Policy')).toBeVisible()

  const r = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze()
  expect(r.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')).toEqual([])

  // the provider page now points at the delivery
  await page.goto('/t/north-1')
  await page.getByRole('link', { name: 'Dr. Synthetic 1042' }).click()
  await expect(page.getByRole('link', { name: 'delivery synced' })).toBeVisible()
})

test('Defer records a decision with no CRM note', async ({ page, request }) => {
  await setClock(request, FRI_10_05)
  await signInAs(page, 'rep-north')
  await page.goto('/t/north-1')
  await page.getByRole('link', { name: 'Dr. Synthetic 1042' }).click()
  await page.getByRole('button', { name: 'Preview' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button', { name: 'Defer' }).click()
  await dialog.getByLabel(/Reason/).fill('Visiting next week')
  await dialog.getByRole('button', { name: 'Record defer' }).click()
  await expect(page.getByText('Deferred provider 1042 in north-1')).toBeVisible()
  await expect(page.getByText('No CRM note is sent for a defer.')).toBeVisible()
})
