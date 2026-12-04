import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { TerritoryList } from './TerritoryList'

const gets: Record<string, (v: string) => void> = {}
vi.mock('../api/client', async (orig) => ({
  ...(await orig<typeof import('../api/client')>()),
  // each list request waits until the test releases it, keyed by its specialty filter
  unwrap: (p: Promise<unknown>) => p,
  api: { GET: (_: string, o: { params: { query: { specialty: string[] } } }) => new Promise((res) => { gets[o.params.query.specialty.join(',')] = (name) => res({ snapshot: { ref: 'r', as_of: '2026-01-05T12:00:00Z', policy_version: 'v4', generation: 1 }, items: [{ rank: 1, provider_id: 1, name, specialty: 'x', score: 90, current_readiness: null }], next_cursor: null, limit: 50 }) }) },
}))

test('a late response for the previous filter never replaces the current results', async () => {
  const qc = new QueryClient()
  qc.setQueryData(['me'], { tenant: { id: 't' }, territories: [{ id: 'n1', name: 'North 1', snapshot: null }] })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/t/n1?specialty=a']}>
        <Routes><Route path="/t/:territoryId" element={<TerritoryList />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  await waitFor(() => expect(gets['a']).toBeDefined())
  const input = screen.getByLabelText('Specialty')
  await userEvent.clear(input)
  await userEvent.type(input, 'b')
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }))
  await waitFor(() => expect(gets['b']).toBeDefined())
  gets['b']!('Dr. B')
  await screen.findByText('Dr. B')
  gets['a']!('Dr. A')
  await new Promise((r) => setTimeout(r, 50))
  expect(screen.queryByText('Dr. A')).not.toBeInTheDocument()
  expect(screen.getByText('Dr. B')).toBeInTheDocument()
})
