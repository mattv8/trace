import { expect, test } from 'vitest'
import { pressBlock, serialParts, serialView } from './labRunView'
import { serialPinNames } from './LabRunView.tsx'
import { foundSession, newSession } from './liveSession'
import { appendSerial, EMPTY_TAIL, LEAD_BYTES, SERIAL_PART_BYTES } from './serialTail'

test('serial text names a pin by its port only on port-named targets', () => {
  expect(serialPinNames('stm32f411ceu6', 5)).toEqual(['PA5'])
  expect(serialPinNames('esp32-c6-mini-1-n4', 5)).toEqual(['GPIO5', 'GPIO 5'])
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

const COMPLETE = 'Complete text, not on the time axis'
const tail = appendSerial(EMPTY_TAIL, 0, new Uint8Array([65]))
const run = (kind: 'start' | 'qualification', status: string) => ({ kind, status })

test('shows the text of a device that is on, and keeps it until the stored one is loaded', () => {
  const session = { ...newSession({ id: 'r', ref: 'U1', revision: 'v' }), phase: 'on' as const, serial: tail, serialBytes: 1 }
  const input = { session, serial: null, run: run('start', 'running'), loading: false, hasFailed: false }
  expect(serialView(input)).toEqual({ tail, live: true, caption: 'As the firmware prints it', note: '' })
  expect(serialView({ ...input, session: { ...session, serial: EMPTY_TAIL, serialBytes: 0 } }).note).toBe('Nothing printed yet.')
})

test.each([['loads', { loading: true, hasFailed: false }], ['could not be loaded', { loading: true, hasFailed: true }]])('does not call the text of a device that is off complete while the stored one %s', (_, state) => {
  const start = 3 * SERIAL_PART_BYTES - LEAD_BYTES
  const long = appendSerial({ blocks: [], next: start }, start, new Uint8Array(LEAD_BYTES + SERIAL_PART_BYTES).fill(65))
  const off = { ...newSession({ id: 'r', ref: 'U1', revision: 'v' }), phase: 'off' as const, serial: long, serialBytes: 4 * SERIAL_PART_BYTES }
  const input = { session: off, serial: null, run: run('start', 'unknown'), ...state }
  expect(serialView(input)).toEqual({ tail: long, live: false, caption: 'As the firmware prints it', note: 'Showing the last 256 KiB of 1.0 MiB.' })
  expect(serialView({ ...input, session: { ...off, serial: tail, serialBytes: 1 } })).toEqual({ tail, live: false, caption: 'As the firmware prints it', note: '' })
  expect(serialView({ ...input, serial: { tail, bytes: 1 }, loading: false, hasFailed: false }).caption).toBe(COMPLETE)
})

test('shows the last part of a text that grows', () => {
  const start = 3 * SERIAL_PART_BYTES - LEAD_BYTES
  const long = appendSerial({ blocks: [], next: start }, start, new Uint8Array(LEAD_BYTES + SERIAL_PART_BYTES).fill(65))
  expect(serialView({ session: null, serial: { tail: long, bytes: 4 * SERIAL_PART_BYTES }, run: run('start', 'running'), loading: false, hasFailed: false }))
    .toEqual({ tail: long, live: true, caption: 'As the firmware prints it', note: 'Showing the last 256 KiB of 1.0 MiB.' })
})

test('shows what evidence and old runs keep as before', () => {
  const input = { session: null, serial: null, run: run('qualification', 'pass'), loading: false, hasFailed: false }
  for (const status of ['queued', 'running']) expect(serialView({ ...input, run: run('qualification', status) }).note).toBe('Serial output appears when the run has finished.')
  expect(serialView(input).note).toContain('No serial output stored.')
  expect(serialView({ ...input, serial: { stored: { text: 'é', bytes: 4096, truncated: true } } })).toEqual({ text: 'é', live: false, caption: 'First part of the text, not on the time axis', note: 'Showing the first 0 KiB of 4 KiB.' })
  expect(serialView({ ...input, serial: { stored: { text: 'ok', bytes: 2, truncated: false } } })).toEqual({ text: 'ok', live: false, caption: COMPLETE, note: '' })
})

test('shows the text of a recording while it runs and all of it afterwards', () => {
  const input = { session: null, serial: { tail, bytes: 1 }, run: run('start', 'running'), loading: false, hasFailed: false }
  expect(serialView(input)).toEqual({ tail, live: true, caption: 'As the firmware prints it', note: '' })
  expect(serialView({ ...input, serial: null, run: run('start', 'queued') })).toMatchObject({ caption: 'As the firmware prints it', note: 'Nothing printed yet.' })
  expect(serialView({ ...input, run: run('start', 'unknown') })).toEqual({ tail, live: false, caption: COMPLETE, note: '' })
  const long = { tail, bytes: SERIAL_PART_BYTES + 1 }
  expect(serialParts(long, run('start', 'unknown'))).toBe(2)
  expect(serialParts(long, run('start', 'running'))).toBe(1)
  expect(serialParts({ stored: { text: '', bytes: 9 * SERIAL_PART_BYTES, truncated: true } }, run('qualification', 'pass'))).toBe(1)
})

test('claims nothing about a text of which nothing was heard', () => {
  const ids = { id: 'r', ref: 'U1', revision: 'v' }
  const input = { session: null, serial: null, run: run('start', 'running'), loading: true, hasFailed: false }
  const loading = { text: '', live: false, caption: 'Loading the record…', note: '', isLoading: true }
  for (const status of ['running', 'unknown']) expect(serialView({ ...input, run: run('start', status) })).toEqual(loading)
  expect(serialView({ ...input, session: foundSession(ids), loading: false })).toEqual(loading)
  expect(serialView({ ...input, session: newSession(ids), loading: false }).note).toBe('Nothing printed yet.')
  expect(serialView({ ...input, run: run('start', 'queued') }).note).toBe('Nothing printed yet.')
  expect(serialView({ ...input, run: run('qualification', 'queued') }).note).toBe('Serial output appears when the run has finished.')
  expect(serialView({ ...input, loading: false, hasFailed: true })).toEqual({ text: '', live: false, caption: 'The record could not be loaded.', note: '' })
  const off = { ...newSession(ids), phase: 'off' as const, serial: tail, serialBytes: 1 }
  expect(serialView({ ...input, session: off, loading: false, hasFailed: true })).toMatchObject({ tail })
  expect(serialView({ ...input, serial: { tail, bytes: 1 }, hasFailed: true })).toMatchObject({ tail, live: true })
})
