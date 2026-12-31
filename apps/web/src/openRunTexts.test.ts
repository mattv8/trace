import { describe, expect, it } from 'vitest'
import type { LabRun, LabRunReached, LabRunWaitsFor } from './lab'
import { chipRun, openRun } from './labOpenRunsTestRuns'
import { aboutText, clockText, endedRunLines, limitName, minutesText, nextLimit, openRunLines, originText, parseMinutes, placeText, reachedText } from './openRunTexts'

const textFiles = import.meta.glob<string>('../../../tests/lab_run_texts.json', { query: '?raw', import: 'default', eager: true })
const table = JSON.parse(textFiles['../../../tests/lab_run_texts.json']) as {
  about: [number, string][]; minutes: [number, string][]; limit: [number, string][]; clock: [number, string][]
  chip_time: [number, number, string][]; firmware_waiting: [{ waits_for: LabRunWaitsFor; ahead?: number; mine?: boolean; started?: string }, string][]
  next_limit: [number | null, number, number][]; reached: [LabRunReached, number | null, string][]
}

describe('durations, shared with the server', () => {
  it.each(table.about)('%s s is %s', (seconds, text) => { expect(aboutText(seconds)).toBe(text) })
  it.each(table.minutes)('a limit of %s s is %s', (seconds, text) => { expect(minutesText(seconds)).toBe(text) })
  it.each(table.limit)('a limit of %s s is called %s', (seconds, text) => { expect(limitName(seconds)).toBe(text) })
  it.each(table.clock)('the clock shows %s s as %s', (seconds, text) => { expect(clockText(seconds)).toBe(text) })
  it.each(table.next_limit)('for a need of %s s and a limit of %s s it offers %s s', (needs, present, next) => { expect(nextLimit(needs, present)).toBe(next) })
  it.each(table.reached)('%j at a share of %s is %s', (reached, share, text) => { expect(reachedText(reached, share)).toBe(text) })
})

it.each(table.chip_time)('a chip time of %s of %s s is %s', (value, end, text) => {
  expect(placeText(chipRun({ progress: 0.5, reached: { axis: 's', value, end } }))).toBe(`Chip time ${text}`)
})
const waitingCases = table.firmware_waiting.filter(([run]) => !run.started)
it('has shared waiting cases', () => {
  expect(table.firmware_waiting.length).toBeGreaterThan(0)
  expect(waitingCases.length).toBeGreaterThan(0)
})
it.each(waitingCases)('waiting as %j is %s', (run, text) => {
  const { state, side } = openRunLines({ run: chipRun({ state: 'waiting', started: null, ...run }), projectLimitS: 600, needsS: null, isTooLong: false, isOffline: false, isStopping: false })
  expect([state, side].filter(Boolean).join(', ').startsWith(text)).toBe(true)
})

it('has no place while nothing is known', () => { expect(reachedText(null, null)).toBe('') })

it.each([
  ['10', 600], ['1,5', 90], ['1.5', 90], [' 0.2 ', 12], ['.5', 30], ['5.', 300], ['100000', 6e6],
  ['', null], ['ten', null], ['0.1', null], ['0', null], ['-3', null], ['1,000', null], ['1e3', null], ['5 min', null], ['9'.repeat(400), null],
])('reads "%s" as a limit of %s s', (typed, seconds) => { expect(parseMinutes(typed)).toBe(seconds) })

const lines = (run: Partial<LabRun>, more: Partial<Parameters<typeof openRunLines>[0]> = {}) =>
  openRunLines({ run: openRun(run), projectLimitS: 600, needsS: null, isTooLong: false, isOffline: false, isStopping: false, ...more })
const reached = { axis: 's', value: 0.0042, end: 0.01 }

