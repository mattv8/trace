import { describe, expect, it } from 'vitest'
import type { LabCheck } from './lab'
import { changedChecks, checkWords, comparisonLine, faultReplayNotice, fieldWords, groupResults, previousResult, resultBadges, resultTitle, tallyChecks } from './labResults'

describe('the words of fields in the list', () => {
  it('says why a result has no fields, and keeps the plain words for the rest', () => {
    expect(fieldWords({ status: 'simulated', fields: 'evicted', fields_code: 'EVICTED' })).toBe('Fields expired')
    expect(fieldWords({ status: 'simulated', fields: 'none', fields_code: 'EVICTED' })).toBe('Fields expired')
    expect(fieldWords({ status: 'simulated', fields: 'none', fields_code: 'REPLACED' })).toBe('Fields replaced')
    expect(fieldWords({ status: 'simulated', fields: 'none', fields_code: 'STOPPED' })).toBe('Fields stopped')
    expect(fieldWords({ status: 'simulated', fields: 'none' })).toBe('No fields')
    expect(fieldWords({ status: 'simulated', fields: 'ready' })).toBe('')
    expect(fieldWords({ status: 'simulated', fields: 'waiting' })).toBe('Fields waiting')
    expect(fieldWords({ status: 'simulated', fields: 'recording' })).toBe('Calculating fields')
    expect(fieldWords({ status: 'simulated', fields: 'calculating' })).toBe('Calculating fields')
    expect(fieldWords({ status: 'simulated', fields: 'failed' })).toBe('Fields failed')
    expect(fieldWords({ status: 'simulated', fields: 'refused' })).toBe('No fields')
    expect(fieldWords({ status: 'simulated', fields: undefined })).toBe('')
    expect(fieldWords({ status: 'unavailable', fields: 'refused' })).toBe('')
  })
})

it('compares diagnostic results only within their pinned suite', () => {
  const base = { revision: 'r', settings: {}, purpose: 'diagnostic' as const, diagnostic_suite_digest: 'one' }
  const current = { ...base, id: 'new', created: '2026-01-03' }
  const same = { ...base, id: 'same', created: '2026-01-01' }
  const other = { ...base, id: 'other', created: '2026-01-02', diagnostic_suite_digest: 'two' }
  expect(previousResult([same, other], current)).toEqual(same)
  expect(resultBadges({ status: 'simulated', checks: { pass: 0, fail: 0, unknown: 0 }, purpose: 'diagnostic' })).toEqual([{ word: 'Diagnostic', tone: 'neutral', variant: 'tag' }])
})

describe('the tally of checks', () => {
  it('counts each status and names the failed ones', () => {
    const checks: LabCheck[] = [
      { name: 'duration', status: 'fail', detail: '' },
      { name: 'rail', status: 'unknown', detail: '' },
      { name: 'clock', status: 'pass', detail: '' },
    ]
    expect(tallyChecks(checks)).toEqual({ pass: 1, fail: 1, unknown: 1, failed: ['duration'] })
    expect(tallyChecks([])).toEqual({ pass: 0, fail: 0, unknown: 0, failed: [] })
  })
})

describe('check words', () => {
  it.each([
    [{ pass: 6, fail: 0, unknown: 0 }, ['0 fail', '0 not verified', '6 pass']],
    [{ pass: 0, fail: 2, unknown: 1 }, ['2 fail', '1 not verified', '0 pass']],
  ])('counts %j', (checks, expected) => {
    expect(checkWords(checks)).toEqual(expected)
  })
})

