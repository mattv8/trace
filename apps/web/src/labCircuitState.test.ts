import { describe, expect, it } from 'vitest'
import type { LabDiagnostic, LabReport } from './lab'
import { firstResult, freshResults, matchRun, cacheReport, loadReport, reportDiagnostics } from './labCircuitState'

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
  it('marks only results that are newer than the last visit, were never shown and are not selected', () => {
    const none = { before: undefined, results: new Set<string>(), selected: '' }
    expect([...freshResults(rows, none)]).toEqual(['a', 'b', 'c'])
    expect([...freshResults(rows, { ...none, before: '2026-01-01T12:00:00Z' })]).toEqual(['a', 'c'])
    expect([...freshResults(rows, { ...none, results: new Set(['a']) })]).toEqual(['b', 'c'])
    expect([...freshResults(rows, { ...none, selected: 'b' })]).toEqual(['a', 'c'])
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
  it('refreshes later notices on A/B/A and keeps only the saved notes offline', async () => {
    const original = { code: 'UNVERIFIED', message: 'Original note' }
    const fault = { code: 'KNOWN_FAULT', ref: 'U1', message: 'Newly identified fault' }
    const report: LabReport = {
      revision: 'current', settings: {}, status: 'simulated', engine: 'ngspice', axis: 's',
      x: [], traces: [], checks: [], limitations: [], events: [], diagnostics: [original],
    }
    let cache = new Map<string, LabReport>()
    let notices: LabDiagnostic[] = []
    let offline = false
    const displayed: LabDiagnostic[][] = []
    const select = (id: string) => loadReport(id, {
      cached: cache.get(id),
      fetch: async selected => {
        if (offline) throw new Error('offline')
        return { id: selected, report: { ...report, settings: { bench: selected } },
          additional_diagnostics: selected === 'A' ? notices : [] }
      },
      show: result => {
        cache = cacheReport(cache, id, result.report)
        displayed.push(reportDiagnostics(result, null))
      },
    })
    await select('A')
    await select('B')
    notices = [fault]
    await select('A')
    expect(displayed.at(-1)).toEqual([original, fault])
    await select('B')
    expect(displayed.at(-1)).toEqual([original])
    offline = true
    await expect(select('A')).rejects.toThrow('offline')
    expect(displayed.at(-1)).toEqual([original])
    offline = false
    await select('A')
    expect(displayed.at(-1)).toEqual([original, fault])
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