describe('an open run', () => {
  it('has a spinner and its limit before any progress', () => {
    expect(lines({})).toEqual({ state: 'Simulating…', hasClock: true, hasSpinner: true, side: '', bar: null, note: 'Limit 10 minutes.', warning: '', allowS: null })
  })
  it('shows place and bar without an estimate', () => {
    expect(lines({ progress: 0.42, reached })).toMatchObject({ hasSpinner: false, side: '4.2 of 10 ms', bar: 0.42, note: 'Limit 10 minutes.' })
  })
  it('names the estimate, and the limit beside it only if it is not the one of the project', () => {
    const estimated = (projectLimitS: number | null) => lines({ progress: 0.42, reached }, { needsS: 315, projectLimitS })
    expect(estimated(600)).toMatchObject({ note: 'About 6 minutes in all.', warning: '', allowS: null })
    expect(estimated(1200).note).toBe('About 6 minutes in all. Limit 10 minutes.')
    expect(estimated(null).note).toBe('About 6 minutes in all. Limit 10 minutes.')
  })
  it('warns and offers more when the estimate does not fit', () => {
    expect(lines({ progress: 0.11, reached }, { needsS: 1430, isTooLong: true }))
      .toMatchObject({ note: '', warning: 'Needs about 25 minutes, limit 10 minutes.', allowS: 1800 })
  })
  it('checks the result once the solver has ended, without a warning', () => {
    expect(lines({ progress: 1, reached: { ...reached, value: 0.01 } }, { needsS: 1430, isTooLong: true }))
      .toMatchObject({ state: 'Checking the result…', hasClock: true, side: '10.0 of 10 ms', bar: 1, note: 'About 25 minutes in all.', warning: '' })
  })
  it('has no limit in a built-in circuit', () => {
    expect(lines({ max_seconds: null })).toMatchObject({ state: 'Simulating…', hasClock: true, hasSpinner: true, bar: null, note: '' })
  })
  it('keeps the last values without a connection', () => {
    expect(lines({ progress: 0.42, reached }, { isOffline: true, needsS: 1430, isTooLong: true }))
      .toMatchObject({ state: 'No connection', hasClock: false, side: '4.2 of 10 ms', bar: 0.42, note: 'The run goes on without this page.', warning: '', allowS: null })
  })
  it('keeps everything but its state while it stops', () => {
    expect(lines({ progress: 0.42, reached }, { isStopping: true, needsS: 315 }))
      .toMatchObject({ state: 'Stopping…', hasClock: false, hasSpinner: false, bar: 0.42, note: 'About 6 minutes in all.' })
  })
  it.each([[0, 'starts next'], [1, '1 run goes first'], [2, '2 runs go first']])('waits with %i ahead', (ahead, side) => {
    expect(lines({ state: 'waiting', started: null, ahead })).toEqual(
      { state: 'Waiting for its turn', hasClock: false, hasSpinner: false, side, bar: null, note: 'The time limit has not started.', warning: '', allowS: null })
  })
  it('keeps place and bar while it is paused', () => {
    expect(lines({ state: 'waiting', progress: 0.42, reached }, { needsS: 315 }))
      .toMatchObject({ state: 'Paused, another run goes first', hasClock: false, side: '4.2 of 10 ms', bar: 0.42, note: 'The time limit stands still.' })
  })
  it('keeps the warning while it is paused, so that nothing moves by the minute', () => {
    expect(lines({ state: 'waiting', progress: 0.11, reached }, { needsS: 1430, isTooLong: true })).toMatchObject({ note: '', warning: 'Needs about 25 minutes, limit 10 minutes.', allowS: 1800 })
  })
})

const ended = (run: Partial<LabRun>, more: Partial<Parameters<typeof endedRunLines>[0]> = {}) =>
  endedRunLines({ run: openRun({ ended: '2026-12-25T12:10:00Z', ...run }), projectLimitS: 600, isCurrentRevision: true, formatTime: () => '15:20', ...more })
const again = { does: 'again', label: 'Run again', limitS: null }
const reason = (code: NonNullable<LabRun['reason']>['code'], text = 'Server text.') => ({ code, text })

describe('a run that ended without a result', () => {
  it.each<[string, Partial<LabRun>, string]>([
    ['at a place', { progress: 0.42, reached }, 'Stopped at 4.2 of 10 ms'],
    ['in a sweep', { progress: 0.42 }, 'Stopped at 42 %'],
    ['by another member', { progress: 0.42, reached, stopped_by: 'Maria Weber' }, 'Stopped by Maria Weber at 4.2 of 10 ms'],
    ['without a place', {}, 'Stopped after 2:12'],
    ['before it began', { started: null }, 'Stopped before it started'],
  ])('was stopped %s', (_, run, text) => {
    expect(ended({ state: 'stopped', seconds: 132.4, ...run })).toEqual({ badge: { word: 'Stopped', tone: 'neutral' }, text, action: again })
  })
  it('offers a longer limit after the limit', () => {
    const run = { state: 'limit' as const, needs_seconds: 1430, reason: reason('LIMIT') }
    expect(ended(run)).toEqual({ badge: { word: 'Time limit', tone: 'warning' }, text: 'Server text.', action: { does: 'again', label: 'Run again with 30 minutes', limitS: 1800 } })
    expect(ended({ ...run, needs_seconds: null }).action).toMatchObject({ label: 'Run again with 20 minutes', limitS: 1200 })
    for (const projectLimitS of [1800, 3600]) expect(ended(run, { projectLimitS }).action).toEqual(again)
  })
  it.each<[LabRun['state'], NonNullable<LabRun['reason']>['code'], string, boolean]>([
    ['memory', 'MEMORY', 'Out of memory', false], ['memory', 'DISK', 'Disk full', false], ['failed', 'INVALID', 'Failed', false],
    ['failed', 'CRASHED', 'Failed', true], ['interrupted', 'INTERRUPTED', 'Interrupted', true],
  ])('%s with %s says %s', (state, code, word, canRepeat) => {
    expect(ended({ state, reason: reason(code) })).toEqual({ badge: { word, tone: 'warning' }, text: 'Server text.', action: canRepeat ? again : null })
  })
  it('can be opened when its result was not stored', () => {
    expect(ended({ state: 'done', reason: reason('NOT_STORED'), report_until: '2026-12-26T12:10:00Z' }))
      .toEqual({ badge: { word: 'Done', tone: 'neutral' }, text: 'Server text. It can be opened until 15:20.', action: { does: 'show', label: 'Show' } })
  })
  it('has no way to run again on another revision, and says why', () => {
    expect(ended({ state: 'interrupted', reason: reason('INTERRUPTED') }, { isCurrentRevision: false })).toMatchObject({ text: 'Server text. Lab runs only on the current revision.', action: null })
    expect(ended({ state: 'stopped', started: null }, { isCurrentRevision: false }).text).toBe('Stopped before it started. Lab runs only on the current revision.')
    expect(ended({ state: 'memory', reason: reason('MEMORY') }, { isCurrentRevision: false }).text).toBe('Server text.')
  })
})

