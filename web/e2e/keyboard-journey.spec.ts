import { expect, test } from '@playwright/test'
import { DT_10_15, setClock, signInAs, tabTo } from './helpers'

test('list to detail to preview dialog and back using only the keyboard', async ({ page, request }) => {
  await setClock(request, DT_10_15)
  await signInAs(page, 'rep-north')
  await page.goto('/t/north-1')
  await expect(page.locator('tbody tr').first()).toBeVisible()

  await tabTo(page, page.getByRole('link', { name: 'Dr. Synthetic 1042' }))
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/providers\/1042/)
  await expect(page.getByRole('heading', { level: 1 })).toBeFocused() // route change moves focus to h1

  const preview = page.getByRole('button', { name: 'Preview' })
  await tabTo(page, preview)
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('heading', { name: 'Live preview' })).toBeFocused()

  await expect(dialog.getByRole('button', { name: 'Defer' })).toBeVisible()
  await tabTo(page, dialog.getByRole('button', { name: 'Defer' }))
  // Prioritize is inactive for a blocked provider (focusable, with the reason); Defer is active
  await expect(dialog.getByRole('button', { name: 'Prioritize' })).toHaveAttribute('aria-disabled', 'true')
  await expect(dialog.getByRole('button', { name: 'Defer' })).toHaveAttribute('aria-describedby', 'why-d')
  await expect(dialog.getByRole('button', { name: 'Defer' })).toBeEnabled()

  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(preview).toBeFocused()
})
