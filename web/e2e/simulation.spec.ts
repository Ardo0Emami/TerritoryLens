import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { signInAs } from './helpers'

const THU_11 = '2026-01-08T11:00:00Z'
const OP = { 'X-Demo-Principal': 'op-north' }

async function audit(page: Page, info: TestInfo, name: string) {
  const r = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze()
  await info.attach(`axe-${name}.json`, { body: JSON.stringify(r.violations, null, 2), contentType: 'application/json' })
  expect(r.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical'), name).toEqual([])
}

// Runs last: it publishes v5, so the shared database is reseeded afterwards.
test.afterAll(async ({ playwright }) => {
  const ctx = await playwright.request.newContext({ baseURL: process.env.BASE_URL ?? 'http://localhost:8080' })
  await ctx.post('/_demo/reset')
  await ctx.dispose()
})
test.describe.configure({ mode: 'serial' })

test('operator simulates a 72 h draft, reads counts and overlap, and publishes v5', async ({ page, request }, info) => {
  expect((await request.post('/_demo/clock', { data: { now: THU_11, sync: true } })).ok()).toBe(true)
  await signInAs(page, 'op-north')
  await page.goto('/policies')
  await expect(page.getByRole('heading', { name: 'Live policy v4' })).toBeVisible()
  await audit(page, info, 'policies')

  await page.getByLabel('New draft cooldown (hours)').fill('72')
  await page.getByRole('button', { name: 'Create draft' }).click()
  await expect(page.getByRole('heading', { name: 'Compare draft policy' })).toBeVisible()
  await page.getByRole('button', { name: 'Compare with v4' }).click()

  await expect(page.getByRole('status').filter({ hasText: 'Complete' })).toBeVisible({ timeout: 45_000 })
  await expect(page.getByText('providers evaluated under both policies')).toBeVisible()
  await expect(page.getByRole('row', { name: /Eligible/ })).toContainText('−1')
  await expect(page.getByRole('row', { name: /Blocked/ })).toContainText('+1')
  await expect(page.getByText(/\d+ of \d+/).first()).toBeVisible()
  await expect(page.getByText(/Provider 1042:.*Cooldown active until 2026-01-09 10:00 UTC/)).toBeVisible()
  await audit(page, info, 'simulation')

  await page.getByRole('link', { name: 'Review and publish as v5' }).click()
  await expect(page.getByRole('heading', { name: 'Publish policy' })).toBeFocused()
  await audit(page, info, 'publish')
  await page.getByLabel('Reason for the change').fill('Longer cooldown after digital touches')
  await page.getByRole('button', { name: 'Publish v5' }).click()
  await expect(page.getByText('v5 replaced v4.')).toBeVisible()

  expect((await request.get('/v1/me', { headers: OP })).ok()).toBe(true)
  expect((await (await request.get('/v1/me', { headers: OP })).json()).active_policy_version).toBe('v5')
})

test('a publish that lost the race shows the conflict and publishes nothing', async ({ page, request }) => {
  const mk = async (hours: number) => (await request.post('/v1/policies/br-north/drafts', { headers: OP, data: { cooldown_hours: hours } })).json()
  const mine = await mk(96)
  const other = await mk(100)
  await signInAs(page, 'op-north')
  await page.goto(`/policies/br-north/publish?draft=${mine.draft_id}&v=${mine.draft_version}`)
  await page.getByLabel('Reason for the change').fill('Reviewing while someone else publishes')
  const rival = await request.post('/v1/policies/br-north/publish', {
    headers: OP,
    data: { draft_id: other.draft_id, candidate_draft_version: 1, checksum: other.checksum, expected_prior_version: 'v5', reason: 'Rival publish' },
  })
  expect(rival.ok()).toBe(true)

  await page.getByRole('button', { name: 'Publish v6' }).click()
  const alert = page.getByRole('alert')
  await expect(alert).toContainText('The live policy changed while you were reviewing')
  await expect(alert).toContainText('It is now v6')
  await expect(alert).toBeFocused()
  expect((await (await request.get('/v1/me', { headers: OP })).json()).active_policy_version).toBe('v6')
})

test('a rep sees the forbidden state on the policy screens', async ({ page }) => {
  await signInAs(page, 'rep-north')
  await page.goto('/policies/br-north/simulate?draft=none')
  await expect(page.getByText('This needs the operator role.')).toBeVisible()
})