it.each([
  ['agent', null, 'From an agent'], ['cli', null, 'From the command line'], ['page', 'Maria Weber', 'From Maria Weber'],
  ['agent', 'Maria Weber', 'From an agent, Maria Weber'], ['page', null, 'From the page'],
] as const)('a run from %s by %s is "%s"', (source, by, text) => { expect(originText({ source, by })).toBe(text) })

describe('an open run of the chip', () => {
  const reached = { axis: 's', value: 412.7, end: 1200 }
  const says = (run: Parameters<typeof chipRun>[0], more: Partial<Parameters<typeof openRunLines>[0]> = {}) =>
    openRunLines({ run: chipRun(run), projectLimitS: 600, needsS: null, isTooLong: false, isOffline: false, isStopping: false, places: 7, ...more })
  it('has its chip time opposite the clock, never without the word', () => {
    expect(says({ progress: 0.34, reached }, { needsS: 400 })).toMatchObject({ state: 'Emulating…', hasClock: true, side: 'Chip time 412 of 1200 s', bar: 0.34, note: 'About 7 minutes in all.' })
    expect(says({})).toMatchObject({ state: 'Emulating…', hasSpinner: true, side: '', bar: null, note: 'Limit 10 minutes.' })
  })
  it('says what it does after the last chip time', () => {
    const end = { progress: 1, reached: { ...reached, value: 1200 } }
    expect(says(end, { needsS: 900, isTooLong: true })).toMatchObject({ state: 'Finishing…', side: 'Chip time 1200 of 1200 s', note: 'Limit 10 minutes.', allowS: null })
    expect(says({ ...end, firmware: { kind: 'experiment' } }).state).toBe('Checking…')
  })
  it('offers more time like a simulation', () => {
    expect(says({ progress: 0.13, reached }, { needsS: 1430, isTooLong: true })).toMatchObject({ warning: 'Needs about 25 minutes, limit 10 minutes.', allowS: 1800 })
  })
  const waits = { state: 'waiting' as const, started: null }
  it.each<[LabRunWaitsFor | null, string, string, string]>([
    ['emulator', 'Waiting for a free emulator', '2 runs go first', 'A run must end before this one can start. The time limit has not started.'],
    ['turn', 'Waiting for its turn', '2 runs go first', 'Long runs take turns on the processors. The time limit has not started.'],
    ['member', 'Waiting until another of your runs ends', '', 'The time limit has not started.'],
    ['live', 'Waiting until a live view is switched off', '', 'The time limit has not started.'],
    ['qualification', 'Waiting until a qualification run ends', '', 'The time limit has not started.'],
    ['impedance', 'Waiting until an impedance calculation ends', '', 'The time limit has not started.'],
    [null, 'Waiting to start', '', 'The time limit has not started.'],
  ])('waits for %s', (waits_for, state, side, note) => {
    expect(says({ ...waits, waits_for, ahead: 2 })).toMatchObject({ state, side, note, bar: null, hasClock: false })
  })
  it('does not call the run of somebody else mine, and says how to add emulators where there is one', () => {
    expect(says({ ...waits, waits_for: 'member', mine: false }).state).toBe('Waiting until another run of the same person ends')
    expect(says({ ...waits, waits_for: 'emulator' }, { places: 1 }).note)
      .toBe('This server has one emulator, so a run must end before this one can start. The time limit has not started. docs/hosting.md says how to add emulators.')
  })
  it('is paused in one word, with the reason below', () => {
    expect(says({ state: 'waiting', progress: 0.34, reached })).toMatchObject({ state: 'Paused', side: 'Chip time 412 of 1200 s', bar: 0.34, note: 'Another run goes first. The time limit stands still.' })
  })
  it('has the fixed limit of a qualification', () => {
    expect(says({ max_seconds: null, firmware: { kind: 'qualification' } })).toMatchObject({ hasSpinner: true, side: '', note: 'Limit 2 minutes, fixed for qualification runs.', allowS: null })
  })
  it('never shows an end for a live view', () => {
    expect(placeText(chipRun({ reached: { axis: 's', value: 3, end: null }, firmware: { kind: 'live' } }))).toBe('')
  })
})
