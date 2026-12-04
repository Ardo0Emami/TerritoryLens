import { expect, test } from '@playwright/test'
import { DT_10_05, DT_10_15, setClock, signInAs } from './helpers'

test('late digital touch: eligible before it is known, blocked after, rank never moves', async ({ page, request }) => {
  await signInAs(page, 'rep-north')

  await setClock(request, DT_10_05)
  await page.goto('/t/north-1')
  const row = page.getByRole('row', { name: /1042/ })
  await expect(row).toContainText('#3')
  await expect(row).toContainText('73')
  await expect(row).toContainText('Eligible')
  // the tie at 73 ranks immediately after, by provider id
  await expect(page.locator('tbody tr').nth(3)).toContainText('1077')

  await row.getByRole('link').click()
  await page.getByRole('button', { name: 'Preview' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('Eligible')).toBeVisible()
  await expect(dialog).not.toContainText('e-1042-dt1')
  await expect(dialog).toContainText('rank 3, score 73')
  await dialog.getByRole('button', { name: 'Close' }).click()

  await setClock(request, DT_10_15)
  await page.getByRole('button', { name: 'Preview' }).click()
  await expect(dialog.getByText('Blocked', { exact: false }).first()).toBeVisible()
  await expect(dialog).toContainText('Blocked until 2026-01-08 10:00 UTC')
  await expect(dialog).toContainText('Cooldown active until 2026-01-08 10:00 UTC')
  const ev = dialog.getByRole('row', { name: /e-1042-dt1/ })
  await expect(ev).toContainText('2026-01-06 10:00 UTC')
  await expect(ev).toContainText('2026-01-06 10:10 UTC')
  await expect(dialog).toContainText('rank 3, score 73')
  await dialog.getByRole('button', { name: 'Close' }).click()
  await expect(page.getByText('#3')).toBeVisible() // the detail page still shows the snapshot rank

  await page.goto('/t/north-1')
  await expect(page.getByRole('row', { name: /1042/ })).toContainText('Blocked')
  await expect(page.getByRole('row', { name: /1042/ })).toContainText('Cooldown active until 2026-01-08 10:00 UTC')
  await expect(page.getByRole('row', { name: /1042/ })).toContainText('#3')
})
