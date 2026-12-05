import { expect, test } from '@playwright/test'
import { DT_10_05, setClock } from './helpers'

test('a first visit with no principal shows the picker; choosing rep-north loads north-1', async ({ page, request }) => {
  await setClock(request, DT_10_05)
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Choose a demo identity' })).toBeVisible()
  await page.getByRole('button', { name: 'rep-north' }).click()
  await expect(page).toHaveURL(/\/t\/north-1/)
  await expect(page.locator('tbody tr').nth(2).getByRole('link', { name: 'Dr. Synthetic 1042' })).toBeVisible() // rank 3
})
