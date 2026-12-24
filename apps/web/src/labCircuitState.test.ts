import { describe, expect, it } from 'vitest'
import { firstResult, freshResults, matchRun, cacheReport, reportDiagnostics } from './labCircuitState'

const rows = [
  { id: 'a', revision: 'current', source: 'agent' as const, created: '2026-01-02T00:00:00Z', settings: { b: 2, a: 1 } },
  { id: 'b', revision: 'current', source: 'page' as const, created: '2026-01-01T00:00:00Z', settings: { a: 1, b: 2 } },
  { id: 'c', revision: 'old', source: 'page' as const, created: '2026-01-03T00:00:00Z', settings: { a: 1, b: 2 } },
]

describe('circuit results state', () => {
  it('selects the newest result for the current revision', () => {
    expect(firstResult(rows, 'current')).toBe('a')
    expect(firstResult(rows, 'missing')).toBeUndefined()
  })
  it('matches the newest page result with equivalent settings and revision', () => {
    expect(matchRun(rows, 'current', { a: 1, b: 2 })?.id).toBe('b')
    expect(matchRun(rows, 'current', { a: 3 })).toBeUndefined()
  })
  it('marks only results newer than the last visit and not made here', () => {
    expect([...freshResults(rows, '2026-01-01T12:00:00Z', new Set(['a']))]).toEqual(['c'])
    expect([...freshResults(rows, undefined, new Set())]).toEqual(['a', 'b', 'c'])
  })
  it('shows faults of the parts that became known after a result was stored', () => {
    const fault = { code: 'KNOWN_FAULT', ref: 'U3', message: 'U3: tps2116 version 1: It has no gap. Version 3 cures it.' }
    const unverified = { code: 'UNVERIFIED', message: 'Model approximations are exploratory.' }
    const info = { revision: 'current', diagnostics: [fault, unverified] }
    const stored = { revision: 'current', diagnostics: [unverified] }
    expect(reportDiagnostics(stored, info)).toEqual([unverified, fault])
    expect(reportDiagnostics({ ...stored, diagnostics: [fault] }, info)).toEqual([fault])
    expect(reportDiagnostics({ ...stored, diagnostics: [] }, info)).toEqual([fault])
    expect(reportDiagnostics({ ...stored, revision: 'old' }, info)).toEqual([unverified])
    expect(reportDiagnostics({ revision: 'current' }, info)).toEqual([fault, unverified])
  })
  it('retains only the ten most recently cached reports', () => {
    let cache = new Map<string, number>()
    for (let i = 0; i < 11; i++) cache = cacheReport(cache, String(i), i)
    expect(cache.size).toBe(10)
    expect(cache.has('0')).toBe(false)
    cache = cacheReport(cache, '1', 99)
    expect([...cache.keys()].at(-1)).toBe('1')
  })
})
