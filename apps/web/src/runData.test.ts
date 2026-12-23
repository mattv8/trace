import { expect, it } from 'vitest'
import type { FirmwareRun, FirmwareTrace } from './firmwareLive'
import { loadRun } from './runData'
import type { RunData } from './runData'

const run = (status = 'pass'): FirmwareRun => ({
  id: 'r', revision: 'rev', ref: 'U1', target: 'mcu', image: 'image',
  scenario: { id: 'scenario', end_ns: 1, inputs: [], feedback: [], pulls: {} },
  kind: 'start', origin: 'hosted', status, checks: [],
})
const event = (at_ns: number) => ({ at_ns, kind: 'gpio' })
const serial = { text: 'hello', bytes: 5, truncated: false }
function setup(overrides: Partial<Parameters<typeof loadRun>[0]> = {}) {
  const changes: RunData[] = []
  const pauses: number[] = []
  const options: Parameters<typeof loadRun>[0] = {
    id: 'r', canReadSerial: true, signal: new AbortController().signal,
    status: async () => run(), trace: async (_id, after) => ({ events: [], next: after, more: false }),
    serial: async () => serial, visible: () => true,
    onChange: data => changes.push(data), wait: async ms => { pauses.push(ms) }, ...overrides,
  }
  return { options, changes, pauses }
}

it('loads all pages and serial before reporting a finished run', async () => {
  const cursors: number[] = []
  const { options, changes } = setup({ trace: async (_id, after) => {
    cursors.push(after)
    return { events: [event(after)], next: after + 1, more: after < 2 }
  } })
  await loadRun(options)
  expect(cursors).toEqual([0, 1, 2])
  expect(changes).toEqual([{ run: run(), events: [event(0), event(1), event(2)], serial, complete: true }])
})

it('reports once per round and preserves unchanged event arrays', async () => {
  let round = 0
  const cursors: number[] = []
  const { options, changes, pauses } = setup({
    status: async () => run(++round <= 3 ? 'running' : 'pass'),
    trace: async (_id, after) => {
      cursors.push(after)
      return round === 1 ? { events: [event(1)], next: 1, more: false } : { events: [], next: after, more: false }
    },
  })
  await loadRun(options)
  expect(cursors).toEqual([0, 1, 1, 1])
  expect(pauses).toEqual([1000, 1000, 1000])
  expect(changes.map(data => data.complete)).toEqual([false, false, false, true])
  expect(changes[1].events).toBe(changes[0].events)
  expect(changes[3].serial).toEqual(serial)
})

it('does not request serial for error runs or without permission', async () => {
  let calls = 0
  for (const options of [{ canReadSerial: false }, { status: async () => run('error') }]) {
    const test = setup({ ...options, serial: async () => { calls++; return serial } })
    await loadRun(test.options)
    expect(test.changes[0].serial).toBeNull()
  }
  expect(calls).toBe(0)
})

it('waits while hidden without making requests', async () => {
  let visibleCalls = 0
  let statuses = 0
  const { options, pauses } = setup({ visible: () => ++visibleCalls > 2, status: async () => { statuses++; return run() } })
  await loadRun(options)
  expect(pauses).toEqual([1000, 1000])
  expect(statuses).toBe(1)
})

it('rejects invalid cursors and mismatched runs', async () => {
  await expect(loadRun(setup({ status: async () => ({ ...run(), id: 'other' }) }).options)).rejects.toThrow('Run does not match the selection.')
  await expect(loadRun(setup({ trace: async () => ({ events: [], next: 0, more: true }) }).options)).rejects.toThrow('Invalid trace cursor.')
  let page = 0
  await expect(loadRun(setup({ trace: async () => ++page === 1 ? { events: [], next: 1, more: true } : { events: [], next: 0, more: false } }).options)).rejects.toThrow('Invalid trace cursor.')
})

it('does not report or ask again after abort during a request', async () => {
  const controller = new AbortController()
  let resolve!: (value: FirmwareRun) => void
  let traces = 0
  const { options, changes } = setup({ signal: controller.signal, status: () => new Promise(done => { resolve = done }), trace: async () => { traces++; return { events: [], next: 0, more: false } } })
  const pending = loadRun(options)
  controller.abort()
  resolve(run())
  await pending
  expect(changes).toEqual([])
  expect(traces).toBe(0)
})

it('stops after abort during a pause', async () => {
  const controller = new AbortController()
  let calls = 0
  const { options, changes } = setup({ signal: controller.signal, status: async () => { calls++; return run('running') }, wait: async () => { controller.abort() } })
  await loadRun(options)
  expect(calls).toBe(1)
  expect(changes).toHaveLength(1)
})

it('keeps only the newest 10000 events', async () => {
  const events = Array.from({ length: 10001 }, (_, index) => event(index))
  const { options, changes } = setup({ trace: async (): Promise<FirmwareTrace> => ({ events, next: 10001, more: false }) })
  await loadRun(options)
  expect(changes[0].events).toHaveLength(10000)
  expect(changes[0].events[0]).toEqual(event(1))
})
