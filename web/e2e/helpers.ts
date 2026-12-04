import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test'

export const setClock = async (request: APIRequestContext, now: string) =>
  expect((await request.post('/_demo/clock', { data: { now } })).ok()).toBe(true)

/** Pick a demo identity before the app loads. */
export const signInAs = (page: Page, key: string) => page.addInitScript((k) => localStorage.setItem('tl.principal', k), key)

/** Keyboard only: press Tab until the locator has focus. */
export async function tabTo(page: Page, target: Locator, max = 80) {
  for (let i = 0; i < max; i++) {
    await page.keyboard.press('Tab')
    if (await target.evaluate((el) => el === document.activeElement).catch(() => false)) return
  }
  throw new Error('target never received focus')
}

export const DT_10_05 = '2026-01-06T10:05:00Z'
export const DT_10_15 = '2026-01-06T10:15:00Z'
export const envelope = (code: string, message: string, details = {}) => ({ error: { code, message, trace_id: 'trace-e2e', details } })
