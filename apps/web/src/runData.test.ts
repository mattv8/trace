import { expect, it } from 'vitest'
import { ApiError, NetworkError } from './api'
import type { FirmwareRun, FirmwareSerialPage } from './firmwareLive'
import type { LabFirmwareRun } from './lab'
import { busyRecord, recordServer } from './recordTestServer'
import { loadRun, reachedNs } from './runData'
import { heldBytes, LEAD_BYTES, SERIAL_PART_BYTES } from './serialTail'
import type { RunData } from './runData'

const run = (status = 'pass'): FirmwareRun => ({
  id: 'r', revision: 'rev', ref: 'U1', target: 'mcu', image: 'image',
  scenario: { id: 'scenario', end_ns: 1, inputs: [], feedback: [], pulls: {} },
  kind: 'start', origin: 'hosted', status, checks: [],
})
const event = (at_ns: number) => ({ at_ns, kind: 'gpio' })
const stored = { text: 'hello', bytes: 5, truncated: false }
type Source = Parameters<typeof loadRun>[0]['source']
const source = (after: Source['after']): Source => ({ ...recordServer([]), after })
const serial = { stored: async () => stored, page: async () => { throw new Error('No page of this run.') } }
const S = 1_000_000_000
function work(state: LabFirmwareRun['state'], reached: number, events = 0) {
  return { state, reached: { axis: 's', value: reached, end: 1200 }, firmware: { events } } as LabFirmwareRun
}
function setup(overrides: Partial<Parameters<typeof loadRun>[0]> = {}) {
  const changes: RunData[] = []
  const pauses: number[] = []
  const options: Parameters<typeof loadRun>[0] = {
    id: 'r', canReadSerial: true, signal: new AbortController().signal,
    status: async () => run(), source: source(async after => ({ events: [], next: after, more: false })),
    serial, visible: () => true,
    onChange: data => changes.push(data), onProblem: () => {}, wait: async ms => { pauses.push(ms) }, ...overrides,
  }
  return { options, changes, pauses }
}

it('loads all pages and serial before reporting a finished run', async () => {
  const cursors: number[] = []
  const { options, changes } = setup({ source: source(async after => {
    cursors.push(after)
    return { events: [event(after)], next: after + 1, more: after < 2 }
  }) })
  await loadRun(options)
  expect(cursors).toEqual([0, 1, 2])
  expect(changes).toEqual([{ run: run(), record: { reachedNs: 1, events: [event(0), event(1), event(2)] }, serial: { stored }, complete: true }])
})

it('reports once per round and preserves unchanged event arrays', async () => {
  let round = 0
  const cursors: number[] = []
  const { options, changes, pauses } = setup({
    status: async () => run(++round <= 3 ? 'running' : 'pass'),
    source: source(async after => {
      cursors.push(after)
      return round === 1 ? { events: [event(1)], next: 1, more: false } : { events: [], next: after, more: false }
    }),
  })
  await loadRun(options)
  expect(cursors).toEqual([0, 1, 1, 1])
  expect(pauses).toEqual([1000, 1000, 1000])
  expect(changes.map(data => data.complete)).toEqual([false, false, false, true])
  expect(changes[1].record).toEqual({ reachedNs: 1, events: [event(1)] })
  expect('events' in changes[1].record && 'events' in changes[0].record && changes[1].record.events === changes[0].record.events).toBe(true)
  expect(changes[3].serial).toEqual({ stored })
})

it('does not request serial for error runs of older versions or without permission', async () => {
  let calls = 0
  for (const options of [{ canReadSerial: false }, { status: async () => run('error') }]) {
    const test = setup({ ...options, serial: { ...serial, stored: async () => { calls++; return stored } } })
    await loadRun(test.options)
    expect(test.changes[0].serial).toBeNull()
  }
  expect(calls).toBe(0)
})

it('reads the serial output of a qualification from what evidence keeps', async () => {
  const { options, changes } = setup({ status: async () => ({ ...run(), kind: 'qualification', work: work('done', 1) }) })
  await loadRun(options)
  expect(changes[0].serial).toEqual({ stored })
})

it('reads the text that a qualification kept before it ended with an error', async () => {
  const { options, changes } = setup({ status: async () => ({ ...run('error'), kind: 'qualification', work: work('failed', 1) }) })
  await loadRun(options)
  expect(changes[0].serial).toEqual({ stored })
})

it('misses no event when an answer is lost between two pages', async () => {
  const events = Array.from({ length: 1500 }, (_, index) => event(index))
  const server = recordServer(events)
  let round = 0
  const { options, changes } = setup({
    status: async () => run(++round < 3 ? 'running' : 'pass'),
    source: source(async (cursor, signal) => {
      if (round === 2 && cursor >= 2012) throw new NetworkError('lost')
      const page = await server.after(cursor, signal)
      if (round === 1 && !page.more) events.push(...Array.from({ length: 1000 }, (_, index) => event(1500 + index)))
      return page
    }),
  })
  await loadRun(options)
  const last = changes[changes.length - 1].record
  expect('events' in last && last.events).toEqual(events)
})

