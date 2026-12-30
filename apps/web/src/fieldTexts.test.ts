import { describe, expect, it } from 'vitest'
import type { FieldCode, FieldRunState } from './fieldApi'
import type { FieldPlace } from './fieldData'
import { testShown, testSummary } from './fieldTestView'
import {
  announcement, endedAtLimit, isRepeatedPress, limitedText, placeQuantity, placeValue, shownProgress, spokenNext, statusLine, type Heard, type StatusInput, type Viewpoint,
} from './fieldTexts'

const input = (state: FieldRunState | null, more: Partial<StatusInput> = {}): StatusInput => ({
  state, code: '', reason: '', endedBy: null, needsS: null, elapsedS: 0, limitS: 600, projectLimitS: 600, ahead: null, isStopping: false, shown: null, dataFailed: false, ...more,
})
const line = (state: FieldRunState | null, more: Partial<StatusInput> = {}, view: Partial<Viewpoint> = {}) => statusLine(input(state, more), { canRun: true, ...view })
const plain = (text: string) => text.replaceAll('\u00a0', ' ')
const summaryAt = (mesh: Record<string, unknown>) => ({ ...testSummary, limits: { ...testSummary.limits, mesh } })
const WHY = 'The words of the server.'

describe('statusLine without a calculation', () => {
  it.each<[string, FieldRunState | null, FieldCode | '', string, string | null, string]>([
    ['no answer yet', null, '', 'Checking for fields…', null, 'Checking for fields…'],
    ['NOT_CALCULATED', 'none', 'NOT_CALCULATED', 'Fields not calculated for this result.', 'Calculate fields', 'Fields not calculated for this result. Viewers cannot start them.'],
    ['STOPPED', 'none', 'STOPPED', 'No fields: the calculation was stopped.', 'Calculate fields', 'No fields: the calculation was stopped. Viewers cannot start them.'],
    ...(['REPLACED', 'EVICTED', 'OUTDATED'] as const)
      .map(code => [code, 'none', code, `No fields: ${WHY}`, 'Calculate fields', `No fields: ${WHY} Viewers cannot start them.`] as [string, FieldRunState, FieldCode, string, string, string]),
    ['ready', 'ready', '', 'Fields ready. Calculated, not measured.', null, 'Fields ready. Calculated, not measured.'],
    ['NOT_ROUTED', 'refused', 'NOT_ROUTED', 'No fields: the board is not routed.', null, 'No fields: the board is not routed.'],
    ['NOT_FILLED', 'refused', 'NOT_FILLED', 'No fields: the renders for this revision are missing. Update renders, then calculate again.', 'Calculate fields', 'No fields: the renders for this revision are missing. Viewers cannot update them.'],
    ['NOT_REPRODUCED', 'refused', 'NOT_REPRODUCED', 'No fields: the simulation could not be repeated exactly.', null, 'No fields: the simulation could not be repeated exactly.'],
    ['NOT_RECORDED, which only a start by hand simulates again', 'refused', 'NOT_RECORDED', `No fields: ${WHY}`, 'Calculate fields', `No fields: ${WHY} Viewers cannot start them.`],
    ...(['NOT_CALCULABLE', 'BUILT_IN_MODEL', 'PRIVATE_MODEL', 'NO_WAVEFORM', 'FIRMWARE_LOOP', 'DIGITAL_BENCH', 'TOO_MANY_SAMPLES'] as const)
      .map(code => [code, 'refused', code, `No fields: ${WHY}`, null, `No fields: ${WHY}`] as [string, FieldRunState, FieldCode, string, null, string]),
    ['TOO_LARGE', 'failed', 'TOO_LARGE', 'No fields: this board is too large to calculate here.', null, 'No fields: this board is too large to calculate here.'],
    ['TIMEOUT', 'failed', 'TIMEOUT', 'Fields failed: the calculation stood still for 10 minutes.', 'Try again', 'Fields failed: the calculation stood still for 10 minutes. Viewers cannot start them again.'],
    ...(['CRASHED', 'STOPPED_TWICE', 'RECORDING', ''] as const)
      .map(code => [code || 'failed without a code', 'failed', code, `Fields failed: ${WHY}`, 'Try again', `Fields failed: ${WHY} Viewers cannot start them again.`] as [string, FieldRunState, FieldCode | '', string, string, string]),
  ])('%s', (_name, state, code, text, action, forViewers) => {
    const member = line(state, { code, reason: WHY })
    expect(member.text).toBe(text)
    expect(member.action?.label ?? null).toBe(action)
    expect(member.isBusy).toBe(false)
    expect(line(state, { code, reason: WHY }, { canRun: false })).toMatchObject({ text: forViewers, action: null, isBusy: false })
  })
  it('lets everybody load a failed download again', () => {
    for (const canRun of [true, false]) {
      expect(line('ready', { dataFailed: true }, { canRun })).toMatchObject({ text: 'Could not load the fields.', action: { label: 'Try again', does: 'load' }, isBusy: false })
    }
  })
  it('offers more time where the limit ended the simulation before the fields, or KiCad', () => {
    const recording = { code: 'RECORDING', reason: WHY, endedBy: 'LIMIT' } as const
    expect(line('failed', recording)).toMatchObject({ text: `Fields failed: ${WHY}`, action: { does: 'raise', label: 'Recalculate with 20 minutes', limitS: 1200 } })
    expect(line('failed', { ...recording, needsS: 1428.6 }).action).toMatchObject({ label: 'Recalculate with 30 minutes', limitS: 1800 })
    expect(line('failed', { ...recording, endedBy: 'MEMORY' }).action).toMatchObject({ does: 'calculate', label: 'Try again' })
    expect(line('failed', { ...recording, code: 'NOT_FILLED' })).toMatchObject({ text: `Fields failed: ${WHY}`, action: { does: 'raise' } })
    expect(line('failed', recording, { canRun: false })).toMatchObject({ text: `Fields failed: ${WHY} Viewers cannot start them again.`, action: null })
  })
})

