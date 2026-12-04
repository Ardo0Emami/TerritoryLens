import type { components } from '../api/schema'

export type Readiness = components['schemas']['CurrentReadiness']
export type Me = components['schemas']['Me']

/** `2026-01-06 10:15 UTC`: every instant is UTC, never converted to local time. */
export const formatUtc = (iso: string) => iso.slice(0, 16).replace('T', ' ') + ' UTC'

/** Same normalisation as the server: trim, case-fold, de-duplicate, sort. */
export const normalize = (v: string[]) => [...new Set(v.map((s) => s.trim().toLowerCase()).filter(Boolean))].sort()

export const reasonText = (code: string, until?: string | null): string =>
  ({
    RESTRICTION_ACTIVE: 'Restriction active',
    FEED_STALE: 'Source feed is stale',
    FEED_INCOMPLETE: 'Source feed is incomplete',
    EVIDENCE_MISSING: 'Required evidence is missing',
    COOLDOWN_ACTIVE: until ? `Cooldown active until ${formatUtc(until)}` : 'Cooldown active',
    SCORER_UNAVAILABLE: 'Scorer unavailable',
    SCORER_TIMEOUT: 'Scorer timed out',
  })[code] ?? code
