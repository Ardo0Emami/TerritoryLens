import { expect, test, type Page } from '@playwright/test'
import { DT_10_05, envelope, setClock, signInAs } from './helpers'

test.beforeEach(async ({ page, request }) => {
  await setClock(request, DT_10_05)
  await signInAs(page, 'rep-north')
})

const ids = (page: Page) => page.locator('tbody th a').evaluateAll((a) => a.map((x) => x.getAttribute('href')!.match(/providers\/(\d+)/)![1]))

test('50 rows, load more appends without duplicates, a filter change restarts without the old cursor', async ({ page }) => {
  const urls: string[] = []
  page.on('request', (r) => r.url().includes('/recommendations') && urls.push(r.url()))
  await page.goto('/t/north-1')
  await expect(page.locator('tbody tr')).toHaveCount(50)
  await page.getByRole('button', { name: 'Load more' }).click()
  await expect(page.locator('tbody tr')).toHaveCount(67)
  const all = await ids(page)
  expect(new Set(all).size).toBe(67)
  expect(all.slice(2, 4)).toEqual(['1042', '1077']) // tied pair, in provider order
  expect(urls.some((u) => u.includes('cursor='))).toBe(true)

  await page.getByLabel('Specialty').fill('Cardiology')
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect(page).toHaveURL(/specialty=cardiology/)
  await expect(page.locator('tbody tr')).toHaveCount(34) // 4 golden + 30 bulk cardiologists
  const filtered = urls.filter((u) => u.includes('specialty=cardiology'))
  expect(filtered).toHaveLength(1)
  expect(filtered[0]).not.toContain('cursor=')
  const specs = await page.locator('tbody tr td:first-of-type').allTextContents()
  expect(new Set(specs)).toEqual(new Set(['cardiology']))

  await page.goBack() // the URL is the filter state; the unfiltered entry is still cached
  await expect(page.locator('tbody tr')).toHaveCount(67)
})

test('an expired cursor restarts at page 1 with a notice; a tampered one shows an error', async ({ page }) => {
  await page.goto('/t/north-1')
  await expect(page.locator('tbody tr')).toHaveCount(50)
  await page.route(/cursor=/, (r) => r.fulfill({ status: 410, json: envelope('cursor_expired', 'The cursor expired.') }))
  await page.getByRole('button', { name: 'Load more' }).click()
  await expect(page.getByText('This list expired and was restarted')).toBeVisible()
  await expect(page.locator('tbody tr')).toHaveCount(50)
  await expect(page.locator('caption')).toBeFocused()

  await page.route(/cursor=/, (r) => r.fulfill({ status: 400, json: envelope('cursor_invalid', 'Invalid cursor.') }))
  await page.getByRole('button', { name: 'Load more' }).click()
  await expect(page.getByRole('alert')).toContainText('Could not load the next page')
  await expect(page.locator('tbody tr')).toHaveCount(50)
})

test('another tenant cannot open the territory, and nothing says it exists', async ({ page }) => {
  await signInAs(page, 'rep-south')
  await page.goto('/t/north-1')
  await expect(page.getByRole('alert')).toContainText('This item is not available to you')
})

test('a late response for the previous filter never shows', async ({ page }) => {
  let release!: () => void
  const gate = new Promise<void>((r) => (release = r))
  await page.route(/recommendations\?.*specialty=cardiology/, async (route) => {
    try {
      const res = await route.fetch()
      await gate
      await route.fulfill({ response: res })
    } catch { /* the app aborted the superseded request */ }
  })
  await page.goto('/t/north-1?specialty=cardiology')
  await expect(page.getByText('Loading recommendations')).toBeVisible()
  await page.getByLabel('Specialty').fill('oncology')
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect(page.locator('tbody tr')).toHaveCount(33) // 3 golden + 30 bulk oncologists
  release()
  await page.waitForTimeout(300)
  const specs = await page.locator('tbody tr td:first-of-type').allTextContents()
  expect(new Set(specs)).toEqual(new Set(['oncology']))
})
