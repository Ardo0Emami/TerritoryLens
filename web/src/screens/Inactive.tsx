import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useMe } from '../lib/useMe'
import { ErrorNotice, Notice } from '../lib/ui'
import { ApiError } from '../api/client'

export const Inactive = ({ title, wp, children }: { title: string; wp: string; children: ReactNode }) => (
  <>
    <h1 tabIndex={-1}>{title}</h1>
    <Notice kind="status" title="Not active in this build">{children} It arrives with work package {wp}.</Notice>
    <p><Link to="/">Back to territories</Link></p>
  </>
)

export function Policies() {
  const roles = useMe().data?.roles ?? []
  if (!roles.includes('operator'))
    return <><h1 tabIndex={-1}>Policies</h1><ErrorNotice error={new ApiError(403, 'forbidden', 'Operators only.', undefined, { required_role: 'operator' })} back="/" /></>
  return <Inactive title="Policies" wp="D1">Comparing a draft policy by simulation and publishing it is not available in this build yet.</Inactive>
}

export const NotAvailable = () => (
  <>
    <h1 tabIndex={-1}>Not available</h1>
    <ErrorNotice error={new ApiError(404, 'not_found', '')} back="/" />
  </>
)