describe('statusLine during a calculation', () => {
  const [wait, late] = [{ code: 'QUEUED', reason: WHY }, { elapsedS: 620.4, progress: 0.97 }]
  it.each<[string, FieldRunState, Partial<StatusInput>, string, string]>([
    ['two go first', 'waiting', { ...wait, ahead: 2 }, 'Fields: 2 calculations go first. The time limit has not started.', 'Fields: 2 calculations go first.'],
    ['one goes first', 'waiting', { ...wait, ahead: 1 }, 'Fields: 1 calculation goes first. The time limit has not started.', 'Fields: 1 calculation goes first.'],
    ['the next one', 'waiting', { ...wait, ahead: 0 }, 'Fields: starting next. The time limit has not started.', 'Fields: starting next.'],
    ['an unknown number', 'waiting', wait, 'Fields: waiting for their turn. The time limit has not started.', 'Fields: waiting for their turn.'],
    ['a worker that is gone', 'waiting', { code: 'INTERRUPTED', reason: WHY, ahead: 0 }, `Fields: ${WHY}`, `Fields: ${WHY}`],
    ['recording', 'recording', { elapsedS: 3.4 }, 'Fields: simulating again for the current of every pad… 0:03, limit 10 minutes', 'Fields: simulating… 0:03'],
    ['calculating', 'calculating', { elapsedS: 130 }, 'Fields: calculating… 2:10, limit 10 minutes', 'Fields: calculating… 2:10'],
    ['at the limit', 'calculating', { elapsedS: 600 }, 'Fields: calculating… 10:00, limit 10 minutes', 'Fields: calculating… 10:00'],
    ['past the limit', 'calculating', late, 'Fields: finishing… 10:20, limit 10 minutes', 'Fields: finishing… 10:20'],
    ['with an agent\'s own limit', 'calculating', { elapsedS: 620, limitS: 1800 }, 'Fields: calculating… 10:20, limit 30 minutes', 'Fields: calculating… 10:20'],
  ])('%s', (_name, state, more, text, narrow) => {
    const member = line(state, more)
    expect(member.text).toBe(text)
    expect(member.pieces.filter(piece => !piece.isExtra).map(piece => piece.text).join('')).toBe(narrow)
    expect(member.action).toEqual({ does: 'stop', label: 'Stop', isPressed: false })
    expect(member.isBusy).toBe(state !== 'waiting')
    expect(line(state, more, { canRun: false })).toMatchObject({ text, action: null })
  })
  it('says that it stops until it has', () => {
    for (const state of ['waiting', 'recording', 'calculating'] as const) {
      expect(line(state, { isStopping: true })).toMatchObject({ text: 'Fields: stopping…', action: { does: 'stop', isPressed: true }, isBusy: true })
    }
  })
  it('starts in the first moment after a run, unless there is more to say', () => {
    for (const state of [null, 'waiting'] as const) expect(line(state, wait, { isStarting: true })).toMatchObject({ text: 'Fields: starting…', action: null, isBusy: true })
    expect(line('calculating', {}, { isStarting: true }).text).toContain('calculating')
    expect(line('ready', {}, { isStarting: true }).text).toContain('Fields ready.')
  })
  it('has a bar while the share is known', () => {
    expect(shownProgress({ state: 'calculating', progress: 0.42, isStopping: false })).toBe(0.42)
    expect(shownProgress({ state: 'recording', progress: 0.3, isStopping: false })).toBe(0.3)
    expect(shownProgress({ state: 'calculating', progress: 0, isStopping: false })).toBeNull()
    expect(shownProgress({ state: 'calculating', progress: 0.42, isStopping: true })).toBeNull()
    expect(shownProgress({ state: 'ready', progress: 1, isStopping: false })).toBeNull()
  })
})

