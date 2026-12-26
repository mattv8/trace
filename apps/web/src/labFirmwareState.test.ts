import { describe, expect, it } from 'vitest'
import { activeLive, devicePower, devices, endedRuns, firstSelection, freshRunIds, knownRuns, lastSessionText, liveBadge, pinLabels, reuseNotice, scenarioRows, shownRun, withRun } from './labFirmwareState'
import type { FirmwareCapabilities, FirmwareRun, FirmwareReuse, HumanIoPart } from './firmwareLive'
import { firmwareEntries } from './labOpenRuns'
import { chipRun } from './labOpenRunsTestRuns'
import { newSession } from './liveSession'

const scenario = { id: 'test', end_ns: 0, inputs: [], feedback: [], pulls: {} }
const run = (id: string, overrides: Partial<FirmwareRun> = {}): FirmwareRun => ({ id, revision: 'r', ref: 'U1', target: 'esp32', image: 'image', digest: 'digest', scenario, kind: 'qualification', origin: 'hosted', status: 'pass', checks: [], ...overrides })
const caps: FirmwareCapabilities = {
  revision: 'r', origin: 'hosted', runs: [], targets: ['esp32'],
  mcus: [{ ref: 'U1', target: 'esp32', pins: { '25': 'GPIO25', '26': 'DOOR', '27': 'LIGHT' }, issues: [] }, { ref: 'U2', target: 'other', pins: {}, issues: [] }],
  assignments: { U1: { target: 'esp32', image: 'image' } },
  scenarios: { U1: { test: { digest: 'digest', scenario }, alpha: { digest: 'a', scenario } } },
}
const part = (ref: string, gpio: number, traced = true): HumanIoPart => ({ ref, gpio, traced, kind: 'led', label: '', mcu: 'U1', net: null, active: 1, released: 0, pull: null, via: null, strap: false, reason: null })