describe('result title', () => {
  it.each([
    ['a scenario', { scenario: 'boot' }, 'boot'],
    ['a bench without a corner', { bench: 'rig-a' }, 'rig-a'],
    ['a bench with a corner', { bench: 'rig-a', corner: 'slow' }, 'rig-a, slow'],
    ['a mode', { mode: 'transient' }, 'transient'],
    ['a scenario before a bench', { scenario: 'boot', bench: 'rig-a' }, 'boot'],
    ['empty settings', {}, 'Analysis'],
    ['null settings', null, 'Analysis'],
  ])('for %s', (_label, settings, expected) => {
    expect(resultTitle({ settings })).toBe(expected)
  })

  const bench = { bench: 'hot-plug', corner: 'hot' }
  it.each([
    [{ gen_wave: 'sine', gen_frequency_hz: 3.1e9 }, 'sine 3.1 GHz'], [{ gen_wave: 'sine', gen_frequency_hz: 1e9 }, 'sine 1 GHz'],
    [{ gen_wave: 'square', gen_frequency_hz: 125000 }, 'square 125 kHz'], [{ gen_wave: 'pulse', gen_width_s: 1e-7 }, 'pulse 100 ns'],
    [{ gen_wave: 'dc', gen_level: 3.3 }, 'DC 3.3 V'], [{ gen_wave: 'dc', gen_level: 0.05, gen_output: 'current' }, 'DC 50 mA'], [{ gen_wave: 'dc', gen_level: 0 }, 'DC 0 V'],
    [{ gen_wave: 'points', gen_points_count: 2 }, 'own points'], [{ gen_wave: 'sine' }, 'sine'], [{ gen_wave: 'noise' }, 'with generator'],
  ])('names the signal %j', (signal, name) => {
    expect(resultTitle({ settings: { ...bench, ...signal } as Record<string, string | number> })).toBe(`hot-plug, hot, ${name.replace(/(\d) /, '$1\u00a0')}`)
  })
  it('names a fault replay by its case after the settings title', () => {
    expect(resultTitle({ settings: { scenario: 'door' }, fault_case: 'A7-dig' })).toBe('door, fault A7-dig')
    expect(resultTitle({ settings: null, fault_case: 'A7-dig' })).toBe('Analysis, fault A7-dig')
  })
})

describe('fault replay notice', () => {
  it('says the replay is experimental and cannot qualify a board, with its case', () => {
    expect(faultReplayNotice('A7-dig')).toBe('Experimental fault replay, case A7-dig. No physical validation. Cannot qualify a board for export.')
  })
})

describe('result badges', () => {
  const clean = { pass: 0, fail: 0, unknown: 0 }
  it.each([
    ['simulated', 'simulated', clean, []],
    ['partial', 'partial', clean, [{ word: 'Partial', tone: 'warning' }]],
    ['unavailable', 'unavailable', clean, [{ word: 'Unavailable', tone: 'neutral' }]],
    ['other status text', 'ok', clean, [{ word: 'ok', tone: 'neutral' }]],
    ['no status', null, clean, []],
    ['a fail count', 'simulated', { pass: 4, fail: 2, unknown: 1 }, [{ word: '2 fail', tone: 'fail' }]],
    ['an unknown count', 'simulated', { pass: 4, fail: 0, unknown: 1 }, [{ word: '1 not verified', tone: 'warning' }]],
    ['a pass count', 'simulated', { pass: 4, fail: 0, unknown: 0 }, [{ word: '4 pass', tone: 'pass' }]],
    ['a partial run with a pass count', 'partial', { pass: 4, fail: 0, unknown: 0 }, [{ word: 'Partial', tone: 'warning' }, { word: '4 pass', tone: 'pass' }]],
  ])('%s', (_label, status, checks, expected) => {
    expect(resultBadges({ status, checks })).toEqual(expected)
  })

  it('adds an experimental warning tag to a fault replay, after its status', () => {
    expect(resultBadges({ status: 'partial', checks: { pass: 0, fail: 0, unknown: 0 }, fault_case: 'A7-dig' })).toEqual([
      { word: 'Partial', tone: 'warning' },
      { word: 'Experimental', tone: 'warning', variant: 'tag' },
    ])
  })
})

describe('group results', () => {
  it('splits by revision, keeping the given order', () => {
    const results = [{ id: 'a', revision: 'r2' }, { id: 'b', revision: 'r1' }, { id: 'c', revision: 'r2' }]
    expect(groupResults(results, 'r2')).toEqual({
      current: [{ id: 'a', revision: 'r2' }, { id: 'c', revision: 'r2' }],
      older: [{ id: 'b', revision: 'r1' }],
    })
  })
})