describe('statusLine with fields', () => {
  const limited = { shown: testShown({ summary: summaryAt({ limited_by: 'time', error_pct: 7.94321 }) }) }
  const unknown = { shown: testShown({ summary: summaryAt({ limited_by: 'time', error_pct: null }) }) }
  const more = { does: 'raise', label: 'Recalculate with 20 minutes', limitS: 1200 }
  const ended = 'Fields cut short by the 10 minute limit,'
  it.each<[string, Partial<StatusInput>, string, object | null]>([
    ['stopped recalculation', { code: 'STOPPED', reason: WHY }, 'Fields ready. The last recalculation was stopped. Calculated, not measured.', null],
    ['failed recalculation', { code: 'CRASHED', reason: WHY }, `Fields ready. The last recalculation failed: ${WHY} Calculated, not measured.`, null],
    ['recalculation that stood still', { code: 'TIMEOUT', reason: WHY }, 'Fields ready. The last recalculation failed: the calculation stood still for 10 minutes. Calculated, not measured.', null],
    ['refused recalculation', { code: 'NOT_FILLED', reason: WHY }, `Fields ready. The last recalculation failed: ${WHY} Calculated, not measured.`, null],
    ['replaced recalculation', { code: 'REPLACED', reason: WHY }, 'Fields ready. The last recalculation did not run, because a newer request took its place. Calculated, not measured.', null],
    ['recalculation whose simulation met the limit', { code: 'RECORDING', reason: WHY, endedBy: 'LIMIT', needsS: 1428 }, `Fields ready. The last recalculation failed: ${WHY} Calculated, not measured.`, { does: 'raise', label: 'Recalculate with 30 minutes', limitS: 1800 }],
    ['ended at the limit', limited, `${ended} up to 7.94 % off. Calculated, not measured.`, more],
    ['error unknown', unknown, `${ended} accuracy unknown. Calculated, not measured.`, more],
    ['ended at the limit, then stopped', { ...limited, code: 'STOPPED', reason: WHY }, `${ended} up to 7.94 % off. Calculated, not measured.`, more],
    ['ended at the limit, then failed', { ...limited, code: 'CRASHED', reason: WHY }, `Fields ready. The last recalculation failed: ${WHY} These were cut short by the 10 minute limit, up to 7.94 % off. Calculated, not measured.`, more],
  ])('%s', (_name, given, text, action) => {
    const member = line('ready', given)
    expect(plain(member.text)).toBe(text)
    expect(member.action).toEqual(action)
    expect(plain(line('ready', given, { canRun: false }).text)).toBe(action ? `${text} Viewers cannot recalculate the fields.` : text)
    expect(line('ready', given, { canRun: false }).action).toBeNull()
  })
  it('puts a warning in front of those only that the limit cut short', () => {
    expect([limited, unknown, { ...limited, code: 'CRASHED' }].map(given => line('ready', given).isWarning)).toEqual([true, true, true])
    expect([{}, { code: 'CRASHED' }, { shown: testShown() }].map(given => line('ready', given).isWarning)).toEqual([false, false, false])
  })
  it('names the limit that the shown fields had, not that of the calculation that failed', () => {
    const shown = { ...limited.shown, limitS: 600 }
    expect(line('ready', { shown, limitS: 1200, code: 'CRASHED', reason: WHY }).text).toContain('cut short by the 10 minute limit')
  })
  it('says that new fields are being loaded while the earlier ones are still shown', () => {
    const shown = testShown({ ...limited.shown, isEarlier: true })
    expect(line('ready', { shown })).toMatchObject({ text: 'Fields: loading…', isBusy: true, action: null })
    expect(line('ready', { shown, dataFailed: true })).toMatchObject({ text: 'Could not load the fields.', action: { does: 'load' } })
  })
  it('offers the limit of the project where it is higher already', () => {
    expect(line('ready', { ...limited, projectLimitS: 2700 }).action).toMatchObject({ label: 'Recalculate with 45 minutes', limitS: 2700 })
    expect(line('ready', { ...limited, projectLimitS: 60 }).action).toMatchObject(more)
  })
  it('names the error that remains only where time or memory ended the calculation', () => {
    expect(endedAtLimit(null)).toBeNull()
    expect(endedAtLimit(summaryAt({ limited_by: 'memory', error_pct: null }))).toEqual({ errorPct: null, limitedBy: 'memory' })
    expect(endedAtLimit(summaryAt({ limited_by: 'time', error_pct: 3 }))).toEqual({ errorPct: 3, limitedBy: 'time' })
    for (const by of ['agreement', 'finest', undefined]) expect(endedAtLimit(summaryAt({ limited_by: by, error_pct: 3 }))).toBeNull()
    expect(plain(limitedText(7.94321))).toBe('Up to 7.94 % off')
    expect(limitedText(null)).toBe('Accuracy unknown')
  })
})

