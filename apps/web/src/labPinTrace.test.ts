import { describe, expect, it } from 'vitest'
import { ApiError } from './api'
import { UnexpectedResponse } from './labFirmwareGuard'
import type { PinDrive, PinTraceView } from './labFirmware'
import { PULL_WORDS, auditSentence, driveRuns, pinIntervals, pinsLabel, resetKey, resetScopeWord, traceFailure } from './labPinTrace'

describe('reset keys', () => {
  it('keeps two resets at one time apart when only their scope differs', () => {
    const reset = { t_ns: 5, cause: 'SW', scope: 'power-on' as const, injected_by: 'test' as const }
    expect(resetKey(reset)).not.toBe(resetKey({ ...reset, scope: 'digital' }))
    expect(resetKey(reset)).toBe(resetKey({ ...reset }))
  })
})

describe('reset scope words', () => {
  it('names each scope in words and shows any other mask in hex', () => {
    expect(resetScopeWord('power-on')).toBe('Power-on')
    expect(resetScopeWord('digital')).toBe('Digital')
    expect(resetScopeWord('pro-cpu')).toBe('PRO CPU')
    expect(resetScopeWord('app-cpu')).toBe('APP CPU')
    expect(resetScopeWord('cpus')).toBe('Both CPUs')
    expect(resetScopeWord('mask-a0')).toBe('Mask 0xA0')
  })
})

type EventInput = { t: number; gpio?: number; drive: PinDrive; source?: string; timedBy?: 'peripheral' | 'cpu' }

function trace(overrides: Partial<PinTraceView> = {}): PinTraceView {
  return {
    sha256: 'a'.repeat(64),
    schema: 'trace.pin-trace/1',
    time_base: 'virtual_ns',
    duration_ns: 1000,
    pins: [25],
    initial: { '25': { drive: 'hiz', pull: 'none' } },
    events: [],
    resets: [],
    audits: {},
    limitations: [],
    ...overrides,
  }
}

function events(inputs: EventInput[]): PinTraceView['events'] {
  return inputs.map(({ t, gpio = 25, drive, source = 'rmt_ch0', timedBy = 'peripheral' }) => ({
    t_ns: t, gpio, drive, pull: 'none', source, timed_by: timedBy,
  }))
}

describe('pin intervals', () => {
  it('draws only the initial state across the whole run when nothing changes', () => {
    const intervals = pinIntervals(trace())
    expect(intervals).toEqual([{ gpio: 25, startNs: 0, endNs: 1000, drive: 'hiz', pull: 'none', source: null, timedBy: null }])
  })

  it('closes the initial state at an event and the event state at the next one', () => {
    const intervals = pinIntervals(trace({ events: events([{ t: 100, drive: 'high' }, { t: 300, drive: 'low' }]) }))
    expect(intervals.map(item => [item.startNs, item.endNs, item.drive, item.source])).toEqual([
      [0, 100, 'hiz', null],
      [100, 300, 'high', 'rmt_ch0'],
      [300, 1000, 'low', 'rmt_ch0'],
    ])
  })

  it('keeps consecutive equal states as separate rows, since source or timing may differ', () => {
    const intervals = pinIntervals(trace({ events: events([
      { t: 100, drive: 'high', source: 'rmt_ch0' },
      { t: 200, drive: 'high', source: 'gpio', timedBy: 'cpu' },
    ]) }))
    expect(intervals.map(item => [item.startNs, item.endNs, item.drive, item.source, item.timedBy])).toEqual([
      [0, 100, 'hiz', null, null],
      [100, 200, 'high', 'rmt_ch0', 'peripheral'],
      [200, 1000, 'high', 'gpio', 'cpu'],
    ])
  })

  it('does not draw a zero-length row for an event at the end of the run', () => {
    const intervals = pinIntervals(trace({ events: events([{ t: 1000, drive: 'high' }]) }))
    expect(intervals.map(item => [item.startNs, item.endNs])).toEqual([[0, 1000]])
  })

  it('drops zero-length rows when two events share a time', () => {
    const intervals = pinIntervals(trace({ events: events([{ t: 500, drive: 'high' }, { t: 500, drive: 'low' }]) }))
    expect(intervals.map(item => [item.startNs, item.endNs, item.drive])).toEqual([
      [0, 500, 'hiz'],
      [500, 1000, 'low'],
    ])
  })

  it('keeps each pin separate and in pin order', () => {
    const intervals = pinIntervals(trace({
      pins: [25, 26],
      initial: { '25': { drive: 'low', pull: 'none' }, '26': { drive: 'hiz', pull: 'none' } },
      events: events([{ t: 400, gpio: 26, drive: 'high' }]),
    }))
    expect(intervals.map(item => [item.gpio, item.startNs, item.endNs])).toEqual([
      [25, 0, 1000],
      [26, 0, 400],
      [26, 400, 1000],
    ])
  })

  it('handles ten thousand events and merges equal drive states for drawing', () => {
    const inputs: EventInput[] = []
    const pattern: PinDrive[] = ['high', 'high', 'low', 'low']
    for (let index = 1; index <= 10000; index++) {
      inputs.push({ t: index * 100, drive: pattern[(index - 1) % pattern.length] })
    }
    const result = trace({ duration_ns: 2_000_000, events: events(inputs) })
    const intervals = pinIntervals(result)
    expect(intervals).toHaveLength(10001)
    expect(driveRuns(intervals, 25)).toHaveLength(5001)
  })
})

