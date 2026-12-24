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
  it('shows inspection notes only when no result is on display', () => {
    const fault = { code: 'KNOWN_FAULT', ref: 'U3', message: 'U3: tps2116 version 1: It has no gap. Version 3 cures it.' }
    const unverified = { code: 'UNVERIFIED', message: 'Model approximations are exploratory.' }
    const info = { revision: 'current', diagnostics: [fault, unverified] }
    expect(reportDiagnostics({ report: { revision: 'old' } }, info)).toEqual([])
    expect(reportDiagnostics({ report: { revision: 'current', diagnostics: [] } }, info)).toEqual([])
    expect(reportDiagnostics({ report: { revision: 'current', diagnostics: [fault] } }, info)).toEqual([fault])
    expect(reportDiagnostics(null, info)).toEqual([fault, unverified])
    expect(reportDiagnostics(null, null)).toEqual([])
  })
  it.each(['current', 'old'])('keeps archived notes and the %s result’s own later notices together', revision => {
    const stored = { code: 'UNVERIFIED', message: 'Model approximations are exploratory.' }
    const fault = { code: 'KNOWN_FAULT', ref: 'U1', message: 'U1: lmr36510a version 2: Version 3 cures it.' }
    const result = { report: { revision, diagnostics: [stored] }, additional_diagnostics: [fault] }
    const cache = cacheReport(new Map(), 'run', result)
    expect(reportDiagnostics(result, null)).toEqual([stored, fault])
    expect(reportDiagnostics(cache.get('run'), { revision: 'current', diagnostics: [] })).toEqual([stored, fault])
    expect(result.report.diagnostics).toEqual([stored])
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