it('names a lost answer, asks again after a pause, and gives up on what will not change', async () => {
  const lost = new NetworkError('lost')
  let round = 0
  const problems: unknown[] = []
  const { options, changes, pauses } = setup({
    status: async () => { round++; if (round === 2) throw lost; if (round === 3) throw new ApiError(502, 'down'); return run(round < 4 ? 'running' : 'pass') },
    onProblem: problem => problems.push(problem),
  })
  await loadRun(options)
  expect(problems).toEqual([lost, new ApiError(502, 'down')])
  expect(pauses).toEqual([1000, 3000, 3000])
  expect(changes.map(data => data.complete)).toEqual([false, true])

  await expect(loadRun(setup({ status: async () => { throw lost } }).options)).rejects.toBe(lost)
  let calls = 0
  const gone = new ApiError(404, 'gone')
  await expect(loadRun(setup({ status: async () => { if (++calls > 1) throw gone; return run('running') } }).options)).rejects.toBe(gone)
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
  await expect(loadRun(setup({ source: source(async () => ({ events: [], next: 0, more: true })) }).options)).rejects.toThrow('Invalid trace cursor.')
  let page = 0
  await expect(loadRun(setup({ source: source(async () => ++page === 1 ? { events: [], next: 1, more: true } : { events: [], next: 0, more: false }) }).options)).rejects.toThrow('Invalid trace cursor.')
})

