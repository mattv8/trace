import type { FieldChannel } from './fieldApi'
import { withoutNoise, type ScopeTrace } from './labScope'
import { limitBandwidth, valueAt, valueRange, type ScopeWindow, type Series } from './scopeMath'
import { channelFor, putChannel } from './useFieldView'

export type ChannelNumber = FieldChannel['number']
export type SignalShape = 'circle' | 'square' | 'triangle' | 'diamond'
export type ChannelSettings = {
  /** Null: automatic. */
  perDivision: number | null
  /** The value in the middle of the lane. Null: automatic. */
  offset: number | null
  bandwidthHz: number | null
}
/** Channels 1 to 4, and the names of further traces that are shown without a number. */
export type ScopeSetup = {
  channels: FieldChannel[]
  /** By trace, so that a channel with another source starts with an automatic scale. */
  settings: Record<string, ChannelSettings>
  others: string[]
}
export type SampledRecord = {
  x: Series
  values: Series
  /** Only in a sweep, where `values` holds the magnitudes. */
  parts?: { real: Series; imaginary: Series }
}
/** A signal on the screen. `id` is the trace of the channel, or the name of a further trace. */
export type ScopeSignal = {
  id: string
  name: string
  unit: string
  number: ChannelNumber | null
  color: string
  shape?: SignalShape
  letter?: string
  settings: ChannelSettings
  x: Series
  values: Series
}
export type Lane = { key: string; unit: string; signals: ScopeSignal[]; settings: ChannelSettings }

/** The value under a cursor. */
export function signalValue(signal: ScopeSignal, at: number): number | null {
  const value = valueAt(signal.x, signal.values, at)
  if (value === null) return null
  const [low, high] = valueRange(signal.values)
  return withoutNoise(value, Math.max(Math.abs(low), Math.abs(high)))
}

export const CHANNEL_NUMBERS: ChannelNumber[] = [1, 2, 3, 4]
export const AUTOMATIC: ChannelSettings = { perDivision: null, offset: null, bandwidthHz: null }
const VERTICAL_DIVISIONS = 4
const LANE_MARGIN = 0.08
const UNIT_ORDER = ['V', 'A', 'mA', 'W', 'mW']

export function channelOf({ name, unit }: ScopeTrace, number: ChannelNumber): FieldChannel {
  return { number, trace: name, label: name, unit, shown: true }
}

export function initialSetup(traces: ScopeTrace[], shown: string[]): ScopeSetup {
  const channels = shown.slice(0, CHANNEL_NUMBERS.length).map((name, index) => channelOf(traces.find(trace => trace.name === name)!, CHANNEL_NUMBERS[index]))
  return { channels, settings: {}, others: shown.slice(CHANNEL_NUMBERS.length) }
}

/** The first traces with every unit among them, so that no lane is added when the pads take their place. */
export function firstOfEachUnit(traces: ScopeTrace[], names: string[], most: number): string[] {
  const unitOf = (name: string) => traces.find(trace => trace.name === name)?.unit
  const isFirst = (name: string) => names.find(other => unitOf(other) === unitOf(name)) === name
  const chosen = new Set([...names.filter(isFirst), ...names.filter(name => !isFirst(name))].slice(0, most))
  return names.filter(name => chosen.has(name))
}

/** The report's first traces in units that no pad shows: they stay, so that their lane does not vanish when the pads arrive. */
export function tracesOfOtherUnits(first: FieldChannel[], pads: FieldChannel[]): string[] {
  return first.filter(({ unit }) => !pads.some(channel => channel.unit === unit)).map(({ trace }) => trace)
}

export function freeNumber(channels: FieldChannel[]): ChannelNumber | undefined {
  return CHANNEL_NUMBERS.find(number => !channels.some(channel => channel.number === number))
}

/** The numbers of "diff:2-1", which is channel 2 minus channel 1. */
export function differenceOf(trace: string): [ChannelNumber, ChannelNumber] | null {
  const match = /^diff:([1-4])-([1-4])$/.exec(trace)
  return match && [Number(match[1]) as ChannelNumber, Number(match[2]) as ChannelNumber]
}

/** The differences that two channels of one unit offer, as channels with this number. A sweep leaves out those with magnitudes only. */
export function differences(channels: FieldChannel[], number: ChannelNumber, canSubtract: (channel: FieldChannel) => boolean = () => true): FieldChannel[] {
  const plain = channels.filter(channel => channel.number !== number && !differenceOf(channel.trace) && canSubtract(channel))
  return plain.flatMap(first => plain.filter(second => second.number !== first.number && second.unit === first.unit)
    .map(second => channelFor(number, `diff:${first.number}-${second.number}`, [], channels)))
}

