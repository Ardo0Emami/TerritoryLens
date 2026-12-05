import { ApiError } from '../api/client'
import { ErrorNotice } from '../lib/ui'

export const NotAvailable = () => (
  <>
    <h1 tabIndex={-1}>Not available</h1>
    <ErrorNotice error={new ApiError(404, 'not_found', '')} back="/" />
  </>
)
