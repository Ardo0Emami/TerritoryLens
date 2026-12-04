import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { Link, Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { ApiError, principal, probeDemo, usePrincipal } from './api/client'
import { useMe } from './lib/useMe'
import { Notice, QueryState } from './lib/ui'
import { Inactive, NotAvailable, Policies } from './screens/Inactive'
import { ProviderDetail } from './screens/ProviderDetail'
import { TerritoryList } from './screens/TerritoryList'

const DEMO_PRINCIPALS = ['rep-north', 'op-north', 'rep-south', 'rep-unassigned', 'no-membership']

function SignIn() {
  const qc = useQueryClient()
  const demo = useQuery({ queryKey: ['demo-probe'], queryFn: probeDemo })
  if (!demo.data) return <Notice kind="status" title="Sign-in required">{demo.isPending ? 'Checking sign-in options.' : 'Sign in through your organization identity provider.'}</Notice>
  return (
    <section aria-labelledby="pick">
      <h1 id="pick" tabIndex={-1}>Choose a demo identity</h1>
      <p>These are fictitious principals for local use.</p>
      <ul className="picker">
        {DEMO_PRINCIPALS.map((p) => (
          <li key={p}><button onClick={() => { principal.set(p); qc.clear() }}>{p}</button></li>
        ))}
      </ul>
    </section>
  )
}

function Shell() {
  const me = useMe()
  const p = usePrincipal()
  const qc = useQueryClient()
  const nav = useNavigate()
  const { pathname } = useLocation()
  const first = useRef(true)
  useEffect(() => {
    if (first.current) return void (first.current = false)
    document.querySelector<HTMLElement>('h1')?.focus() // doc 05 section 5: focus the h1 on route change
  }, [pathname])
  useEffect(() => { document.title = `${document.querySelector('h1')?.textContent ?? 'TerritoryLens'} · TerritoryLens` })

  const unauth = me.error instanceof ApiError && me.error.status === 401
  return (
    <>
      <a className="skip" href="#main">Skip to content</a>
      <aside className="rail">
        <Link to="/" className="brand">TerritoryLens</Link>
        {me.data && (
          <nav aria-label="Primary">
            <p className="muted">{me.data.tenant.name}</p>
            <ul>
              {me.data.territories.map((t) => <li key={t.id}><NavLink to={`/t/${t.id}`}>{t.name}</NavLink></li>)}
              {me.data.roles.includes('operator') && <li><NavLink to="/policies">Policies</NavLink></li>}
            </ul>
          </nav>
        )}
        {me.data?.auth_mode === 'demo' && (
          <div className="demo">
            <strong>Local demo identity</strong>
            <label>Signed in as
              <select value={p ?? ''} onChange={(e) => { principal.set(e.target.value); qc.clear(); nav('/') }}>
                {!p && <option value="">(none)</option>}
                {DEMO_PRINCIPALS.map((k) => <option key={k}>{k}</option>)}
              </select>
            </label>
          </div>
        )}
      </aside>
      <main id="main">
        {unauth ? <SignIn /> : (
          <QueryState q={me} loading={<p role="status">Loading your territories</p>}>{() => <Outlet />}</QueryState>
        )}
      </main>
    </>
  )
}

function Home() {
  const me = useMe()
  const first = me.data?.territories[0]
  if (first) return <Navigate to={`/t/${first.id}`} replace />
  return (
    <>
      <h1 tabIndex={-1}>No territories</h1>
      <Notice kind="status" title="No territories are assigned to you">Ask an operator to assign a territory.</Notice>
    </>
  )
}

export function App() {
  return (
    <Routes>
      <Route element={<Shell />}>
        <Route index element={<Home />} />
        <Route path="t/:territoryId" element={<TerritoryList />} />
        <Route path="t/:territoryId/providers/:providerId" element={<ProviderDetail />} />
        <Route path="decisions/:id" element={<Inactive title="Delivery status" wp="C3">Recording a decision and tracking its delivery to the CRM is not available in this build yet.</Inactive>} />
        <Route path="policies/*" element={<Policies />} />
        <Route path="*" element={<NotAvailable />} />
      </Route>
    </Routes>
  )
}
