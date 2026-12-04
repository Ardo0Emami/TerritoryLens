import { mkdirSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import { expect, test } from '@playwright/test'
import { DT_10_05, setClock, signInAs } from './helpers'

// AC-05 perf: runs only under `tl ac05-perf` (10,000 providers seeded); the normal suite skips it.
test.skip(!process.env.AC05_PERF, 'needs the 10,000-provider seed (tl ac05-perf)')

test('10,000 providers: the list returns at most 50 rows; payload and timing are captured', async ({ page, request, browserName }) => {
  await setClock(request, DT_10_05)
  const api = await request.get('/v1/territories/north-1/recommendations', { headers: { 'X-Demo-Principal': 'rep-north' } })
  expect(api.ok()).toBe(true)
  const body = await api.json()
  expect(body.items.length).toBeLessThanOrEqual(50)
  expect(body.next_cursor).not.toBeNull() // there is more behind the cap
  const apiBytes = (await api.body()).length

  await signInAs(page, 'rep-north')
  const t0 = Date.now()
  const listResponse = page.waitForResponse((r) => r.url().includes('/recommendations'))
  await page.goto('/t/north-1')
  const req = (await listResponse).request()
  await expect(page.locator('tbody tr').first()).toBeVisible()
  const uiMs = Date.now() - t0
  const rows = await page.locator('tbody tr').count()
  expect(rows).toBeLessThanOrEqual(50)
  const t = req.timing()
  const res = { request_to_response_end_ms: t.responseEnd, body_bytes: (await req.sizes()).responseBodySize }

  const evidence = {
    ac: 'AC-05',
    measured_at: new Date().toISOString(),
    seeded_bulk_providers: Number(process.env.BULK_COUNT),
    api: { rows: body.items.length, limit: body.limit, has_more: body.next_cursor !== null, payload_bytes: apiBytes },
    browser: { rows_rendered: rows, navigation_to_first_row_ms: uiMs, recommendations_request: res },
    environment: {
      browser: `${browserName} ${page.context().browser()?.version()}`,
      node: process.version,
      os: `${os.type()} ${os.release()} (docker container)`,
      cpus: os.cpus().length,
      cpu_model: os.cpus()[0]?.model,
      total_mem_mb: Math.round(os.totalmem() / 2 ** 20),
      note: 'cold navigation through nginx to the compose api; indicative, not a benchmark',
    },
  }
  mkdirSync('/work/evidence/ac05', { recursive: true })
  writeFileSync('/work/evidence/ac05/ac05-perf.json', JSON.stringify(evidence, null, 2) + '\n')
})
