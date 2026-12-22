import { ApiError } from './api'
import { UnexpectedResponse } from './labFirmwareGuard'
import type { PinDrive, PinPull, PinTraceView, ResetScope } from './labFirmware'

// Lane geometry in SVG units. The chart uses the same width rules as LabScope.
export const PIN_LANE_HEIGHT = 36
const PIN_LANE_GAP = 12
export const PIN_TOP = 20
const PIN_AXIS_HEIGHT = 35
// Vertical offset of each drive inside a lane: high near the top, low near the bottom.
export const PIN_LEVEL: Record<'high' | 'low' | 'hiz', number> = { high: 4, low: 32, hiz: 18 }

export const DRIVE_WORDS: Record<PinDrive, string> = { high: 'High', low: 'Low', hiz: 'High impedance', unknown: 'Unknown' }
export const PULL_WORDS: Record<PinPull, string> = { none: 'None', up: 'Up', down: 'Down', unknown: 'Unknown' }
export const TIMED_BY_WORDS: Record<'peripheral' | 'cpu', string> = { peripheral: 'Peripheral', cpu: 'CPU' }
export const INJECTED_BY_WORDS: Record<'firmware' | 'circuit' | 'test', string> = { firmware: 'Firmware', circuit: 'Circuit', test: 'Test' }
const RESET_SCOPE_WORDS: Record<Exclude<ResetScope, `mask-${string}`>, string> = {
  'power-on': 'Power-on', digital: 'Digital', 'pro-cpu': 'PRO CPU', 'app-cpu': 'APP CPU', cpus: 'Both CPUs',
}

// Identifies one reset in the chart and the table; the scope keeps resets at one time apart.
export function resetKey(reset: PinTraceView['resets'][number]): string {
  return `${reset.t_ns}|${reset.cause}|${reset.scope}|${reset.injected_by}`
}

// A named scope in words; any other reset mask is shown as its hex value.
export function resetScopeWord(scope: ResetScope): string {
  if (scope.startsWith('mask-')) return `Mask 0x${scope.slice('mask-'.length).toUpperCase()}`
  return RESET_SCOPE_WORDS[scope as Exclude<ResetScope, `mask-${string}`>]
}

export type PinInterval = {
  gpio: number
  startNs: number
  endNs: number
  drive: PinDrive
  pull: PinPull
  // The event that started this state; null for the state at power-on.
  source: string | null
  timedBy: 'peripheral' | 'cpu' | null
}

export type DriveRun = { startNs: number; endNs: number; drive: PinDrive }

type PinState = Omit<PinInterval, 'gpio' | 'endNs'>

// The state that began at state.startNs, closed at endNs but never past the end of the run.
// Returns null for a zero-length state.
function closedInterval({ gpio, state, endNs, durationNs }: { gpio: number; state: PinState; endNs: number; durationNs: number }): PinInterval | null {
  const end = Math.min(endNs, durationNs)
  if (end <= state.startNs) return null
  return { gpio, startNs: state.startNs, endNs: end, drive: state.drive, pull: state.pull, source: state.source, timedBy: state.timedBy }
}

// Every state of every pin, from power-on to the end of the run. Reset rules are not re-derived:
// the trace already carries the events a reset causes. Zero-length states are dropped; equal
// neighbours stay separate because their source or timing may differ.
export function pinIntervals(trace: PinTraceView): PinInterval[] {
  const intervals: PinInterval[] = []
  const add = (interval: PinInterval | null) => { if (interval) intervals.push(interval) }
  for (const gpio of trace.pins) {
    const initial = trace.initial[String(gpio)] ?? { drive: 'unknown', pull: 'unknown' }
    let state: PinState = { startNs: 0, drive: initial.drive, pull: initial.pull, source: null, timedBy: null }
    for (const event of trace.events) {
      if (event.gpio !== gpio) continue
      add(closedInterval({ gpio, state, endNs: event.t_ns, durationNs: trace.duration_ns }))
      state = { startNs: event.t_ns, drive: event.drive, pull: event.pull, source: event.source, timedBy: event.timed_by }
    }
    add(closedInterval({ gpio, state, endNs: trace.duration_ns, durationNs: trace.duration_ns }))
  }
  return intervals
}

// Adjacent states with the same drive, for drawing one segment. The table keeps every row.
export function driveRuns(intervals: PinInterval[], gpio: number): DriveRun[] {
  const runs: DriveRun[] = []
  for (const interval of intervals) {
    if (interval.gpio !== gpio) continue
    const last = runs[runs.length - 1]
    if (last && last.drive === interval.drive && last.endNs === interval.startNs) {
      runs[runs.length - 1] = { ...last, endNs: interval.endNs }
    } else {
      runs.push({ startNs: interval.startNs, endNs: interval.endNs, drive: interval.drive })
    }
  }
  return runs
}

export function auditSentence(gpio: number, trace: PinTraceView): string {
  const label = `GPIO${gpio}`
  const audit = trace.audits[String(gpio)]
  if (!audit) return `${label}: no register audit recorded.`
  const hasEvents = trace.events.some((event) => event.gpio === gpio)
  if (!hasEvents && audit.register_writes === 0) return `${label}: untouched (no events, 0 configuring register writes).`
  const writes = audit.register_writes === 1 ? 'write' : 'writes'
  return `${label}: ${audit.register_writes} configuring register ${writes}.`
}

// What a failed pin-trace request means. 404: the file is gone. 422: the server cannot read the file,
// so retrying will not help. Anything else may succeed on a retry.
export type TraceFailure =
  | { status: 'missing' }
  | { status: 'unreadable'; message: string }
  | { status: 'error'; message: string }

export function traceFailure(error: unknown): TraceFailure {
  if (error instanceof ApiError && error.status === 404) return { status: 'missing' }
  if (error instanceof ApiError && error.status === 422) return { status: 'unreadable', message: error.message }
  // Retrying returns the same contents, so this is terminal too.
  if (error instanceof UnexpectedResponse) return { status: 'unreadable', message: 'This version of the app does not recognize its contents.' }
  return { status: 'error', message: error instanceof Error ? error.message : 'Request failed' }
}

export function pinsLabel(pins: number[]): string {
  const names = pins.map((gpio) => `GPIO${gpio}`)
  if (names.length <= 1) return names.join('')
  return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`
}

export function pinLaneTop(index: number): number {
  return PIN_TOP + index * (PIN_LANE_HEIGHT + PIN_LANE_GAP)
}

export function pinChartHeight(laneCount: number): number {
  if (laneCount === 0) return PIN_TOP + PIN_AXIS_HEIGHT
  return pinLaneTop(laneCount - 1) + PIN_LANE_HEIGHT + PIN_AXIS_HEIGHT
}