/** A difference goes when one of its channels is gone, is a difference itself, has another unit or cannot be subtracted. */
export function withoutBrokenDifferences(channels: FieldChannel[], canSubtract: (channel: FieldChannel) => boolean = () => true): FieldChannel[] {
  return channels.filter(channel => {
    const pair = differenceOf(channel.trace)?.map(number => channels.find(item => item.number === number))
    return !pair || pair.every(item => item && !differenceOf(item.trace) && item.unit === channel.unit && canSubtract(item))
  })
}

export function setChannel(setup: ScopeSetup, channel: FieldChannel): ScopeSetup {
  return { ...setup, channels: withoutBrokenDifferences(putChannel(setup.channels, channel)), others: setup.others.filter(name => name !== channel.trace) }
}

export function removeChannel(setup: ScopeSetup, number: ChannelNumber): ScopeSetup {
  return { ...setup, channels: withoutBrokenDifferences(setup.channels.filter(channel => channel.number !== number)) }
}

export function toggleChannel(setup: ScopeSetup, number: ChannelNumber): ScopeSetup {
  return { ...setup, channels: setup.channels.map(channel => channel.number === number ? { ...channel, shown: !channel.shown } : channel) }
}

export function changeSettings(setup: ScopeSetup, trace: string, change: Partial<ChannelSettings>): ScopeSetup {
  return { ...setup, settings: { ...setup.settings, [trace]: { ...AUTOMATIC, ...setup.settings[trace], ...change } } }
}

/** Shows or hides a further trace without a number. */
export function toggleUnnumbered(setup: ScopeSetup, name: string): ScopeSetup {
  return { ...setup, others: setup.others.includes(name) ? setup.others.filter(other => other !== name) : [...setup.others, name] }
}

/** A further trace becomes a channel while a number is free. */
export function toggleOther(setup: ScopeSetup, trace: ScopeTrace): ScopeSetup {
  if (setup.others.includes(trace.name)) return toggleUnnumbered(setup, trace.name)
  const number = freeNumber(setup.channels)
  return number ? setChannel(setup, channelOf(trace, number)) : toggleUnnumbered(setup, trace.name)
}

export const channelColor = (number: number) => `var(--scope-${number})`

/** Further traces keep their look while channels come and go. */
export function otherStyle(traces: ScopeTrace[], name: string): { color: string; shape: SignalShape; letter?: string } {
  const index = traces.findIndex(trace => trace.name === name)
  const color = channelColor(5 + index % 4)
  if (index >= 16) {
    const letters = 'CDEFHKLNPRTUXY'
    const group = Math.floor((index - 16) / 4)
    return { color, shape: Math.floor(group / letters.length) % 2 ? 'square' : 'circle', letter: letters[group % letters.length] }
  }
  const shapes: SignalShape[] = ['circle', 'square', 'triangle', 'diamond']
  return { color, shape: shapes[(index + Math.floor(index / 4)) % 4] }
}

function hasSameAxis(a: Series, b: Series): boolean {
  if (a === b) return true
  if (a.length !== b.length) return false
  for (let index = 0; index < a.length; index++) if (a[index] !== b[index]) return false
  return true
}

/** On the axis with more samples. The other record is read along its drawn line. */
function subtract(first: SampledRecord, second: SampledRecord): SampledRecord {
  const { x } = first.x.length >= second.x.length ? first : second
  const on = (record: SampledRecord, values: Series) => hasSameAxis(record.x, x) ? values : Float64Array.from(x, at => valueAt(record.x, values, at) ?? NaN)
  const minus = (a: Series, b: Series) => {
    const [from, taken] = [on(first, a), on(second, b)]
    return Float64Array.from(x, (_, index) => from[index] - taken[index])
  }
  const values = first.parts && second.parts
    ? magnitudes(minus(first.parts.real, second.parts.real), minus(first.parts.imaginary, second.parts.imaginary))
    : minus(first.values, second.values)
  const isKnown = (_: number, index: number) => Number.isFinite(values[index])
  return { x: Float64Array.from(x).filter(isKnown), values: values.filter(isKnown) }
}

export function magnitudes(real: Series, imaginary: Series): Float64Array {
  return Float64Array.from(real, (value, index) => Math.hypot(value, imaginary[index]))
}

const SAME_SHARE = 1e-3