describe('firmware state', () => {
  it('selects explicit devices or target fallback', () => {
    expect(devices(caps).map(mcu => mcu.ref)).toEqual(['U1'])
    expect(devices({ ...caps, devices: ['U2'] }).map(mcu => mcu.ref)).toEqual(['U2'])
    expect(devices({ ...caps, devices: [] })).toEqual([])
  })
  it('uses only the newest qualification with the current image and digest', () => {
    const matching = run('matching')
    const rows = scenarioRows({ ...caps, runs: [run('wrong-image', { image: 'old' }), run('wrong-digest', { digest: 'old' }), run('experiment', { kind: 'experiment' }), matching] }, 'U1')
    expect(rows).toEqual([{ id: 'alpha', endNs: 0, isTooLong: false, run: undefined, code: undefined }, { id: 'test', endNs: 0, isTooLong: false, run: matching, code: undefined }])
    expect(scenarioRows({ ...caps, assignments: {}, runs: [matching] }, 'U1')[1].run).toBeUndefined()
  })
  it('prefers traced parts, otherwise nets and suppresses GPIO names', () => {
    expect(pinLabels({ ...caps, human_io: [part('D1', 27), part('D2', 27), part('D3', 26, false), part('D4', 28)] }, 'U1'))
      .toEqual({ '26': { name: 'DOOR' }, '27': { name: 'D1, D2' }, '28': { name: 'D4', kind: 'led', active: 1 } })
  })
  it('selects active sessions and records', () => {
    const live = run('live', { kind: 'live', status: 'queued' })
    expect(activeLive([run('finished', { kind: 'live' }), live])).toBe(live)
    expect(firstSelection([run('recent'), live], [])).toBe('live')
    expect(firstSelection([run('recent')], [])).toBe('recent')
    expect(firstSelection([], [])).toBe('')
  })
  it('shows the live view first, then the newest own open run, then the newest row', () => {
    const open = (id: string, more: Parameters<typeof chipRun>[0] = {}) => chipRun({ id: `fw-${id}`, ...more, firmware: { run: id, ...more.firmware } })
    const own = open('own', { created: '2026-12-25T10:00:00Z' }), waits = open('waits', { created: '2026-12-25T11:00:00Z', state: 'waiting', started: null })
    const agent = open('agent', { source: 'agent' }), live = open('live', { mine: false, firmware: { kind: 'live' } })
    const first = (...runs: ReturnType<typeof open>[]) => firstSelection([run('row')], firmwareEntries(runs, true))
    expect(first(own, agent, live)).toBe('live')
    expect(first(own, waits, agent)).toBe('waits')
    expect(first(agent)).toBe('row')
  })
  it('has a run either in progress or as a row, also when the two lists disagree', () => {
    const open = chipRun({ firmware: { run: 'one' } })
    expect(endedRuns([run('one'), run('two'), run('three', { status: 'running' })], [open]).map(({ id }) => id)).toEqual(['two'])
    expect(endedRuns([run('one')], [{ ...open, state: 'done' }]).map(({ id }) => id)).toEqual(['one'])
  })
  it('knows an open run that is too old for the other lists, and how a listed one ended', () => {
    const stopped = chipRun({ id: 'fw-b', state: 'stopped', firmware: { run: 'b' } })
    const [listed, ...left] = knownRuns([run('b')], [chipRun(), stopped, chipRun({ id: 'fw-c', state: 'limit', firmware: { run: 'c' } })], 'hosted')
    expect(listed).toMatchObject({ id: 'b', image: 'image', work: stopped })
    expect(left).toMatchObject([{ id: 'one', ref: 'U1', kind: 'start', scenario: { end_ns: 1200e9 }, status: 'running' }])
  })
  it('offers a scenario above the length of a qualification as an experiment, with the end of its last one', () => {
    const long = { ...scenario, id: 'long', end_ns: 1200e9 }
    const experiment = run('x', { kind: 'experiment', scenario: long, digest: 'l' })
    const rows = scenarioRows({ ...caps, scenarios: { U1: { long: { digest: 'l', scenario: long } } }, limits: { start_ns: 1, live_seconds: 600, serial_bytes: 1, qualification_ns: 60e9 }, runs: [run('q', { scenario: long, digest: 'l' }), experiment], endings: { x: 'LIMIT' } }, 'U1')
    expect(rows).toEqual([{ id: 'long', endNs: 1200e9, isTooLong: true, run: experiment, code: 'LIMIT' }])
  })
  it('follows its own live view more closely than the list', () => {
    const listed = chipRun({ firmware: { run: 'live', kind: 'live' } })
    expect(liveBadge(listed, { runId: 'live', phase: 'stopping' }).word).toBe('Switching off')
    expect(liveBadge(listed, null).word).toBe('Starting')
    expect(liveBadge({ ...listed, reached: { axis: 's', value: 1, end: null } }, { runId: 'other', phase: 'off' }).word).toBe('On')
    expect(liveBadge({ ...listed, state: 'waiting' }, null).word).toBe('Waiting')
  })
  it.each([
    [{ phase: 'on', status: 'running', elapsedMs: 0, checks: [] }, ''],
    [{ phase: 'off', status: 'error', elapsedMs: 0, checks: [] }, 'The session ended with an error. It is in the list.'],
    [{ phase: 'off', status: 'gone', elapsedMs: null, checks: [] }, 'The session is no longer available.'],
    [{ phase: 'off', status: 'pass', elapsedMs: 34000, checks: [{ kind: 'session', status: 'pass', detail: 'stopped' }] }, 'Off after 0:34. The session is in the list.'],
    [{ phase: 'off', status: 'pass', elapsedMs: null, checks: [{ kind: 'session', status: 'pass', detail: 'stopped' }] }, 'Switched off before it started.'],
    [{ phase: 'off', status: 'pass', elapsedMs: 60000, checks: [{ kind: 'session', status: 'pass', detail: 'limit' }] }, 'Off after 1:00, the time limit. The session is in the list.'],
    [{ phase: 'off', status: 'pass', elapsedMs: 0, checks: [{ kind: 'session', status: 'pass', detail: 'unattended' }] }, 'Switched off because nobody was watching for 2 minutes. The session is in the list.'],
    [{ phase: 'off', status: 'unknown', elapsedMs: 412000, checks: [{ kind: 'session', status: 'unknown', detail: 'storage' }] }, "Off after 6:52: the firmware storage of the project's owner is full. The session is in the list."],
    [{ phase: 'off', status: 'pass', elapsedMs: 0, checks: [] }, ''],
  ] as const)('formats session ending', (session, text) => expect(lastSessionText({ ...session, checks: [...session.checks] })).toBe(text))
  it('filters new runs by last visit and started ids', () => {
    const times = { one: { submitted: null, started: null, finished: '2026-01-02' }, two: { submitted: null, started: null, finished: '2026-01-03' } }
    expect(freshRunIds([run('one'), run('two')], times, '2026-01-01', new Set(['two']))).toEqual(new Set(['one']))
  })
  it.each([
    [[], [], 'Firmware copied from 123456789abc.'],
    [['a'], [], 'Firmware and 1 scenario copied from 123456789abc. Run them again to get results for this revision.'],
    [['a'], [{ id: 'b', code: 'invalid' }], 'Firmware and 1 scenario copied from 123456789abc. Run them again to get results for this revision. 1 scenario no longer fits this design and was left out.'],
    [[], [{ id: 'b', code: 'invalid' }, { id: 'c', code: 'invalid' }, { id: 'd', code: 'full' }], 'Firmware copied from 123456789abc. 2 scenarios no longer fit this design and were left out.'],
  ] as [string[], FirmwareReuse['skipped'], string][])('describes reuse', (scenarios, skipped, result) => {
    expect(reuseNotice({ revision: 'r', ref: 'U1', target: 'x', image: 'i', scenarios, skipped }, '123456789abcdef')).toBe(result)
  })
  it('replaces runs in place or prepends new ones', () => {
    const one = run('one'), two = run('two'), updated = run('two', { status: 'running' })
    expect(withRun([one, two], updated)).toEqual([one, updated])
    expect(withRun([one], two)).toEqual([two, one])
  })
})

