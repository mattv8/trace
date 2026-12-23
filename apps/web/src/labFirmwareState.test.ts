import { describe, expect, it } from 'vitest'
import { activeLive, devicePower, devices, firstSelection, freshRunIds, isRecording, lastSessionText, pinLabels, reuseNotice, scenarioRows, shownRun, withRun } from './labFirmwareState'
import type { FirmwareCapabilities, FirmwareRun, FirmwareReuse, HumanIoPart } from './firmwareLive'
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
    expect(rows).toEqual([{ id: 'alpha', run: undefined }, { id: 'test', run: matching }])
    expect(scenarioRows({ ...caps, assignments: {}, runs: [matching] }, 'U1')[1].run).toBeUndefined()
  })
  it('prefers traced parts, otherwise nets and suppresses GPIO names', () => {
    expect(pinLabels({ ...caps, human_io: [part('D1', 27), part('D2', 27), part('D3', 26, false), part('D4', 28)] }, 'U1'))
      .toEqual({ '26': { name: 'DOOR' }, '27': { name: 'D1, D2' }, '28': { name: 'D4', kind: 'led', active: 1 } })
  })
  it('selects active sessions and records', () => {
    const live = run('live', { kind: 'live', status: 'queued' })
    expect(activeLive([run('finished', { kind: 'live' }), live])).toBe(live)
    expect(firstSelection([run('recent'), live])).toBe('live')
    expect(firstSelection([run('recent')])).toBe('recent')
    expect(firstSelection([])).toBe('')
    expect(isRecording([run('record', { kind: 'start', status: 'running' })], 'U1')).toBe(true)
    expect(isRecording([run('record', { kind: 'start', status: 'running' })], 'U2')).toBe(false)
  })
  it.each([
    [{ phase: 'on', status: 'running', elapsedMs: 0, checks: [] }, ''],
    [{ phase: 'off', status: 'error', elapsedMs: 0, checks: [] }, 'The session ended with an error. It is in the list.'],
    [{ phase: 'off', status: 'gone', elapsedMs: null, checks: [] }, 'The session is no longer available.'],
    [{ phase: 'off', status: 'pass', elapsedMs: 34000, checks: [{ kind: 'session', status: 'pass', detail: 'stopped' }] }, 'Off after 0:34. The session is in the list.'],
    [{ phase: 'off', status: 'pass', elapsedMs: null, checks: [{ kind: 'session', status: 'pass', detail: 'stopped' }] }, 'Switched off before it started.'],
    [{ phase: 'off', status: 'pass', elapsedMs: 60000, checks: [{ kind: 'session', status: 'pass', detail: 'limit' }] }, 'Off after 1:00, the longest a session runs. The session is in the list.'],
    [{ phase: 'off', status: 'pass', elapsedMs: 0, checks: [{ kind: 'session', status: 'pass', detail: 'unattended' }] }, 'Switched off because the page was closed. The session is in the list.'],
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
  const session = { ...newSession({ id: 'live', ref: 'U1', revision: 'older' }), phase: 'on' as const, elapsedMs: 12000, measuredAt: 1000 }
  const input = { mcu, capabilities: caps, session: null, busy: false, canWrite: true, current: true, now: 3000 }

  it('switches a device off that was switched on for another revision', () => {
    expect(devicePower({ ...input, session, current: false })).toMatchObject({ label: 'Power off', action: 'off', disabled: false, clock: '0:14 of 1:00' })
  })
  it('keeps a device off while another one is on', () => {
    expect(devicePower({ ...input, session: { ...session, ref: 'U2' } })).toMatchObject({ label: 'Power on', disabled: true, canRecord: false, clock: '' })
    expect(devicePower({ ...input, session: { ...session, ref: 'U2', phase: 'off' } })).toMatchObject({ label: 'Power on', disabled: false, canRecord: true })
  })
  it('needs firmware, a server that runs it and no recording', () => {
    expect(devicePower(input).disabled).toBe(false)
    expect(devicePower({ ...input, capabilities: { ...caps, assignments: {} } }).status).toBe('Upload firmware first.')
    expect(devicePower({ ...input, capabilities: { ...caps, available: false } }).disabled).toBe(true)
    expect(devicePower({ ...input, capabilities: { ...caps, runs: [run('record', { kind: 'start', status: 'running' })] } }).disabled).toBe(true)
  })
})

describe('shown run', () => {
  it('keeps the choice, also an older run, and falls back when it is gone', () => {
    const newest = run('newest'), second = run('second'), older = run('older', { revision: 'older' })
    expect(shownRun('second', [newest, second], [older])).toBe(second)
    expect(shownRun('older', [newest, second], [older])).toBe(older)
    expect(shownRun('gone', [newest, second], [older])).toBe(newest)
    expect(shownRun('', [], [older])).toBeUndefined()
  })
})
