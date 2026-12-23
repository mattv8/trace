import { describe, expect, it } from 'vitest'
import { analogPath, buildLanes, eventTimes, levelAt, levelWord, nextTime, previousTime, seconds, ticks, voltageAt, type PinEvent } from './labPins'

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
  it('groups and sorts visible digital and analog lanes', () => {
    const lanes = buildLanes(events, 10)
    expect(lanes.digital.map(lane => lane.key)).toEqual(['2-gpio', '25-gpio', '25-input'])
    expect(lanes.digital[1].events.map(event => event.at_ns)).toEqual([5, 8, 9])
    expect(lanes.analog).toEqual([{ key: '34-analog', pin: 34, steps: [
      { at_ns: 0, mv: 0 }, { at_ns: 4, mv: 1000 }, { at_ns: 6, mv: 2000 },
    ] }])
  })
  it('draws scaled voltage steps held to the playhead', () => {
    expect(analogPath([{ at_ns: 0, mv: 0 }, { at_ns: 5, mv: 1000 }, { at_ns: 8, mv: 3300 }], 10, 10))
      .toBe('M 0 28 H 500 V 20.727272727272727 H 800 V 4 H 1000')
    expect(analogPath([], 10, 10)).toBe('')
    expect(analogPath([{ at_ns: 5, mv: 0 }], 4, 10)).toBe('')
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
  it('sorts unique event times and steps strictly to neighbors', () => {
    const times = eventTimes([...events, events[0]], 9)
    expect(times).toEqual([0, 1, 2, 4, 5, 6, 8, 9])
    expect(previousTime(times, 0)).toBe(0)
    expect(previousTime(times, 5)).toBe(4)
    expect(nextTime(times, 5, 10)).toBe(6)
    expect(nextTime(times, 9, 10)).toBe(10)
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
    expect(ticks(10_000_000_000, 5)).toEqual(['0 s', '2.5 s', '5 s', '7.5 s', '10 s'])
    expect(ticks(10_000_000_000, 3)).toEqual(['0 s', '5 s', '10 s'])
  })
})
