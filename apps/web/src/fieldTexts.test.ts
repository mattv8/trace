import { describe, expect, it } from 'vitest'
import type { FieldCode, FieldRunState } from './fieldApi'
import type { FieldPlace } from './fieldData'
import { announcement, placeQuantity, placeValue, statusLine, type Heard, type StatusInput } from './fieldTexts'

const line = (state: FieldRunState | null, more: Partial<StatusInput> = {}, canRun = true) =>
  statusLine({ state, code: '', reason: '', elapsedS: 0, dataFailed: false, ...more }, canRun)
const WHY = 'The words of the server.'

describe('statusLine', () => {
  it.each<[string, FieldRunState | null, FieldCode | '', string, string | null, string]>([
    ['no answer yet', null, '', 'Checking for fields…', null, 'Checking for fields…'],
    ['NOT_CALCULATED', 'none', 'NOT_CALCULATED', 'Fields not calculated for this result.', 'Calculate fields', 'Fields not calculated for this result. Viewers cannot start them.'],
    ['REPLACED', 'none', 'REPLACED', `No fields: ${WHY}`, 'Calculate fields', `No fields: ${WHY} Viewers cannot start them.`],
    ['EVICTED', 'none', 'EVICTED', `No fields: ${WHY}`, 'Calculate fields', `No fields: ${WHY} Viewers cannot start them.`],
    ['OUTDATED', 'none', 'OUTDATED', `No fields: ${WHY}`, 'Calculate fields', `No fields: ${WHY} Viewers cannot start them.`],
    ['QUEUED', 'waiting', 'QUEUED', 'Fields: waiting for their turn. Previews, checks and manufacturing files go first.', null, 'Fields: waiting for their turn. Previews, checks and manufacturing files go first.'],
    ['INTERRUPTED', 'waiting', 'INTERRUPTED', `Fields: ${WHY}`, null, `Fields: ${WHY}`],
    ['ready', 'ready', '', 'Fields ready. Calculated, not measured.', null, 'Fields ready. Calculated, not measured.'],
    ['NOT_ROUTED', 'refused', 'NOT_ROUTED', 'No fields: the board is not routed.', null, 'No fields: the board is not routed.'],
    ['NOT_FILLED', 'refused', 'NOT_FILLED', 'No fields: the renders for this revision are missing. Update renders, then calculate again.', 'Calculate fields', 'No fields: the renders for this revision are missing. Viewers cannot update them.'],
    ['NOT_REPRODUCED', 'refused', 'NOT_REPRODUCED', 'No fields: the simulation could not be repeated exactly.', null, 'No fields: the simulation could not be repeated exactly.'],
    ...(['NOT_CALCULABLE', 'BUILT_IN_MODEL', 'PRIVATE_MODEL', 'NO_WAVEFORM', 'FIRMWARE_LOOP', 'DIGITAL_BENCH'] as const)
      .map(code => [code, 'refused', code, `No fields: ${WHY}`, null, `No fields: ${WHY}`] as [string, FieldRunState, FieldCode, string, null, string]),
    ['TOO_LARGE', 'failed', 'TOO_LARGE', 'No fields: this board is too large to calculate here.', null, 'No fields: this board is too large to calculate here.'],
    ...(['TIMEOUT', 'CRASHED', 'STOPPED_TWICE', ''] as const)
      .map(code => [code || 'failed without a code', 'failed', code, `Fields failed: ${WHY}`, 'Try again', `Fields failed: ${WHY} Viewers cannot start them again.`] as [string, FieldRunState, FieldCode | '', string, string, string]),
  ])('%s', (_name, state, code, text, action, forViewers) => {
    const member = line(state, { code, reason: WHY })
    expect(member.text).toBe(text)
    expect(member.action?.label ?? null).toBe(action)
    expect(member.isBusy).toBe(false)
    expect(line(state, { code, reason: WHY }, false)).toEqual({ text: forViewers, action: null, isBusy: false })
  })
  it('counts the time while it reads and calculates', () => {
    expect(line('recording', { elapsedS: 3.4 })).toEqual({ text: "Fields: reading every pad's voltage and current… 0:03", action: null, isBusy: true })
    expect(line('calculating', { elapsedS: 72 })).toEqual({ text: 'Fields: calculating… 1:12', action: null, isBusy: true })
  })
  it('lets everybody load a failed download again', () => {
    for (const canRun of [true, false]) {
      expect(line('ready', { dataFailed: true }, canRun)).toEqual({ text: 'Could not load the fields.', action: { label: 'Try again', does: 'load' }, isBusy: false })
    }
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
