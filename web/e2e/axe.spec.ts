import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { DT_10_15, setClock, signInAs } from './helpers'

async function audit(page: Page, info: TestInfo, name: string) {
  const r = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze()
  await info.attach(`axe-${name}.json`, { body: JSON.stringify(r.violations, null, 2), contentType: 'application/json' })
  expect(r.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical'), name).toEqual([])
}

test('list, detail and open preview have no serious or critical axe violations', async ({ page, request }, info) => {
  await setClock(request, DT_10_15)
  await signInAs(page, 'rep-north')
  await page.goto('/t/north-1')
  await expect(page.locator('tbody tr').first()).toBeVisible()
  await audit(page, info, 'list')

  await page.getByRole('link', { name: 'Dr. Synthetic 1042' }).click()
  await expect(page.getByText('Snapshot evidence (historical)').first()).toBeVisible()
  await audit(page, info, 'detail')

  await page.getByRole('button', { name: 'Preview' }).click()
  await expect(page.getByRole('dialog').getByText('Live check at')).toBeVisible()
  await audit(page, info, 'preview')
})

test('unknown decision, inactive policy screen and the not-found state have no serious or critical axe violations', async ({ page, request }, info) => {
  await setClock(request, DT_10_15)
  await signInAs(page, 'op-north')
  await page.goto('/decisions/00000000-0000-0000-0000-000000000000')
  await expect(page.getByRole('heading', { name: 'Delivery status' })).toBeVisible()
  await expect(page.getByText('This item is not available to you')).toBeVisible()
  await audit(page, info, 'delivery-not-found')
  await page.goto('/policies')
  await expect(page.getByText('Not active in this build')).toBeVisible()
  await audit(page, info, 'policies-inactive')
  await page.goto('/nowhere')
  await expect(page.getByRole('heading', { name: 'Not available' })).toBeVisible()
  await audit(page, info, 'not-available')
})

test('forbidden policies and empty territory states have no serious or critical axe violations', async ({ page }, info) => {
  await signInAs(page, 'rep-north')
  await page.goto('/policies')
  await expect(page.getByText('This needs the operator role.')).toBeVisible()
  await audit(page, info, 'policies-forbidden')
})

test('the no-territories state has no serious or critical axe violations', async ({ page }, info) => {
  await signInAs(page, 'rep-unassigned')
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'No territories' })).toBeVisible()
  await audit(page, info, 'no-territories')
})