/** Whether the coarse record holds the same signal as the full one, at each of its own samples. */
export function isSameSignal(coarse: SampledRecord, full: SampledRecord): boolean {
  const largest = Array.from(coarse.values).reduce((most, value) => Math.max(most, Math.abs(value)), 0)
  return coarse.x.length > 0 && Array.from(coarse.x).every((at, index) => {
    const value = valueAt(full.x, full.values, at)
    return value !== null && Math.abs(value - coarse.values[index]) <= largest * SAME_SHARE
  })
}

type SignalSources = {
  x: Series
  traces: ScopeTrace[]
  axis: string
  /** The samples of a channel's trace, or null while there are none. Without it a trace is the name of one in the report. */
  recordOf?: (trace: string) => SampledRecord | null
}

/** The shown signals with their final values: limited in bandwidth, or the difference of two channels. */
export function shownSignals(setup: ScopeSetup, { x, traces, axis, recordOf }: SignalSources): ScopeSignal[] {
  const inReport = (name: string): SampledRecord | null => {
    const values = traces.find(item => item.name === name)?.values
    return values ? { x, values } : null
  }
  const known = new Map<ChannelNumber, SampledRecord | null>()
  const finalRecord = (number: ChannelNumber): SampledRecord | null => {
    if (!known.has(number)) known.set(number, limited(number))
    return known.get(number)!
  }
  const limited = (number: ChannelNumber): SampledRecord | null => {
    const channel = setup.channels.find(item => item.number === number)
    const source = channel ? sourceOf(channel) : null
    const bandwidth = channel && setup.settings[channel.trace]?.bandwidthHz
    return source && bandwidth ? { x: source.x, values: limitBandwidth(source.x, source.values, axis === 'ms' ? bandwidth / 1000 : bandwidth) } : source
  }
  const sourceOf = ({ trace }: FieldChannel): SampledRecord | null => {
    const pair = differenceOf(trace)
    if (!pair) return (recordOf ?? inReport)(trace)
    const [first, second] = pair.map(finalRecord)
    if (!first || !second) return null
    // The difference of two magnitudes says nothing in a sweep.
    return axis === 'Hz' && !(first.parts && second.parts) ? null : subtract(first, second)
  }
  const channels = setup.channels.filter(channel => channel.shown).flatMap(({ number, trace, label, unit }): ScopeSignal[] => {
    const record = finalRecord(number)
    return record?.x.length ? [{ id: trace, name: label, unit, number, color: channelColor(number), settings: setup.settings[trace] ?? AUTOMATIC, ...record }] : []
  })
  const others = traces.filter(trace => setup.others.includes(trace.name)).map(({ name, unit, values }): ScopeSignal => {
    const style = otherStyle(traces, name)
    return { id: name, name, unit, number: null, ...style, settings: AUTOMATIC, x, values }
  })
  return [...channels, ...others]
}

/** One lane per unit, volts above amperes, also for a channel that still waits for its samples. A channel with its own scale or offset gets its own lane, so every label is true. */
export function groupLanes(signals: ScopeSignal[], waitingUnits: string[] = []): Lane[] {
  const lanes: Lane[] = []
  for (const signal of signals) {
    const isOwn = signal.settings.perDivision !== null || signal.settings.offset !== null
    const shared = isOwn ? undefined : lanes.find(lane => lane.key === signal.unit)
    if (shared) shared.signals.push(signal)
    else lanes.push({ key: isOwn ? `${signal.unit} ${signal.number}` : signal.unit, unit: signal.unit, signals: [signal], settings: isOwn ? signal.settings : AUTOMATIC })
  }
  for (const unit of waitingUnits) if (!lanes.some(lane => lane.unit === unit)) lanes.push({ key: unit, unit, signals: [], settings: AUTOMATIC })
  const rank = ({ unit }: Lane) => (UNIT_ORDER.indexOf(unit) + UNIT_ORDER.length + 1) % (UNIT_ORDER.length + 1)
  return lanes.sort((a, b) => rank(a) - rank(b))
}

/** The values at the bottom and top of a lane, from the lowest and highest value it shows. */
export function laneRange({ perDivision, offset }: ChannelSettings, [low, high]: ScopeWindow): ScopeWindow {
  if (perDivision !== null) {
    const middle = offset ?? Math.round((low + high) / 2 / perDivision) * perDivision
    return [middle - perDivision * VERTICAL_DIVISIONS / 2, middle + perDivision * VERTICAL_DIVISIONS / 2]
  }
  const half = offset === null ? (high - low) / 2 : Math.max(Math.abs(high - offset), Math.abs(low - offset))
  const middle = offset ?? (low + high) / 2
  const reach = (half || Math.abs(middle) / 10 || 1) * (1 + 2 * LANE_MARGIN)
  return [middle - reach, middle + reach]
}
