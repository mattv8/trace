import { describe, expect, it } from 'vitest'
import {
  AUTOMATIC, changeSettings, channelOf, differences, firstOfEachUnit, freeNumber, groupLanes, initialSetup, isSameSignal, laneRange, otherStyle, removeChannel, setChannel, shownSignals, toggleChannel, toggleOther, tracesOfOtherUnits, withoutBrokenDifferences, type SampledRecord,
} from './labChannels'
import type { FieldChannel } from './fieldApi'
import { scopeRecord } from './LabScopeField'
import type { ScopeTrace } from './labScope'

const x = [0, 1, 2]
const traces: ScopeTrace[] = [
  { name: 'input', unit: 'V', values: [5, 5, 5] }, { name: 'supply', unit: 'A', values: [0, 1, 1] }, { name: 'load', unit: 'V', values: [5, 4, 4.5] },
  { name: 'aux', unit: 'V', values: [1, 2, 3] }, { name: 'extra', unit: 'V', values: [0, 0, 1] },
]
const setup = initialSetup(traces, traces.map(trace => trace.name))
const record = { x, traces, axis: 's' }
const numbers = (state: typeof setup) => state.channels.map(channel => [channel.number, channel.trace])

describe('channels', () => {
  it('gives the first four traces a number and shows the others without one', () => {
    expect(numbers(setup)).toEqual([[1, 'input'], [2, 'supply'], [3, 'load'], [4, 'aux']])
    expect(setup.others).toEqual(['extra'])
    const signals = shownSignals(setup, record)
    expect(signals.map(signal => signal.number)).toEqual([1, 2, 3, 4, null])
    expect(signals[4].shape).toBe('square')
    expect(signals.slice(0, 4).every(signal => signal.shape === undefined)).toBe(true)
  })

  it('keeps 16 distinct colour and shape pairs in report order', () => {
    const all = Array.from({ length: 16 }, (_, index) => ({ name: `trace-${index}`, unit: 'V', values: [0] }))
    const styles = all.map(trace => otherStyle(all, trace.name))
    expect(new Set(styles.map(({ color, shape }) => `${color} ${shape}`)).size).toBe(16)
    expect(styles.map(({ color }) => color)).toEqual(all.map((_, index) => `var(--scope-${5 + index % 4})`))
    expect(styles.map(({ shape }) => shape)).toEqual(all.map((_, index) => ['circle', 'square', 'triangle', 'diamond'][(index + Math.floor(index / 4)) % 4]))
    const signals = shownSignals({ channels: [], settings: {}, others: all.map(trace => trace.name) }, { x: [0], traces: all, axis: 's' })
    expect(signals.map(({ color, shape }) => ({ color, shape }))).toEqual(styles.map(({ color, shape }) => ({ color, shape })))
  })

  it('keeps the number of a hidden channel, and frees that of a removed one', () => {
    expect(shownSignals(toggleChannel(setup, 2), record).map(signal => signal.number)).toEqual([1, 3, 4, null])
    const removed = removeChannel(setup, 2)
    expect(freeNumber(removed.channels)).toBe(2)
    const hidden = toggleOther(removed, traces[4])
    expect(hidden.others).toEqual([])
    expect(numbers(toggleOther(hidden, traces[4]))).toEqual([[1, 'input'], [2, 'extra'], [3, 'load'], [4, 'aux']])
    expect(toggleOther(toggleOther(setup, traces[4]), traces[4]).others).toEqual(['extra'])
  })

  it('subtracts channels of one unit, and drops the difference with its channel', () => {
    const free = removeChannel(setup, 4)
    expect(differences(free.channels, 4).map(channel => [channel.trace, channel.label])).toEqual([
      ['diff:1-3', 'Channel 1 − Channel 3'], ['diff:3-1', 'Channel 3 − Channel 1'],
    ])
    const drop = setChannel(free, differences(free.channels, 4)[0])
    expect(Array.from(shownSignals(drop, record).find(signal => signal.number === 4)!.values)).toEqual([0, 1, 0.5])
    expect(Array.from(shownSignals(toggleChannel(drop, 1), record).find(signal => signal.number === 4)!.values)).toEqual([0, 1, 0.5])
    expect(numbers(removeChannel(drop, 1))).toEqual([[2, 'supply'], [3, 'load']])
    expect(numbers(setChannel(drop, channelOf(traces[1], 1)))).toHaveLength(3)
  })

  it('takes the magnitude of a difference in a sweep, not the difference of magnitudes', () => {
    const [first, second, third] = [traces[0], traces[2], traces[3]].map((trace, index) => channelOf(trace, ([1, 2, 3] as const)[index]))
    const sweep = (real: number[], imaginary: number[]) => scopeRecord({ x: Float64Array.of(1, 2), values: Float32Array.from(real), imaginary: Float32Array.from(imaginary) }, 1)
    const records: Record<string, SampledRecord> = { input: sweep([1, 3], [0, 0]), load: sweep([-1, 0], [0, 4]), aux: { x: [1, 2], values: [1, 1] } }
    const difference = (trace: string) => shownSignals({ channels: [first, second, third, { ...first, number: 4, trace }], settings: {}, others: [] }, { x: [], traces: [], axis: 'Hz', recordOf: id => records[id] })
      .filter(signal => signal.number === 4).map(signal => Array.from(signal.values))
    expect(difference('diff:1-2')).toEqual([[2, 5]])
    expect(difference('diff:1-3')).toEqual([])
    const canSubtract = ({ trace }: FieldChannel) => !!records[trace]?.parts
    expect(differences([first, second, third], 4, canSubtract).map(channel => channel.trace)).toEqual(['diff:1-2', 'diff:2-1'])
    expect(withoutBrokenDifferences([first, second, third, { ...first, number: 4, trace: 'diff:1-3' }], canSubtract)).toHaveLength(3)
  })

  it('limits the bandwidth of the values it shows, also on an axis in ms', () => {
    const wave = Array.from({ length: 4001 }, (_, index) => Math.sin(2 * Math.PI * index / 100))
    const limited = (axis: string, step: number) => shownSignals(changeSettings(initialSetup([{ name: 'a', unit: 'V', values: wave }], ['a']), 'a', { bandwidthHz: 1e6 }),
      { x: wave.map((_, index) => index * step), traces: [{ name: 'a', unit: 'V', values: wave }], axis })[0].values
    const highest = (values: ArrayLike<number>) => Math.max(...Array.from(values).slice(-200))
    expect(highest(limited('s', 1e-8))).toBeCloseTo(Math.SQRT1_2, 2)
    expect(highest(limited('ms', 1e-5))).toBeCloseTo(Math.SQRT1_2, 2)
  })

  it('forgets the scale when a channel gets another source', () => {
    const scaled = changeSettings(setup, 'input', { perDivision: 1 })
    expect(shownSignals(scaled, record)[0].settings.perDivision).toBe(1)
    expect(shownSignals(setChannel(scaled, channelOf(traces[4], 1)), record)[0].settings.perDivision).toBeNull()
  })
})

