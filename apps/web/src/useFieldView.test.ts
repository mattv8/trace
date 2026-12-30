import { describe, expect, it, vi } from 'vitest'
import type { FieldChannel, FieldCode, FieldRunState, FieldTrace } from './fieldApi'
import type { FieldPlace } from './fieldData'
import { boardResult, channelFor, choosePlace, firstChannels, firstMoment, followedResult, hasResults, placeBeside, putChannel, statesBesideList, viewedSlice, withProbe, type FieldResult } from './useFieldView'
import { testPlace } from './fieldTestView'

vi.mock('./fieldPicture', () => ({ fieldTrace: () => null }))

const chosen: FieldResult = { id: 'lab', label: 'load-step, nominal', revision: 'r1', bench: 'load-step', axis: null }
const listed = (id: string, revision: string, fields?: 'ready' | 'none' | 'calculating') => ({ id, revision, fields, settings: { bench: 'ripple', corner: 'hot' } })
const trace = (id: string, more: Partial<FieldTrace> = {}): FieldTrace =>
  ({ id, label: `V5 at ${id.slice(2)}`, unit: 'V', net: 'V5', ref: 'J2', pad: '1', report_name: null, default: null, points: 1, complex: false, ...more })
const channel = (number: FieldChannel['number'], id: string, shown = true): FieldChannel => ({ number, trace: id, label: `V5 at ${id.slice(2)}`, unit: 'V', shown })

describe('expired fields on the board', () => {
  it('keep their result chosen and offered, as their summary stays readable', () => {
    const state: FieldRunState = 'evicted'
    expect(boardResult(chosen, state, [], { revision: 'r1', followed: null })).toBe(chosen)
    expect(hasResults({ result: chosen, state })).toBe(true)
  })
})

describe('the result for Layout and 3D View', () => {
  const results = [listed('new', 'r1', 'none'), listed('other', 'r2', 'ready'), listed('ready', 'r1', 'ready'), listed('old', 'r1', 'ready')]
  const pick = { ...listed('picked', 'older'), created: '', checks: { pass: 0, fail: 0, unknown: 0 } }

  it.each(['none', 'failed', 'refused'] as const)('shows an explicit older pick with fields %s', fields => {
    expect(boardResult(chosen, 'ready', results, { revision: 'r1', followed: null, picked: { ...pick, fields } })).toMatchObject({ id: 'picked', revision: 'older' })
  })
  it('keeps the Lab axis when the pick is the shown run', () => {
    expect(boardResult(chosen, 'none', results, { revision: 'r1', followed: null, picked: { ...pick, id: chosen.id } })).toBe(chosen)
  })

  it.each([null, 'ready', 'waiting', 'recording', 'calculating'] as const)('is the one chosen in Lab in state %s', state => {
    expect(boardResult(chosen, state, results, { revision: 'r1', followed: null })).toBe(chosen)
  })
  it.each(['none', 'failed', 'refused'] as const)('is the newest ready one of the viewed revision when the chosen one is %s', state => {
    expect(boardResult(chosen, state, results, { revision: 'r1', followed: null })).toEqual({ id: 'ready', label: 'ripple, hot', revision: 'r1', bench: 'ripple', corner: 'hot', axis: null })
  })
  it('is the chosen one, with its reason, when nothing is ready', () => {
    expect(boardResult(chosen, 'refused', [listed('new', 'r1')], { revision: 'r1', followed: null })).toBe(chosen)
  })
  it('is the newest one also while its fields are calculated', () => {
    expect(boardResult(null, null, [listed('none', 'r1', 'none'), listed('new', 'r1', 'calculating'), listed('ready', 'r1', 'ready')], { revision: 'r1', followed: null })?.id).toBe('new')
  })
  it('is one that failed here once the server lists it as ready again', () => {
    const seen = statesBesideList(new Map([['new', 'failed'], ['on', 'calculating']]), 'on')
    const states = [listed('new', 'r1', 'ready'), listed('on', 'r1', 'none')].map(item => ({ ...item, fields: seen.get(item.id) ?? item.fields }))
    expect(states.map(item => item.fields)).toEqual(['ready', 'calculating'])
    expect(boardResult(null, null, states, { revision: 'r1', followed: null })?.id).toBe('new')
  })
  it('stays the one whose calculation ended without fields while it was followed', () => {
    const others = [listed('one', 'r1', 'none'), listed('ready', 'r1', 'ready')]
    const chosen = { id: 'one', label: 'one', revision: 'r1', bench: null, axis: null }
    expect(boardResult(chosen, 'none', others, { revision: 'r1', followed: 'one' })).toBe(chosen)
    expect(boardResult(null, null, others, { revision: 'r1', followed: 'one' })?.id).toBe('one')
    expect(boardResult(chosen, 'none', others, { revision: 'r1', followed: null })?.id).toBe('ready')
  })
  it('stays also when a newer one is listed by then, until somebody chooses another', () => {
    const others = [listed('newer', 'r1', 'ready'), listed('one', 'r1', 'none')]
    expect(boardResult(null, null, others, { revision: 'r1', followed: 'one' })?.id).toBe('one')
    expect(boardResult({ ...chosen, id: 'newer' }, 'ready', others, { revision: 'r1', followed: 'one' })?.id).toBe('newer')
  })
  it.each<[string, FieldRunState | null, FieldCode | '', boolean, string | null]>([
    ['failed before their eyes', 'failed', 'TIMEOUT', true, 'one'],
    ['refused after they asked for it', 'refused', 'NOT_FILLED', true, 'one'],
    ['still calculated, or again', 'calculating', '', true, 'one'],
    ['stopped, also before a reload', 'none', 'STOPPED', false, 'one'],
    ['ready', 'ready', '', true, null],
    ['failed long ago', 'failed', 'TIMEOUT', false, null],
    ['never calculated', 'none', 'NOT_CALCULATED', false, null],
  ])('is followed or not: one that is %s', (_, state, code, isFollowed, result) => {
    expect(followedResult({ result: 'one', state, code, isFollowed })).toBe(result)
  })
  it('is none without a choice and without fields', () => {
    expect(boardResult(null, null, [listed('new', 'r1', 'none'), listed('other', 'r2', 'calculating')], { revision: 'r1', followed: null })).toBeNull()
  })
})