describe('isRepeatedPress', () => {
  it('takes the second click of a double click and a press right after another one for one press', () => {
    expect(isRepeatedPress({ clicks: 1, sinceLastMs: Infinity })).toBe(false)
    expect(isRepeatedPress({ clicks: 2, sinceLastMs: 700 })).toBe(true)
    expect(isRepeatedPress({ clicks: 0, sinceLastMs: 30 })).toBe(true)
    expect(isRepeatedPress({ clicks: 0, sinceLastMs: 500 })).toBe(false)
  })
})

const place = (more: Partial<FieldPlace>): FieldPlace => ({
  id: 'p', kind: 'drop', net: 'V5', other_net: null, layer: null, at_mm: [0, 0], value: 1, unit: 'V', at: null, text: 'V5 from J1.1 to J2.1: 203 mV at 550 ns.', title: '', detail: '', ...more,
})

describe('places', () => {
  it.each<[Partial<FieldPlace>, string, string]>([
    [{ kind: 'drop', value: 0.20331, unit: 'V' }, '203 mV', 'voltage-drop'],
    [{ kind: 'drop', value: 1.0159, unit: 'V' }, '1020 mV', 'voltage-drop'],
    [{ kind: 'density', value: 114.504, unit: 'A/mm2' }, '115 A/mm²', 'current-density'],
    [{ kind: 'loss', value: 0.07206, unit: 'W' }, '72.1 mW', 'current-density'],
    [{ kind: 'detour', value: 83.503, unit: '%' }, '83.5 %', 'return-path'],
    [{ kind: 'impedance', value: 118.23, unit: 'ohm' }, '118 Ω', 'impedance'],
    [{ kind: 'gap', value: 25.2406, unit: 'V/mm' }, '25.2 V/mm', 'electric-stress'],
    [{ kind: 'magnetic', value: 2.7476e-4, unit: 'T' }, '275 µT', 'magnetic-field'],
    [{ kind: 'coupling', value: 4.2, unit: '%' }, '4.2 %', 'magnetic-field'],
  ])('%j', (more, value, quantity) => {
    expect(placeValue(place(more)).replace(/\u00a0/g, ' ')).toBe(value)
    expect(placeQuantity(place(more).kind)).toBe(quantity)
  })
})