it('does not report or ask again after abort during a request', async () => {
  const controller = new AbortController()
  let resolve!: (value: FirmwareRun) => void
  let traces = 0
  const { options, changes } = setup({ signal: controller.signal, status: () => new Promise(done => { resolve = done }), source: source(async () => { traces++; return { events: [], next: 0, more: false } }) })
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

it('knows how far a record goes', () => {
  const of = (change: Partial<FirmwareRun>) => reachedNs({ ...run(), scenario: { ...run().scenario, end_ns: 1200 * S }, ...change }, [event(5)])
  expect(of({})).toBe(1200 * S)
  expect(of({ work: work('done', 1200) })).toBe(1200 * S)
  expect(of({ status: 'running', work: work('running', 412.35) })).toBe(412.35 * S)
  expect(of({ status: 'unknown', work: work('limit', 412.35) })).toBe(412.35 * S)
  expect(of({ status: 'running' })).toBe(5)
  expect(of({ kind: 'live' })).toBe(5)
  expect(of({ kind: 'live', work: work('stopped', 251.4) })).toBe(251.4 * S)
})

it('reads every one of 10000 events, and an overview of more', async () => {
  for (const [count, expected] of [[10_000, 'events'], [10_001, 'overview']] as const) {
    const { options, changes } = setup({ source: recordServer(busyRecord(count, 10 * S)), canReadSerial: false, status: async () => ({ ...run(), work: work('done', 10) }) })
    await loadRun(options)
    expect(changes[0].record).toHaveProperty(expected)
  }
})

it.each<[string, Partial<FirmwareRun>]>([
  ['evidence', { kind: 'qualification', work: work('done', 10, 10_501) }],
  ['evidence that does not say how long it is', { kind: 'qualification', work: work('done', 10) }],
  ['a run of an older version', {}],
])('reads all of %s and puts it into the order of time, however long it is', async (_, kind) => {
  const late = { ...event(2 * S + 1), gpio: 4, kind: 'input' }
  const events = [...busyRecord(10_500, 10 * S), late]
  const marks = async () => { throw new ApiError(400, 'not in order', 'not-in-order') }
  const { options, changes } = setup({ source: { ...recordServer(events), marks }, status: async () => ({ ...run(), ...kind }) })
  await loadRun(options)
  const { record } = changes[0]
  const times = 'events' in record ? record.events.map(({ at_ns }) => at_ns) : []
  expect(times).toEqual(events.map(({ at_ns }) => at_ns).sort((a, b) => a - b))
})

it('turns to an overview when a run outgrows its events, and lets it grow', async () => {
  const all = busyRecord(40_000, 1200 * S)
  const events = all.slice(0, 5000)
  const server = recordServer(events)
  let round = 0
  const { options, changes } = setup({
    source: server, canReadSerial: false,
    status: async () => {
      events.push(...all.slice(events.length, ++round * 9000))
      return { ...run(round < 4 ? 'running' : 'unknown'), scenario: { ...run().scenario, end_ns: 1200 * S }, work: work(round < 4 ? 'running' : 'done', Math.floor(events[events.length - 1].at_ns / S) + 1, events.length) }
    },
  })
  await loadRun(options)
  expect(changes.map(({ record }) => 'overview' in record)).toEqual([false, true, true, true])
  const last = changes[3].record
  expect('overview' in last && last.overview.marks.map(mark => mark.at_ns)).toEqual([...new Set('overview' in last ? last.overview.marks.map(mark => mark.at_ns) : [])])
  expect(last.reachedNs).toBe(1200 * S)
  const asked = server.requests.filter(request => request.startsWith('after'))
  expect(asked.length).toBeLessThan(20)
})

it('puts the events of an old run into the order of time', async () => {
  const stored = [{ ...event(9), gpio: 5 }, { ...event(2), gpio: 4, kind: 'input' }]
  const { options, changes } = setup({ source: source(async () => ({ events: stored, next: 2, more: false })) })
  await loadRun(options)
  expect(changes[0].record).toMatchObject({ events: [stored[1], stored[0]] })
})

it('shows the last level of a long run that ends without going on', async () => {
  const events = [...busyRecord(20_000, S), { at_ns: S, kind: 'gpio', gpio: 25, level: 0 }]
  let round = 0
  const { options, changes } = setup({
    source: recordServer(events), canReadSerial: false,
    status: async () => {
      if (++round === 2) events.push({ at_ns: S, kind: 'gpio', gpio: 25, level: 1 })
      return { ...run(round === 1 ? 'running' : 'unknown'), work: work(round === 1 ? 'running' : 'stopped', 1, events.length) }
    },
  })
  await loadRun(options)
  const last = changes.map(({ record }) => 'overview' in record && record.overview.marks.at(-1)?.state.find(shown => shown.gpio === 25)?.level)
  expect(last).toEqual([0, 1])
})

it.each(['start', 'qualification'] as const)('goes to the overview at once if a run of kind %s says that it is long', async kind => {
  const server = recordServer(busyRecord(20_000, S))
  const { options, changes } = setup({ source: server, canReadSerial: false, status: async () => ({ ...run(), kind, work: work('done', 1, 20_000) }) })
  await loadRun(options)
  expect(changes[0].record).toHaveProperty('overview')
  expect(server.requests.some(request => request.startsWith('marks'))).toBe(true)
  expect(server.requests.some(request => request.startsWith('after'))).toBe(false)
})

it('follows the text while the run works, and jumps to the newest part of a long one', async () => {
  let bytes = 10
  let round = 0
  const asked: number[] = []
  const page = async (_id: string, { after, limit }: { after: number; limit: number }): Promise<FirmwareSerialPage> => {
    asked.push(after)
    const next = Math.min(bytes, after + limit)
    return { data: btoa('x'.repeat(next - after)), next, more: next < bytes, bytes }
  }
  const { options, changes } = setup({
    serial: { ...serial, page },
    status: async () => { if (++round === 2) bytes = 4 * SERIAL_PART_BYTES; return { ...run(round < 3 ? 'running' : 'unknown'), work: work('running', 1) } },
  })
  await loadRun(options)
  const newest = 3 * SERIAL_PART_BYTES - LEAD_BYTES
  expect(asked).toEqual([0, 10, newest, newest + SERIAL_PART_BYTES, 4 * SERIAL_PART_BYTES])
  const shown = changes.map(({ serial: output }) => output && 'tail' in output ? [heldBytes(output.tail), output.bytes] : null)
  expect(shown).toEqual([[10, 10], [SERIAL_PART_BYTES, 4 * SERIAL_PART_BYTES], [SERIAL_PART_BYTES, 4 * SERIAL_PART_BYTES]])
})

it('shows a run although its text grows faster than it is read', async () => {
  let bytes = 100
  let pages = 0
  const { options, changes } = setup({
    status: async () => ({ ...run(changes.length ? 'unknown' : 'running'), work: work('running', 1) }),
    serial: { ...serial, page: async (_, { after }) => {
      if (++pages > 50) throw new Error('Reads without an end.')
      const next = Math.min(after + 60, bytes)
      const page: FirmwareSerialPage = { data: btoa('x'.repeat(next - after)), next, bytes, more: next < bytes }
      bytes += 100
      return page
    } },
  })
  await loadRun(options)
  expect(changes).toHaveLength(2)
})

it('ends with the text that there is if no more of it comes', async () => {
  let pages = 0
  const { options, changes } = setup({
    status: async () => ({ ...run(), work: work('done', 1) }),
    serial: { ...serial, page: async () => {
      if (++pages > 5) throw new Error('Reads without an end.')
      return { data: pages === 1 ? btoa('text') : '', next: 4, bytes: 9, more: true }
    } },
  })
  await loadRun(options)
  expect(changes.map(data => data.complete)).toEqual([true])
})