describe('places', () => {
  const places = [testPlace({ id: 'a' }), testPlace({ id: 'b' }), testPlace({ id: 'c' })]
  it('follow each other round the ends', () => {
    expect(placeBeside(places, 'a', 1)?.id).toBe('b')
    expect(placeBeside(places, 'c', 1)?.id).toBe('a')
    expect(placeBeside(places, 'a', -1)?.id).toBe('c')
    expect([placeBeside(places, null, 1)?.id, placeBeside(places, null, -1)?.id, placeBeside([], null, 1)]).toEqual(['a', 'c', undefined])
  })
  it('bring their result and leave the peak view for their moment', () => {
    const field = { setQuantity: vi.fn(), setPeak: vi.fn(), setPlace: vi.fn() }
    choosePlace(field, testPlace({ id: 'gap', kind: 'gap', at: null }))
    expect(field.setQuantity).toHaveBeenCalledWith('electric-stress')
    expect(field.setPeak).not.toHaveBeenCalled()
    choosePlace(field, testPlace({ id: 'drop' }))
    expect(field.setPeak).toHaveBeenCalledWith(false)
    expect(field.setPlace).toHaveBeenLastCalledWith('drop')
  })
})

describe('the height in Layout', () => {
  const heights = [-1, -0.5, 0, 0.5, 1]
  it('lies on the viewed side, and is the nearest below the board instead of the top copper', () => {
    expect([0, 0.5, -1].map(chosen => viewedSlice(chosen, false, heights))).toEqual([0, 0.5, 1])
    expect([0, 0.5, -1].map(chosen => viewedSlice(chosen, true, heights))).toEqual([-0.5, -0.5, -1])
    expect(viewedSlice(0, true, [0, 0.5])).toBe(0)
  })
})

describe('the first moment', () => {
  const place = (kind: FieldPlace['kind'], at: number | null) => ({ kind, at }) as FieldPlace
  const moments = [{ check: 'dip', trace: 'v:J2.1', at: 5.5e-7, limit: 4.75, bound: 'minimum' as const }]

  it('is the first drop with a time, then the tightest check', () => {
    expect(firstMoment({ state: 'ready', moments, places: [place('gap', 3), place('drop', null), place('drop', 2), place('drop', 1)] })).toBe(2)
    expect(firstMoment({ state: 'ready', moments, places: [place('gap', 3), place('drop', null)] })).toBe(5.5e-7)
  })
  it.each([null, 'waiting', 'recording', 'calculating'] as const)('is open while the fields are on their way, in state %s', state => {
    expect(firstMoment({ state, moments, places: [place('drop', 1)] })).toBeUndefined()
  })
  it.each(['none', 'refused', 'failed'] as const)('is the check at once in state %s', state => {
    expect(firstMoment({ state, moments, places: undefined })).toBe(5.5e-7)
  })
  it('is open without either', () => {
    expect(firstMoment({ state: 'ready', moments: [], places: [place('gap', 3)] })).toBeUndefined()
  })
})

