import { expect, test } from 'vitest'
import { axisEnd, lastEventTime, pressBlock, serialView } from './labRunView'
import { newSession } from './liveSession'

test('chooses the axis end and last observed event', () => {
  const events = [{ at_ns: 2_000_000_000 }, { at_ns: 500 }]
  expect(lastEventTime([])).toBe(0)
  expect(lastEventTime(events)).toBe(2_000_000_000)
  expect(axisEnd({ kind: 'live', scenario: { end_ns: 9 } }, [])).toBe(1_000_000_000)
  expect(axisEnd({ kind: 'live', scenario: { end_ns: 9 } }, events)).toBe(2_000_000_000)
  for (const kind of ['qualification', 'experiment', 'start']) expect(axisEnd({ kind, scenario: { end_ns: 9 } }, events)).toBe(9)
})

test('press block reasons have the required precedence', () => {
  const base = { canWrite: true, current: true, phase: 'on' as const, injectable: [2], gpio: 2 }
  for (const [change, message] of [
    [{ canWrite: false, current: false }, 'Only owners and editors can press buttons.'],
    [{ current: false, phase: 'off' as const }, 'The design changed. Power off and on again to press buttons.'],
    [{ phase: 'waiting' as const, gpio: null }, 'The device is not on yet.'],
    [{ gpio: null }, "Can't be pressed now: the firmware isn't reading this pin."],
    [{ gpio: 3 }, "Can't be pressed now: the firmware isn't reading GPIO3."],
    [{}, ''],
  ] as const) expect(pressBlock({ ...base, ...change })).toBe(message)
})

test('chooses live, stored and loading serial output without losing buffered pieces', () => {
  const session = { ...newSession({ id: 'r', ref: 'U1', revision: 'v' }), phase: 'on' as const, pieces: [new Uint8Array([65])] }
  const input = { session, serial: null, status: 'running', loading: false }
  expect(serialView(input)).toMatchObject({ pieces: session.pieces, live: true, caption: 'As the firmware prints it', note: 'Nothing printed yet.' })
  expect(serialView({ ...input, session: { ...session, serialTruncated: true } }).note).toBe('Only the first 256 KiB are kept.')
  expect(serialView({ ...input, session: { ...session, phase: 'off' }, loading: true })).toEqual({ pieces: session.pieces, live: false, caption: 'Complete text, not on the time axis', note: '' })
  expect(serialView({ ...input, session: null, loading: true })).toMatchObject({ text: '', note: '' })
  for (const status of ['queued', 'running']) expect(serialView({ ...input, session: null, status }).note).toBe('Serial output appears when the run has finished.')
  expect(serialView({ ...input, session: null, status: 'pass' }).note).toContain('No serial output stored.')
  expect(serialView({ ...input, session: null, serial: { text: 'é', bytes: 4096, truncated: true } })).toEqual({ text: 'é', live: false, caption: 'First part of the text, not on the time axis', note: 'Showing the first 0 KiB of 4 KiB.' })
  expect(serialView({ ...input, session: null, serial: { text: 'ok', bytes: 2, truncated: false } })).toEqual({ text: 'ok', live: false, caption: 'Complete text, not on the time axis', note: '' })
})
