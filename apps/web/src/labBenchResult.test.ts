import { describe, expect, it } from 'vitest'
import type { LabReport, LabResultSummary } from './lab'
import { areFieldsPending, benchResult, expectedSummary, matchRun, storedCopies, withExpected } from './labCircuitState'
import { fieldWords } from './labResults'
import { firstMoment } from './useFieldView'

const settings = { bench: 'load-step', corner: 'nominal' }
const report: LabReport = {
  revision: 'r1', settings, status: 'simulated', engine: 'ngspice', waveform_sha256: 'new', axis: 's', x: [0, 1e-6, 4e-6],
  traces: [{ name: 'load', unit: 'V', values: [5, 4.8, 5] }], limitations: [], events: [],
  checks: [{ name: 'range', status: 'pass', detail: '' }, { name: 'step', status: 'fail', detail: '' }],
}
const stored = (id: string, change: Partial<LabResultSummary> = {}): LabResultSummary => ({ ...expectedSummary(report, '2026-01-01T00:00:00Z'), id, ...change })

describe('the result whose fields the bench shows', () => {
  it('is the shown report with its axis in seconds', () => {
    expect(benchResult('a', report)).toEqual({ id: 'a', label: 'load-step, nominal', revision: 'r1', bench: 'load-step', axis: { unit: 's', from: 0, to: 4e-6 } })
    expect(benchResult('a', { ...report, axis: 'ms', x: [0, 500] })?.axis).toEqual({ unit: 's', from: 0, to: 0.5 })
    expect(benchResult('a', { ...report, axis: 'Hz', x: [1e4, 1e8] })?.axis).toEqual({ unit: 'Hz', from: 1e4, to: 1e8 })
    expect(benchResult('a', { ...report, x: [0] })?.axis).toBeNull()
  })
  it('is nothing while a new run has no id, without a report and for a refused run', () => {
    expect(benchResult('', report)).toBeNull()
    expect(benchResult('a', undefined)).toBeNull()
    expect(benchResult('a', { ...report, status: 'unavailable' })).toBeNull()
  })
  it('starts at the tightest check when it has no fields, and at the start of the axis without one', () => {
    const start = benchResult('a', { ...report, x: [1e-6, 4e-6] })?.axis?.from
    const moment = { check: 'range', trace: 'v:J2.1', at: 5.5e-7, limit: 4.75, bound: 'minimum' as const }
    expect(firstMoment({ state: 'refused', moments: [moment], places: undefined }) ?? start).toBe(5.5e-7)
    expect(firstMoment({ state: 'refused', moments: [], places: undefined }) ?? start).toBe(1e-6)
  })
})

describe('a new run and the results the server lists', () => {
  const older = stored('older', { waveform_sha256: 'old' })
  const find = (results: LabResultSummary[]) => matchRun(storedCopies(results, report), 'r1', settings)?.id

  it('never takes an older run with the same settings for the new one', () => {
    expect(find([older])).toBeUndefined()
    expect(find([stored('new'), older])).toBe('new')
  })
  it('finds a run with points, of which the list has only number and digest', () => {
    const sent = { ...settings, gen_wave: 'points', gen_points: '0,0;1e-7,3.3', gen_net: 'V5' }
    const { gen_points: _, ...rest } = sent
    const listed = stored('points', { settings: { ...rest, gen_points_count: 2, gen_points_sha256: 'a1' } })
    expect(matchRun([listed], 'r1', sent)?.id).toBe('points')
    expect(matchRun([listed], 'r1', { ...sent, gen_net: 'GND' })).toBeUndefined()
    expect(matchRun([listed], 'r1', settings)).toBeUndefined()
    expect(withExpected([listed, older], expectedSummary({ ...report, settings: sent }, '2026-01-02T00:00:00Z')).map(item => item.id)).toEqual(['', 'older'])
  })
  it('matches a report without a waveform digest', () => {
    expect(storedCopies([stored('a', { waveform_sha256: null }), older], {}).map(item => item.id)).toEqual(['a'])
  })
  it('stands on top of the list at once, in place of an equal earlier run', () => {
    const expected = expectedSummary(report, '2026-01-02T00:00:00Z')
    expect(expected).toMatchObject({ id: '', source: 'page', checks: { pass: 1, fail: 1, unknown: 0 }, check_status: { range: 'pass', step: 'fail' }, traces: ['load'], points: 3 })
    expect(withExpected([older], expected).map(item => item.id)).toEqual(['', 'older'])
    expect(withExpected([stored('equal'), older], expected).map(item => item.id)).toEqual(['', 'older'])
  })
})

describe('the state of the fields', () => {
  it('is pending until the first answer and while something runs', () => {
    expect([null, 'waiting', 'recording', 'calculating'].every(state => areFieldsPending(state as null))).toBe(true)
    expect((['none', 'ready', 'failed', 'refused'] as const).some(areFieldsPending)).toBe(false)
  })
  it('is named in the list unless the fields are ready', () => {
    const words = (fields: LabResultSummary['fields'], status = 'simulated') => fieldWords({ status, fields })
    expect((['none', 'waiting', 'recording', 'calculating', 'ready', 'failed', 'refused'] as const).map(state => words(state)))
      .toEqual(['No fields', 'Fields waiting', 'Calculating fields', 'Calculating fields', '', 'Fields failed', 'No fields'])
    expect(words(undefined)).toBe('')
    expect(fieldWords({ status: 'simulated', fields: 'none', fields_code: 'STOPPED' })).toBe('Fields stopped')
    expect(fieldWords({ status: 'simulated', fields: 'none', fields_code: 'REPLACED' })).toBe('Fields replaced')
    expect(words('refused', 'unavailable')).toBe('')
  })
})