describe('channels', () => {
  const traces = [trace('v:J1.1', { default: 2 }), trace('i:J2.1', { unit: 'A' }), trace('v:J2.1', { default: 1 })]

  it('start from the defaults in their order', () => {
    expect(firstChannels(traces)).toEqual([channel(1, 'v:J2.1'), channel(2, 'v:J1.1')])
    expect(firstChannels([])).toEqual([])
  })
  it('leave one of four free, the last that no check names', () => {
    const four = ['v:J2.1', 'i:J1.1', 'v:J1.1', 'v:C1.1'].map((id, index) => trace(id, { default: (index + 1) as 1 | 2 | 3 | 4 }))
    const moment = (id: string) => ({ check: 'c', trace: id, at: 0, limit: 0, bound: 'minimum' as const })
    const started = (...named: string[]) => firstChannels(four, [], named.map(moment)).map(item => [item.number, item.trace])
    expect(started('v:J2.1')).toEqual([[1, 'v:J2.1'], [2, 'i:J1.1'], [3, 'v:J1.1']])
    expect(started('v:J2.1', 'v:J1.1', 'v:C1.1')).toEqual([[1, 'v:J2.1'], [2, 'v:J1.1'], [3, 'v:C1.1']])
    expect(started('v:J2.1', 'i:J1.1', 'v:J1.1', 'v:C1.1')).toHaveLength(3)
  })
  it('start from what was kept for the bench, without pads that are gone', () => {
    const field = { ...channel(4, 'b:24,9,0.5'), label: 'B at 24.0, 9.0 mm', unit: 'T' }
    expect(firstChannels(traces, [channel(3, 'i:J2.1', false), channel(1, 'v:J9.9'), field])).toEqual([{ ...channel(3, 'i:J2.1', false), unit: 'A' }, field])
    expect(firstChannels(traces, [channel(1, 'v:J9.9')])).toEqual(firstChannels(traces))
  })
  it('keep only the pad and take its name and unit from the present list', () => {
    const moved = [trace('v:J1.1'), trace('v:J2.1', { label: 'V3 at J2.1', net: 'V3', unit: 'mV' })]
    const saved = [{ ...channel(1, 'diff:2-3') }, channel(2, 'v:J2.1', false), channel(3, 'v:J2.1')]
    expect(firstChannels(moved, saved).map(({ label, unit, shown }) => [label, unit, shown])).toEqual([['Channel 2 − Channel 3', 'mV', true], ['V3 at J2.1', 'mV', false], ['V3 at J2.1', 'mV', true]])
  })
  it('take the lowest free number, show a hidden trace again and stop at four', () => {
    const two = [channel(1, 'v:J1.1', false), channel(3, 'v:J2.1')]
    expect(withProbe(two, 'i:J2.1', traces)?.map(item => [item.number, item.trace, item.unit])).toEqual([[1, 'v:J1.1', 'V'], [2, 'i:J2.1', 'A'], [3, 'v:J2.1', 'V']])
    expect(withProbe(two, 'v:J1.1', traces)).toEqual([channel(1, 'v:J1.1'), channel(3, 'v:J2.1')])
    const four = ([1, 2, 3, 4] as const).map(number => channel(number, `v:U${number}.1`))
    expect(withProbe(four, 'i:J2.1', traces)).toBeNull()
    expect(putChannel(four, channelFor(2, 'i:J2.1', traces, four)).map(item => item.trace)).toEqual(['v:U1.1', 'i:J2.1', 'v:U3.1', 'v:U4.1'])
  })
  it('name the traces the page makes', () => {
    expect(channelFor(1, 'b:24.08,9.8,0.5', traces, [])).toMatchObject({ label: 'B at 24.1, 9.8 mm', unit: 'T' })
    expect(channelFor(1, 'e:1,2,0', traces, [])).toMatchObject({ label: 'E at 1.0, 2.0 mm', unit: 'V/mm' })
    expect(channelFor(3, 'diff:2-1', traces, [{ ...channel(2, 'i:J2.1'), unit: 'A' }])).toMatchObject({ label: 'Channel 2 − Channel 1', unit: 'A' })
  })
})