describe('previous result', () => {
  const current = { id: 'now', revision: 'r1', created: '2026-12-23T12:00:00Z', settings: { scenario: 'boot', mode: 'fast' } }
  const sameSettings = { id: 'old', revision: 'r1', created: '2026-12-22T12:00:00Z', settings: { mode: 'fast', scenario: 'boot' } }
  it.each([
    ['same settings in another key order', [sameSettings], sameSettings],
    ['other revision', [{ ...sameSettings, revision: 'r0' }], undefined],
    ['other settings', [{ ...sameSettings, settings: { scenario: 'boot' } }], undefined],
    ['created after the current result', [{ ...sameSettings, created: '2026-12-24T12:00:00Z' }], undefined],
    ['no earlier result', [], undefined],
  ])('%s', (_label, results, expected) => {
    expect(previousResult([...results, current], current)).toEqual(expected)
  })

  it('takes the newest of several matches before the current result', () => {
    const older = { ...sameSettings, id: 'older', created: '2026-12-20T12:00:00Z' }
    expect(previousResult([older, sameSettings, current], current)).toEqual(sameSettings)
  })

  describe('fault replays', () => {
    const digest = 'a'.repeat(64)
    const fault = { ...current, fault_case: 'A7-dig', stimulus_sha256: digest }
    const earlier = { ...sameSettings, fault_case: 'A7-dig', stimulus_sha256: digest }
    it.each([
      ['same case, trace and settings', [earlier], earlier],
      ['another case', [{ ...earlier, fault_case: 'A6-float' }], undefined],
      ['another trace', [{ ...earlier, stimulus_sha256: 'b'.repeat(64) }], undefined],
      ['an ordinary run with the same settings', [sameSettings], undefined],
      ['a fault with no trace digest', [{ ...earlier, stimulus_sha256: null }], undefined],
    ])('%s', (_label, results, expected) => {
      expect(previousResult([...results, fault], fault)).toEqual(expected)
    })

    it('never compares a current fault that has no trace digest', () => {
      const undigested = { ...fault, stimulus_sha256: null }
      expect(previousResult([{ ...earlier, stimulus_sha256: null }, undigested], undigested)).toBeUndefined()
    })

    it('does not compare an ordinary run with an earlier fault replay', () => {
      expect(previousResult([earlier, current], current)).toBeUndefined()
    })
  })
})

describe('changed checks', () => {
  it.each([
    ['none', { a: 'pass' }, { a: 'pass' }, []],
    ['one status change', { a: 'pass', b: 'fail' }, { a: 'pass', b: 'pass' }, ['b']],
    ['one added and one removed', { a: 'pass' }, { b: 'pass' }, ['a', 'b']],
    ['sorted', { 'Supply rail': 'pass', 'Reset sequencing': 'pass' }, { 'Supply rail': 'fail', 'Reset sequencing': 'fail' }, ['Reset sequencing', 'Supply rail']],
  ])('%s', (_label, before, after, expected) => {
    expect(changedChecks(before, after)).toEqual(expected)
  })
})

describe('comparison line', () => {
  const current = { check_status: { 'Supply rail': 'fail', 'Reset sequencing': 'pass', Clock: 'pass' } }
  it.each([
    ['no previous result', undefined, ''],
    ['nothing changed', { check_status: { 'Supply rail': 'fail', 'Reset sequencing': 'pass', Clock: 'pass' } }, 'Previous result with these settings: no check changed.'],
    ['one check changed', { check_status: { 'Supply rail': 'pass', 'Reset sequencing': 'pass', Clock: 'pass' } }, 'Previous result with these settings: 1 check changed (Supply rail).'],
    ['two checks changed', { check_status: { 'Supply rail': 'pass', 'Reset sequencing': 'fail', Clock: 'pass' } }, 'Previous result with these settings: 2 checks changed (Reset sequencing, Supply rail).'],
  ])('%s', (_label, previous, expected) => {
    expect(comparisonLine(previous, current)).toBe(expected)
  })

  it('names the fault case, trace and settings for a fault replay', () => {
    const previous = { check_status: { 'Supply rail': 'pass', 'Reset sequencing': 'pass', Clock: 'pass' } }
    expect(comparisonLine(previous, { ...current, fault_case: 'A7-dig' })).toBe(
      'Previous fault replay of case A7-dig with this trace and these settings: 1 check changed (Supply rail).',
    )
  })
})