describe('lanes', () => {
  it('has one lane per unit, volts first', () => {
    const lanes = groupLanes(shownSignals({ ...setup, channels: [setup.channels[1], setup.channels[0], setup.channels[2]] }, record))
    expect(lanes.map(lane => [lane.unit, lane.signals.map(signal => signal.name)])).toEqual([['V', ['input', 'load', 'extra']], ['A', ['supply']]])
  })

  it('gives a channel with its own scale its own lane', () => {
    const lanes = groupLanes(shownSignals(changeSettings(setup, 'load', { perDivision: 0.5 }), record))
    expect(lanes.map(lane => lane.signals.map(signal => signal.name))).toEqual([['input', 'aux', 'extra'], ['load'], ['supply']])
  })

  it('fits the scale to what is shown, or to four divisions', () => {
    const [bottom, top] = laneRange(AUTOMATIC, [1, 2])
    expect(bottom).toBeCloseTo(0.92, 12)
    expect(top).toBeCloseTo(2.08, 12)
    expect(laneRange({ ...AUTOMATIC, perDivision: 0.5 }, [4.8, 5.1])).toEqual([4, 6])
    expect(laneRange({ ...AUTOMATIC, perDivision: 0.5, offset: 3 }, [4.8, 5.1])).toEqual([2, 4])
    const centred = laneRange({ ...AUTOMATIC, offset: 3 }, [4, 5])
    expect((centred[0] + centred[1]) / 2).toBeCloseTo(3, 12)
    expect(centred[1]).toBeGreaterThan(5)
    const flat = laneRange(AUTOMATIC, [0, 0])
    expect(flat[1]).toBeGreaterThan(flat[0])
  })
})

describe('the first traces beside a board', () => {
  const trace = (name: string, unit: string): ScopeTrace => ({ name, unit, values: [] })
  const traces = [trace('input', 'V'), trace('decoupler', 'V'), trace('load', 'V'), trace('supply-current', 'A')]
  it('have every unit among them and keep their order', () => {
    expect(firstOfEachUnit(traces, traces.map(item => item.name), 3)).toEqual(['input', 'decoupler', 'supply-current'])
    expect(firstOfEachUnit(traces, ['load', 'input'], 3)).toEqual(['load', 'input'])
  })
  it('stay beside the pads only in units that no pad shows', () => {
    const first = initialSetup(traces, traces.map(item => item.name)).channels
    const pad = (unit: string) => ({ ...first[0], unit })
    expect(tracesOfOtherUnits(first, [pad('V')])).toEqual(['supply-current'])
    expect(tracesOfOtherUnits(first, [pad('V'), pad('A')])).toEqual([])
  })
  it('are recognised in the full record of a pad', () => {
    const full = { x: [0, 1, 2, 3], values: [0, 1, 1.5, 3] }
    expect(isSameSignal({ x: [0, 2, 3], values: [0, 1.5, 3] }, full)).toBe(true)
    expect(isSameSignal({ x: [0, 2, 3], values: [0, -1.5, -3] }, full)).toBe(false)
    expect(isSameSignal({ x: [], values: [] }, full)).toBe(false)
  })
})