describe('device power', () => {
  const [mcu] = caps.mcus
  const session = { ...newSession({ id: 'live', ref: 'U1', revision: 'older' }), phase: 'on' as const, elapsedMs: 12000, measuredAt: 1000, limitMs: 60000 }
  const input = { mcu, capabilities: caps, session: null, listed: undefined, places: 7, busy: false, canWrite: true, current: true, now: 3000 }

  it('switches a device off that was switched on for another revision', () => {
    expect(devicePower({ ...input, session, current: false })).toMatchObject({ label: 'Power off', action: 'off', disabled: false, clock: '0:14 of 1:00' })
  })
  it('keeps a device off while another one is on', () => {
    expect(devicePower({ ...input, session: { ...session, ref: 'U2' } })).toMatchObject({ label: 'Power on', disabled: true, clock: '' })
    expect(devicePower({ ...input, session: { ...session, ref: 'U2', phase: 'off' } })).toMatchObject({ label: 'Power on', disabled: false })
  })
  it('has more time as soon as the list says so', () => {
    expect(devicePower({ ...input, session, listed: chipRun({ max_seconds: 1200 }) }).clock).toBe('0:14 of 20:00')
  })
  it('says what it waits for', () => {
    const waiting = { ...session, phase: 'waiting' as const }
    expect(devicePower({ ...input, session: waiting }).status).toBe('Waiting for a free emulator…')
    expect(devicePower({ ...input, session: waiting, places: 1 }).status).toBe('Waiting for a free emulator… This server has one.')
    expect(devicePower({ ...input, session: waiting, listed: chipRun({ waits_for: 'qualification' }) }).status).toBe('Waiting until a qualification run ends…')
  })
  it('needs firmware and a server that runs it, and does not mind a recording', () => {
    expect(devicePower(input).disabled).toBe(false)
    expect(devicePower({ ...input, capabilities: { ...caps, assignments: {} } }).status).toBe('Upload firmware first.')
    expect(devicePower({ ...input, capabilities: { ...caps, available: false } }).disabled).toBe(true)
    expect(devicePower({ ...input, capabilities: { ...caps, runs: [run('record', { kind: 'start', status: 'running' })] } }).disabled).toBe(false)
  })
})

describe('shown run', () => {
  it('keeps the choice, also an older run, and falls back when it is gone', () => {
    const newest = run('newest'), second = run('second'), older = run('older', { revision: 'older' })
    const lists = { runs: [newest, second], older: [older], entries: [] }
    expect(shownRun('second', lists)).toBe(second)
    expect(shownRun('older', lists)).toBe(older)
    expect(shownRun('gone', lists)).toBe(newest)
    expect(shownRun('', { ...lists, runs: [] })).toBeUndefined()
  })
})
