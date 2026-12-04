import createClient from 'openapi-fetch'
import { useSyncExternalStore } from 'react'
import type { paths } from './schema'

/** Error envelope from doc 04 section 4; `code` drives the UI state, not the HTTP status alone. */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public traceId?: string,
    public details: Record<string, unknown> = {},
  ) {
    super(message)
  }
}

// Demo identity lives in localStorage; the header is only sent when set (production ignores it).
const KEY = 'tl.principal'
const listeners = new Set<() => void>()
export const principal = {
  get: () => localStorage.getItem(KEY),
  set(v: string | null) {
    if (v) localStorage.setItem(KEY, v)
    else localStorage.removeItem(KEY)
    listeners.forEach((l) => l())
  },
}
export const usePrincipal = () =>
  useSyncExternalStore((l) => (listeners.add(l), () => void listeners.delete(l)), principal.get)

export const api = createClient<paths>({ baseUrl: window.location.origin })
api.use({
  onRequest({ request }) {
    const p = principal.get()
    if (p) request.headers.set('X-Demo-Principal', p)
    // randomUUID needs a secure context; the e2e stack is plain http://web
    request.headers.set('X-Request-ID', [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, '0')).join(''))
    return request
  },
})

type Result<T> = { data?: T; error?: unknown; response: Response }
export async function unwrap<T>(p: Promise<Result<T>>): Promise<T> {
  const { data, error, response } = await p
  if (data !== undefined) return data
  const e = (error as { error?: { code?: string; message?: string; trace_id?: string; details?: Record<string, unknown> } } | undefined)?.error
  throw new ApiError(response.status, e?.code ?? 'internal_error', e?.message ?? response.statusText, e?.trace_id, e?.details)
}

/** Demo controls exist only when the API mounts /_demo; a GET on a POST-only route is 405 there, 404 otherwise. */
export const probeDemo = async () => (await fetch('/_demo/seed')).status === 405
