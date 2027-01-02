import { describe, expect, it } from 'vitest'
import { absentDevicePower, activeLive, devicePower, devices, endedBeyond, endedRuns, firstSelection, freshRunIds, knownRuns, lastSessionText, liveBadge, newestEnded, newestEndFirst, notYetListed, pinLabels, reuseNotice, runEndings, runTimes, scenarioRows, shownRun, withRun } from './labFirmwareState'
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
  it('deduplicates STM32 pin nets and formats scenario summaries', () => {
    const stm = { ...caps, mcus: [{ ref: 'U1', target: 'stm32f411ceu6', pins: { '5': 'PA5' }, issues: [] }],
      scenarios: { U1: { test: { digest: 'd', scenario: { ...scenario, inputs: [{ gpio: 5, at_ns: 0, level: 1 }] } } } } }
    expect(pinLabels(stm, 'U1')).toEqual({})
    expect(scenarioRows(stm, 'U1')[0].summary).toBe('1 input (PA5)')
  })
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
      .toEqual({ '26': { name: 'DOOR' }, '27': { name: 'D1, D2', order: 0 }, '28': { name: 'D4', kind: 'led', active: 1, order: 2 } })
  })
  it('labels analog pins in board order and marks injectable pins', () => {
    const analog = (gpio: number): HumanIoPart => ({ ...part(`R${gpio}`, gpio), kind: 'analog', scale: { unit: 'V', factor: 2 } })
    const labels = pinLabels({ ...caps, human_io: [part('D', 27), ...[32, 33, 34, 35, 36].map(analog)] }, 'U1', { injectableAnalog: [32, 36] })
    expect(labels['32']).toMatchObject({ kind: 'analog', order: 1, scopeIndex: 1, liveSettable: true, scale: { unit: 'V', factor: 2 } })
    expect(labels['33']).toMatchObject({ scopeIndex: 2, liveSettable: false })
    expect(labels['36']).toMatchObject({ scopeIndex: 1, liveSettable: true })
    const shared = pinLabels({ ...caps, human_io: [part('D', 32), analog(32), analog(33)] }, 'U1')
    expect(shared['32']).toMatchObject({ name: 'D, R32', kind: 'analog', scopeIndex: 1 })
    expect(shared['33']).toMatchObject({ scopeIndex: 2 })
  })
  it('uses scenario notes or derives a summary from its pins', () => {
    const withInputs = { ...scenario, inputs: [{ gpio: 27, at_ns: 0, level: 1 }], analog: [{ gpio: 32, at_ns: 0, mv: 1000 }], checks: [{ kind: 'level' as const, gpio: 27 }] }
    const data = { ...caps, human_io: [part('D1', 27)], scenarios: { U1: { test: { digest: 'd', scenario: withInputs } } } }
    expect(scenarioRows(data, 'U1')[0].summary).toBe('1 input (D1); 1 analog input (GPIO32); 1 check')
    expect(scenarioRows({ ...data, scenario_notes: { U1: { test: { title: 'Test title', summary: 'Test summary' } } } }, 'U1')[0]).toMatchObject({ title: 'Test title', summary: 'Test summary' })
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
  describe('the runs that can be shown', () => {
    const at = (hour: number) => `2026-12-25T${hour}:00:00Z`
    const chip = (id: string, hour: number, more: Parameters<typeof chipRun>[0] = {}) => chipRun({ id: `fw-${id}`, created: at(hour), ...more, firmware: { run: id, status: 'unknown', ...more.firmware } })
    const stored = [run('new'), run('b')]
    const times = { new: { submitted: at(20), started: null, finished: null }, b: { submitted: at(12), started: null, finished: null } }
    const known = (more: Partial<Parameters<typeof knownRuns>[0]>) => knownRuns({ stored, times, listed: [], ended: new Map(), origin: 'hosted', ...more })
    it('have what the list of open runs knows of them', () => {
      const stopped = chip('b', 12, { state: 'stopped' })
      expect(known({ stored: [run('b', { status: 'running' })], listed: [stopped] })).toMatchObject([{ id: 'b', image: 'image', status: 'unknown', work: stopped }])
    })
    it('are not lost behind a hundred newer ones, neither open nor ended', () => {
      const listed = [chip('open', 11, { firmware: { status: 'running' } }), chip('limit', 10, { state: 'limit' }), chip('between', 15, { state: 'stopped' })]
      expect(known({ listed }).map(({ id }) => id)).toEqual(['new', 'between', 'b', 'open', 'limit'])
      expect(known({ listed })[3]).toMatchObject({ ref: 'U1', kind: 'start', scenario: { end_ns: 1200e9 }, status: 'running' })
    })
    it('keep the detail of one that ended here, whatever the lists say', () => {
      const detail = run('gone', { work: chip('gone', 9, { state: 'done' }) }), updated = run('b', { status: 'unknown' })
      const ended = new Map([['gone', detail], ['b', updated]])
      const runs = known({ stored: [run('new'), run('b', { status: 'running' })], ended, listed: [chip('gone', 9)] })
      expect(runs).toEqual([run('new'), updated, detail])
    })
    it('have times and endings of their own until a list has them', () => {
      const ended = run('b', { work: chip('b', 12, { ended: at(13), reason: { code: 'LIMIT', text: '' } }) })
      expect(runTimes([run('new'), ended], times)).toEqual({ ...times, b: { submitted: at(12), started: '2026-12-25T12:00:00Z', finished: at(13) } })
      expect(runTimes([ended], { b: { submitted: null, started: null, finished: at(14) } }).b.finished).toBe(at(14))
      expect(runEndings([run('new'), ended], {})).toEqual({ b: 'LIMIT' })
      expect(runEndings([ended], { b: 'STOPPED' })).toEqual({ b: 'STOPPED' })
    })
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
    [[], [], 'Firmware copied from Rev. 1 (Creation time unavailable).'],
    [['a'], [], 'Firmware and 1 scenario copied from Rev. 1 (Creation time unavailable). Run them again to get results for this revision.'],
    [['a'], [{ id: 'b', code: 'invalid' }], 'Firmware and 1 scenario copied from Rev. 1 (Creation time unavailable). Run them again to get results for this revision. 1 scenario no longer fits this design and was left out.'],
    [[], [{ id: 'b', code: 'invalid' }, { id: 'c', code: 'invalid' }, { id: 'd', code: 'full' }], 'Firmware copied from Rev. 1 (Creation time unavailable). 2 scenarios no longer fit this design and were left out.'],
  ] as [string[], FirmwareReuse['skipped'], string][])('describes reuse', (scenarios, skipped, result) => {
    expect(reuseNotice({ revision: 'r', ref: 'U1', target: 'x', image: 'i', scenarios, skipped }, '123456789abcdef', { history: ['123456789abcdef'], revision_created_at: { '123456789abcdef': null } })).toBe(result)
  })
  it('describes cross-project copies and skipped signal mismatches', () => {
    const notice = reuseNotice({ revision: 'r', ref: 'U1', target: 'x', image: 'i', copied: ['a'], from_project: 'source', from_revision: '123456789abcdef', skipped: [{ id: 'b', code: 'signal_mismatch', detail: 'pin differs' }, { id: 'c', code: 'invalid' }] }, 'fallback')
    expect(notice).toContain('copied from source.')
    expect(notice).not.toContain('123456789abc')
    expect(notice).toContain('1 scenario no longer fits')
    expect(notice).toContain('1 scenario had signal mismatches')
    expect(notice).toContain('b: pin differs')
  })
  it('adds a started run only to an answer that was asked for before', () => {
    const started = new Map([['early', { run: run('early'), at: 10 }], ['late', { run: run('late'), at: 30 }], ['listed', { run: run('listed'), at: 30 }]])
    expect([...notYetListed(started, { listed: [run('listed')], askedAt: 20 }).keys()]).toEqual(['late'])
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

  it('keeps an offline classic board off even when the C6 worker is ready', () => {
    const capabilities = { ...caps, available: true, profiles: { esp32: { available: false, live: true } } }
    expect(devicePower({ ...input, capabilities })).toMatchObject({ label: 'Power on', disabled: true, action: null })
  })

  it('offers scripted runs instead of Power on for C6 but can still stop a session from another revision', () => {
    const target = 'esp32-c6-mini-1-n4'
    const capabilities = { ...caps, available: true, profiles: { [target]: { available: false, live: false } } }
    const c6 = { ...input, mcu: { ...mcu, target }, capabilities }
    expect(devicePower(c6)).toMatchObject({ label: '', action: null })
    expect(devicePower(c6).status).toMatch(/scripted/i)
    expect(devicePower({ ...c6, session, current: false })).toMatchObject({ label: 'Power off', action: 'off', disabled: false })
  })

  it('switches a device off that was switched on for another revision', () => {
    expect(devicePower({ ...input, session, current: false })).toMatchObject({ label: 'Power off', action: 'off', disabled: false, clock: '0:14 of 1:00' })
  })
  it('keeps a device off while another one is on', () => {
    expect(devicePower({ ...input, session: { ...session, ref: 'U2' } })).toMatchObject({ label: 'Power on', disabled: true, clock: '' })
    expect(devicePower({ ...input, session: { ...session, ref: 'U2', phase: 'off' } })).toMatchObject({ label: 'Power on', disabled: false })
  })
  describe('that the shown revision does not have', () => {
    const { mcu: _, ...rest } = { ...input, current: false }
    const renamed = { ...session, ref: 'U9' }
    const power = (more: Partial<Parameters<typeof absentDevicePower>[0]> = {}) => absentDevicePower({ ...rest, session: renamed, ...more })
    it('is switched off with the word of the bar', () => {
      expect(power()).toMatchObject({ label: 'Power off', action: 'off', disabled: false })
      expect(power({ session: { ...renamed, phase: 'waiting' } })).toMatchObject({ label: 'Cancel', action: 'off' })
      expect(power({ busy: true })?.disabled).toBe(true)
    })
    it('keeps its button until its entry has gone', () => {
      expect(power({ session: { ...renamed, phase: 'off' } })).toMatchObject({ label: 'Power off', disabled: true })
    })
    it('has a button only without a power bar, and only for who may use it', () => {
      expect(power({ session })).toBeNull()
      expect(power({ session: null })).toBeNull()
      expect(power({ canWrite: false })).toBeNull()
    })
  })
  it('has more time as soon as the list says so', () => {
    expect(devicePower({ ...input, session, listed: chipRun({ max_seconds: 1200 }) }).clock).toBe('0:14 of 20:00')
  })
  it('has more time to offer only where the server can give it', () => {
    const late = { ...session, elapsedMs: 55_000 }
    const limits = { start_ns: 10e9, live_seconds: 60, serial_bytes: 65536 }
    const allowed = (more: object) => devicePower({ ...input, session: late, capabilities: { ...caps, limits: { ...limits, ...more } } })
    expect(allowed({ longest_ns: 2 ** 53 - 1 })).toMatchObject({ clock: '0:57 of 1:00', allowS: 120 })
    expect(allowed({})).toMatchObject({ clock: '0:57 of 1:00', allowS: null })
  })
  it('says what it waits for', () => {
    const waiting = { ...session, phase: 'waiting' as const }
    const status = (more: object) => devicePower({ ...input, session: waiting, ...more }).status
    const listed = chipRun({ waits_for: 'emulator' })
    for (const unknown of [undefined, chipRun({ waits_for: null })]) expect(status({ listed: unknown, places: 1 })).toBe('Waiting to start…')
    expect(status({ listed })).toBe('Waiting for a free emulator…')
    expect(status({ listed, places: 1 })).toBe('Waiting for a free emulator… This server has one.')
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
    const shown = (chosen: string, runs = [newest, second, older]) => shownRun(chosen, runs, { entries: [], revision: 'r' })
    expect(shown('second')).toBe(second)
    expect(shown('older')).toBe(older)
    expect(shown('gone')).toBe(newest)
  })
  it('is none by itself while only older revisions have runs', () => {
    // After a change of the firmware or of the design the page must not open with the result of the old one.
    const older = run('older', { revision: 'older' })
    expect(shownRun('', [older], { entries: [], revision: 'r' })).toBeUndefined()
    expect(shownRun('', [older, run('row')], { entries: [], revision: 'r' })?.id).toBe('row')
  })
})

describe('the rows', () => {
  const at = (hour: number) => `2026-12-25T${hour}:00:00Z`
  const times = {
    long: { submitted: at(10), started: at(10), finished: at(15) }, short: { submitted: at(12), started: at(12), finished: at(13) },
    old: { submitted: at(11), started: at(14), finished: null },
  }
  it('stand in the order of their end, without one of their start, and the top one opens', () => {
    const rows = newestEndFirst([run('none'), run('short'), run('old'), run('long')], times)
    expect(rows.map(({ id }) => id)).toEqual(['long', 'old', 'short', 'none'])
    expect(shownRun('', rows, { entries: [], revision: 'r' })?.id).toBe('long')
  })
})

describe('the details of ended runs', () => {
  const kept = (...runs: FirmwareRun[]) => new Map(runs.map(item => [item.id, item]))
  const many = (count: number, more: Partial<FirmwareRun> = {}) => Array.from({ length: count }, (_, index) => run(`n${index}`, more))
  it('are needed until the list has the run as ended', () => {
    const ended = kept(run('one'), run('two'))
    const listed = [run('one'), run('two', { status: 'running' })]
    expect([...endedBeyond(ended, { listed, revision: 'r' }).keys()]).toEqual(['two'])
    expect(endedBeyond(kept(run('two')), { listed, revision: 'r' })).toHaveProperty('size', 1)
  })
  it('go with a run that the server no longer has, but not with one behind a hundred newer ones or of another revision', () => {
    const ended = kept(run('gone'), run('older', { revision: 'older' }))
    expect([...endedBeyond(ended, { listed: many(99), revision: 'r' }).keys()]).toEqual(['older'])
    expect(endedBeyond(ended, { listed: many(100), revision: 'r' })).toBe(ended)
    expect([...endedBeyond(ended, { listed: [...many(99), run('x', { revision: 'older' })], revision: 'r' }).keys()]).toEqual(['older'])
  })
  it('go also when a hundred runs are listed, if the run would be among them', () => {
    const listed = many(100).map((item, index) => ({ ...item, seq: index + 10 }))
    const ended = kept(run('newest', { seq: 200 }), run('between', { seq: 50 }), run('before', { seq: 5 }), run('unknown'))
    expect([...endedBeyond(ended, { listed, revision: 'r' }).keys()]).toEqual(['before', 'unknown'])
    const openLong = [run('open', { seq: 1, status: 'running' }), ...listed.slice(1)]
    expect([...endedBeyond(ended, { listed: openLong, revision: 'r' }).keys()]).toEqual(['before', 'unknown'])
  })
  it('are at most the newest twenty and the one on display', () => {
    const ended = kept(...many(23))
    expect([...newestEnded(ended, 'n1').keys()]).toEqual(['n1', ...many(23).slice(3).map(({ id }) => id)])
    expect(newestEnded(kept(...many(20)), '').size).toBe(20)
  })
})