describe('drive runs', () => {
  it('merges adjacent intervals with the same drive state', () => {
    const intervals = pinIntervals(trace({ events: events([
      { t: 100, drive: 'high' }, { t: 200, drive: 'high' }, { t: 300, drive: 'low' },
    ]) }))
    expect(driveRuns(intervals, 25).map(run => [run.startNs, run.endNs, run.drive])).toEqual([
      [0, 100, 'hiz'],
      [100, 300, 'high'],
      [300, 1000, 'low'],
    ])
  })
})

describe('pin trace failures (S6)', () => {
  const apiError = (status: number, message: string) => new ApiError(status, message)

  it('reports a missing file as missing', () => {
    expect(traceFailure(apiError(404, 'Not found'))).toEqual({ status: 'missing' })
  })

  it('reports a file the server cannot read as terminal, with no retry', () => {
    expect(traceFailure(apiError(422, 'pin trace is larger than 8 MiB'))).toEqual({ status: 'unreadable', message: 'pin trace is larger than 8 MiB' })
  })

  it('reports contents this version does not recognize as terminal, with no retry (R2-O3)', () => {
    expect(traceFailure(new UnexpectedResponse('Unexpected pin trace response.')))
      .toEqual({ status: 'unreadable', message: 'This version of the app does not recognize its contents.' })
  })

  it('reports any other failure as retryable', () => {
    expect(traceFailure(apiError(503, 'unavailable'))).toEqual({ status: 'error', message: 'unavailable' })
    expect(traceFailure(new Error('Unexpected pin trace response.'))).toEqual({ status: 'error', message: 'Unexpected pin trace response.' })
  })
})

describe('pin audits and labels', () => {
  it('says a pin is untouched only when it has no events and no configuring writes', () => {
    expect(auditSentence(26, trace({ pins: [26], audits: { '26': { register_writes: 0 } } })))
      .toBe('GPIO26: untouched (no events, 0 configuring register writes).')
  })

  it('reports configuring writes when a pin has events', () => {
    expect(auditSentence(25, trace({ events: events([{ t: 1, drive: 'high' }]), audits: { '25': { register_writes: 3 } } })))
      .toBe('GPIO25: 3 configuring register writes.')
  })

  it('uses the singular for one configuring write', () => {
    expect(auditSentence(25, trace({ events: events([{ t: 1, drive: 'high' }]), audits: { '25': { register_writes: 1 } } })))
      .toBe('GPIO25: 1 configuring register write.')
  })

  it('says when no audit was recorded for a pin', () => {
    expect(auditSentence(27, trace({ pins: [27] }))).toBe('GPIO27: no register audit recorded.')
  })

  it('lists pins in order with a final "and"', () => {
    expect(pinsLabel([25, 26, 27, 32])).toBe('GPIO25, GPIO26, GPIO27 and GPIO32')
    expect(pinsLabel([25])).toBe('GPIO25')
  })
})

describe('unknown pull', () => {
  it('is shown as Unknown in the table and never as None', () => {
    expect(PULL_WORDS.unknown).toBe('Unknown')
    const [interval] = pinIntervals(trace({ initial: { '25': { drive: 'hiz', pull: 'unknown' } } }))
    expect(interval.pull).toBe('unknown')
  })

  it('gives a pin with no initial state an unknown pull', () => {
    const [interval] = pinIntervals(trace({ pins: [26], initial: {} }))
    expect(interval).toMatchObject({ gpio: 26, drive: 'unknown', pull: 'unknown' })
  })
})