describe('announcement', () => {
  const channel = (number: 1 | 2 | 3 | 4, label: string) => ({ number, trace: label, label, unit: 'V', shown: true })
  const quiet: Heard = {
    result: 'r1', state: 'ready', status: 'Fields ready. Calculated, not measured.', dataFailed: false, name: 'Voltage drop', place: null,
    channels: [channel(1, 'V5 at J2.1')], tracesReady: true, playing: false, time: '0.55 µs of 4 µs',
  }
  const said = (before: Partial<Heard>, now: Partial<Heard>) => announcement({ ...quiet, ...before }, { ...quiet, ...now })

  it('speaks when fields that were awaited are ready or failed', () => {
    expect(said({ state: 'calculating' }, {})).toBe('Fields ready. Calculated, not measured.')
    expect(said({ state: 'calculating' }, { state: 'failed', status: 'Fields failed: x' })).toBe('Fields failed: x')
    expect(said({}, { dataFailed: true, status: 'Could not load the fields.' })).toBe('Could not load the fields.')
  })
  it('speaks once when a calculation was stopped, also when the earlier fields are back', () => {
    const back = 'Fields ready. The last recalculation was stopped. Calculated, not measured.'
    expect(said({ state: 'calculating' }, { state: 'none', status: 'No fields: the calculation was stopped.' })).toBe('No fields: the calculation was stopped.')
    expect(said({ state: 'calculating', status: 'Fields: stopping…' }, { status: back })).toBe(back)
    expect(said({ state: 'calculating', status: 'Fields: calculating… 0:01' }, { state: 'calculating', status: 'Fields: stopping…' })).toBeNull()
  })
  it('is spoken again when a second calculation ends with the same words', () => {
    const ends = Array.from({ length: 3 }, () => said({ state: 'calculating' }, { state: 'none', status: 'No fields: the calculation was stopped.' })!)
    const contents = ends.reduce<string[]>((region, text) => [...region, spokenNext(region.at(-1) ?? '', text)], [])
    expect(contents.map(text => text.trim())).toEqual(ends)
    contents.slice(1).forEach((text, index) => expect(text).not.toBe(contents[index]))
  })
  it('stays silent about running seconds, the first answer and another simulation', () => {
    expect(said({ state: 'calculating', status: 'Fields: calculating… 0:01' }, { state: 'calculating', status: 'Fields: calculating… 0:02' })).toBeNull()
    expect(said({ state: 'waiting' }, { state: 'recording' })).toBeNull()
    expect(said({ state: null }, {})).toBeNull()
    expect(said({ result: 'r0', state: 'calculating', name: 'Impedance' }, {})).toBeNull()
  })
  it('names a new result, a place and a probe', () => {
    expect(said({}, { name: 'Impedance' })).toBe('Impedance')
    expect(said({}, { place: 'V5 from J1.1 to J2.1: 203 mV.', name: 'Impedance' })).toBe('V5 from J1.1 to J2.1: 203 mV.')
    expect(said({}, { channels: [...quiet.channels, channel(3, 'Current C1.1')] })).toBe('Channel 3: Current C1.1')
    expect(said({}, { channels: [channel(1, 'GND at J1.2')] })).toBe('Channel 1: GND at J1.2')
  })
  it('says nothing about the channels a result starts with, or removed ones', () => {
    expect(said({ tracesReady: false, channels: [] }, {})).toBeNull()
    expect(said({}, { channels: [] })).toBeNull()
  })
  it('gives the time after a pause and never speaks while playing', () => {
    expect(said({ playing: true }, {})).toBe('0.55 µs of 4 µs')
    expect(said({}, { playing: true })).toBeNull()
    expect(said({ playing: true }, { playing: true, time: '0.6 µs of 4 µs', name: 'Impedance', state: 'failed' })).toBeNull()
  })
})
