import { describe, expect, it } from 'vitest'
import { analogPath56, analogY56, buildLanes, formatScaledVoltage, levelAt, levelWord, partLengths, seconds, shownRange, ticks, voltageAt, type PinEvent } from './labPins'

const S = 1_000_000_000
const events: PinEvent[] = [
  { at_ns: 5, kind: 'gpio', gpio: 25, level: 1 },
  { at_ns: 1, kind: 'input', gpio: 25, level: 0 },
  { at_ns: 2, kind: 'gpio', gpio: 2, level: 0 },
  { at_ns: 6, kind: 'analog', pin: 34, mv: 2000 },
  { at_ns: 0, kind: 'analog', pin: 34, mv: 0 },
  { at_ns: 4, kind: 'analog', pin: 34, mv: 1000 },
  { at_ns: 8, kind: 'gpio', gpio: 25, level: 'Z' },
  { at_ns: 9, kind: 'gpio', gpio: 25, level: 'X' },
  { at_ns: 11, kind: 'gpio', gpio: 99, level: 1 },
]

describe('pin lanes', () => {
  it('groups and sorts digital and analog lanes', () => {
    const lanes = buildLanes(events, [])
    expect(lanes.digital.map(lane => lane.key)).toEqual(['2-gpio', '25-gpio', '25-input', '99-gpio'])
    expect(lanes.digital[1].events.map(event => event.at_ns)).toEqual([5, 8, 9])
    expect(lanes.analog.map(lane => [lane.key, lane.pin, lane.events.map(({ at_ns, mv }) => [at_ns, mv])])).toEqual([['34-analog', 34, [[0, 0], [4, 1000], [6, 2000]]]])
  })
  it('keeps the lanes that only the marks of the record name', () => {
    const marks = [
      { seq: 1, at_ns: 1, state: [{ at_ns: 0, kind: 'gpio', gpio: 4, level: 'Z' as const }, { at_ns: 0, kind: 'gpio', gpio: 7, level: 'Z' as const }, { at_ns: 1, kind: 'gpio', gpio: 5, level: 1 }] },
      { seq: 9, at_ns: 9, state: [{ at_ns: 0, kind: 'gpio', gpio: 4, level: 'Z' as const }, { at_ns: 8, kind: 'gpio', gpio: 7, level: 'Z' as const }, { at_ns: 7, kind: 'gpio', gpio: 5, level: 'Z' as const }, { at_ns: 3, kind: 'analog', pin: 34, mv: 5 }] },
    ]
    const lanes = buildLanes(events.slice(0, 1), marks)
    expect(lanes.digital.map(lane => [lane.key, lane.isDriven, lane.events.length])).toEqual([['4-gpio', false, 0], ['5-gpio', true, 0], ['7-gpio', true, 0], ['25-gpio', true, 1]])
    expect(lanes.analog.map(lane => lane.key)).toEqual(['34-analog'])
  })
  it('draws scaled voltage steps held to the playhead', () => {
    expect(analogPath56([], 10, 10)).toBe('')
    expect(analogPath56([{ at_ns: 5, mv: 0 }], 4, 10)).toBe('')
    expect([analogY56(-1), analogY56(1650), analogY56(4000)]).toEqual([50, 28, 6])
    expect(analogPath56([{ at_ns: 0, mv: 0 }, { at_ns: 5, mv: 3300 }], 10, 10)).toBe('M 0 50 H 500 V 6 H 1000')
    expect(formatScaledVoltage(2000, { unit: '%', factor: 0.01 })).toBe('20%')
    expect(formatScaledVoltage(2000, { unit: 'V', factor: 0.001, source_net: 'NET' })).toBe('2.00 V NET')
  })
  it('finds the latest level by pin and kind, including unknown states', () => {
    expect(levelAt(events, 25, 4)).toBeUndefined()
    expect(levelAt(events, 25, 5)).toBe(1)
    expect(levelAt(events, 25, 8)).toBe('Z')
    expect(levelAt(events, 25, 10)).toBe('X')
    expect(levelAt(events, 25, 10, 'input')).toBe(0)
  })
  it('finds the latest voltage', () => {
    expect(voltageAt(events, 34, -1)).toBeUndefined()
    expect(voltageAt(events, 34, 5)).toBe(1000)
    expect(voltageAt(events, 34, 10)).toBe(2000)
  })
  it('formats seconds and state words', () => {
    expect(seconds(2_400_000_000)).toBe('2.40 s')
    expect([1, 0, 'Z', 'X', undefined].map(level => levelWord(level as 1 | 0 | 'Z' | 'X' | undefined)))
      .toEqual(['High', 'Low', 'Not driven', 'Not known', 'Not known'])
  })
  it('formats part states and tick labels', () => {
    expect(levelWord(0, { name: 'D1', kind: 'led', active: 0 })).toBe('On')
    expect(levelWord(1, { name: 'K1', kind: 'relay', active: 0 })).toBe('Open')
    expect(levelWord(0, { name: 'SW1', kind: 'button', active: 0 }, 'input')).toBe('Pressed')
    expect(levelWord(0, { name: 'SW1', kind: 'button', active: 0 }, 'gpio')).toBe('Low')
    expect(ticks({ fromNs: 0, toNs: 10 * S }, 5)).toEqual(['0 s', '2.5 s', '5 s', '7.5 s', '10 s'])
    expect(ticks({ fromNs: 0, toNs: 10 * S }, 3)).toEqual(['0 s', '5 s', '10 s'])
    expect(ticks({ fromNs: 294.1 * S, toNs: 294.2 * S }, 5)).toEqual(['294.1 s', '294.125 s', '294.15 s', '294.175 s', '294.2 s'])
  })
})

describe('the part that is shown', () => {
  const ended = { mode: 'ended' as const, axisNs: 1200.5 * S, reachedNs: 1200.5 * S }

  it('offers only parts that are shorter than the record', () => {
    expect(partLengths(1200 * S)).toEqual([100 * S, 10 * S, S, S / 10])
    expect(partLengths(10 * S)).toEqual([S, S / 10])
    expect(partLengths(S / 10)).toEqual([])
  })
  it('stands still while the place is in it and turns the page when the place leaves it', () => {
    expect(shownRange(ended, 10 * S, 294.1 * S)).toEqual({ fromNs: 290 * S, toNs: 300 * S })
    expect(shownRange(ended, 10 * S, 299.9 * S)).toEqual({ fromNs: 290 * S, toNs: 300 * S })
    expect(shownRange(ended, 10 * S, 300 * S)).toEqual({ fromNs: 300 * S, toNs: 310 * S })
    expect(shownRange(ended, 10 * S, 1200.5 * S)).toEqual({ fromNs: 1190.5 * S, toNs: 1200.5 * S })
  })
  it('shows everything without a length, or with one that is not shorter', () => {
    expect(shownRange(ended, 0, 5 * S)).toEqual({ fromNs: 0, toNs: 1200.5 * S })
    expect(shownRange({ ...ended, axisNs: 5 * S }, 10 * S, S)).toEqual({ fromNs: 0, toNs: 5 * S })
  })
  it('shows the last minute of a live view', () => {
    expect(shownRange({ mode: 'live', axisNs: 20 * S, reachedNs: 20 * S }, 10 * S, 20 * S)).toEqual({ fromNs: 0, toNs: 20 * S })
    expect(shownRange({ mode: 'live', axisNs: 251 * S, reachedNs: 251 * S }, 0, 251 * S)).toEqual({ fromNs: 191 * S, toNs: 251 * S })
  })
})
