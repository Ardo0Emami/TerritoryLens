import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { App } from './App'
import { queryClient } from './queryClient'

// openapi-fetch binds global fetch when the client module loads, so stub before the imports run.
const me = vi.hoisted(() => {
  const me = vi.fn()
  globalThis.fetch = (async (input: Request | string) => {
    const url = typeof input === 'string' ? input : input.url
    if (url.endsWith('/_demo/seed')) return new Response(null, { status: 405 })
    me(url)
    return new Response(JSON.stringify({ error: { code: 'unauthenticated', message: 'no', trace_id: 't', details: {} } }), { status: 401, headers: { 'content-type': 'application/json' } })
  }) as typeof fetch
  return me
})

test('first visit without a principal shows the picker and does not loop on 401', async () => {
  localStorage.clear()
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter><App /></MemoryRouter>
    </QueryClientProvider>,
  )
  await screen.findByRole('heading', { name: 'Choose a demo identity' })
  await new Promise((r) => setTimeout(r, 200))
  expect(me.mock.calls.length).toBeLessThanOrEqual(2)
})
