import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, createApi, NetworkError } from './api'
import type { FirmwareRun } from './firmwareLive'
import type { LabAnyRun, LabFirmwareRun, LabReport, LabResultSummary, LabRun, LabRunAnswer, LabStoredResult } from './lab'
import { chipRun, openRun } from './labOpenRunsTestRuns'
import { createLabRunSession } from './labRunSession'
import type { LabRunSessionApi, LabRunView } from './labRunSession'

const settings = { bench: 'load-step', corner: 'nominal' }
const request = { revision: 'r1', settings }
const report = (more: Partial<LabReport> = {}): LabReport => ({
  revision: 'r1', settings, status: 'simulated', engine: 'ngspice', waveform_sha256: 'w1', axis: 'ms', x: [0, 1], traces: [], checks: [], limitations: [], events: [], ...more,
})
const row = (id: string, more: Partial<LabResultSummary> = {}): LabResultSummary => ({
  id, revision: 'r1', created: '2026-12-25T11:00:00Z', source: 'page', status: 'simulated', engine: 'ngspice', axis: 'ms', settings, checks: { pass: 0, fail: 0, unknown: 0 },
  check_status: {}, traces: [], points: 2, waveform_sha256: 'w1', ...more,
})
const stored = (id: string): LabStoredResult => ({ id, revision: 'r1', created: '', source: 'page', report: report({ waveform_sha256: id }) })
const lost = () => Promise.reject(new NetworkError('Failed to fetch'))
const never = () => new Promise<never>(() => {})
const refused = (status = 409) => Promise.reject(new ApiError(status, 'Refused.'))
const missing = () => Promise.reject(new ApiError(404, 'Not found'))

/** The server of these tests: what it has now is in `server`, and a test changes it. The first answers come after the test has done so. */
function setup(view: Partial<LabRunView> = {}) {
  const server = { runs: [] as LabRun[], firmware: [] as LabFirmwareRun[], results: [] as LabResultSummary[], limitS: 600, details: new Map<string, { run: LabAnyRun; report?: LabReport }>() }
  const find = (id: string) => server.details.get(id) ?? ((found?: LabAnyRun) => found && { run: found })([...server.runs, ...server.firmware].find(run => run.id === id))
  const api = {
    labRunStart: vi.fn<LabRunSessionApi['labRunStart']>(async (_, { id, ...sent }) => {
      const run = openRun({ id, ...sent, created: new Date().toISOString() })
      server.runs = [run, ...server.runs]
      return { run }
    }),
    labOpenRuns: vi.fn<LabRunSessionApi['labOpenRuns']>(async () => { await null; return { runs: server.runs, firmware: server.firmware, places: 7, max_seconds: server.limitS, default_seconds: 600 } }),
    labOpenRun: vi.fn<LabRunSessionApi['labOpenRun']>(async (_, id) => find(id) ?? missing()),
    labRunStop: vi.fn<LabRunSessionApi['labRunStop']>(async (_, id) => {
      server.runs = server.runs.map(run => run.id === id ? { ...run, state: 'stopped', ended: new Date().toISOString(), reason: { code: 'STOPPED', text: '' } } : run)
      return find(id)!.run
    }),
    labLimit: vi.fn<LabRunSessionApi['labLimit']>(async (_, { max_seconds, run }) => {
      server.limitS = run ? Math.max(server.limitS, max_seconds) : max_seconds
      return { max_seconds: server.limitS }
    }),
    labResults: vi.fn<LabRunSessionApi['labResults']>(async () => { await null; return server.results }),
    labResult: vi.fn<LabRunSessionApi['labResult']>(async (_, id) => stored(id)),
    firmwareRunStatus: vi.fn<LabRunSessionApi['firmwareRunStatus']>(async (_, id) => detailOf(find(`fw-${id}`)?.run as LabFirmwareRun) ?? missing()),
  }
  const onError = vi.fn(), onShown = vi.fn()
  const session = createLabRunSession({ api, project: 'board', storageKey: 'board', onError, onShown })
  const spoken: string[] = []
  session.subscribe(() => { const { announcement } = session.get(); if (announcement && announcement !== spoken.at(-1)) spoken.push(announcement) })
  const look = (next: Partial<LabRunView> = {}) => {
    const seen = { revision: 'r1', isVisible: true, canRun: true, ...view, ...next }
    session.look({ showsResults: seen.isVisible, ...seen })
  }
  session.open()
  look()
  /** The server ends a run with a stored result. */
  const finish = (id: string, result: string) => {
    server.details.set(id, { run: { ...(find(id)!.run as LabRun), state: 'done', result } })
    server.runs = server.runs.filter(run => run.id !== id)
    server.results = [row(result, { created: new Date().toISOString(), waveform_sha256: result }), ...server.results]
  }
  return { api, server, session, look, finish, onError, onShown, spoken, state: () => session.get() }
}
/** A run of the chip as the firmware routes tell it. */
const detailOf = (work: LabFirmwareRun | undefined): FirmwareRun | undefined => work && {
  id: work.firmware.run, revision: work.revision, ref: work.firmware.ref, target: 'esp32', image: 'i', kind: work.firmware.kind, origin: 'hosted', checks: [], work,
  status: work.state === 'waiting' || work.state === 'running' ? 'running' : 'unknown', scenario: { id: work.firmware.scenario, end_ns: work.firmware.end_ns, inputs: [], feedback: [], pulls: {} },
}
const settle = () => vi.advanceTimersByTimeAsync(0)
const wait = (milliseconds: number) => vi.advanceTimersByTimeAsync(milliseconds)
const lastId = (api: ReturnType<typeof setup>['api']) => api.labRunStart.mock.lastCall![1].id

const storage = new Map<string, string>()
beforeEach(() => {
  vi.useFakeTimers({ now: Date.parse('2026-12-25T12:00:00Z') })
  storage.clear()
  vi.stubGlobal('localStorage', { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, value: string) => storage.set(key, value) })
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

describe('a result chosen outside Lab', () => {
  it('follows while hidden, ignores the same choice and stops after close', async () => {
    const test = setup({ isVisible: false })
    test.session.followPick('chosen')
    await settle()
    expect(test.state()).toMatchObject({ selected: 'chosen', shown: { id: 'chosen' } })
    expect(test.api.labResult).toHaveBeenCalledTimes(1)
    test.session.followPick('chosen')
    expect(test.api.labResult).toHaveBeenCalledTimes(1)
    test.session.close()
    test.session.followPick('other')
    expect(test.api.labResult).toHaveBeenCalledTimes(1)
  })
  it.each([false, true])('keeps a later pick over a held arrival (cached: %s)', async cached => {
    const test = setup()
    test.server.results = [row('old'), row('other')]
    await settle()
    if (cached) {
      test.session.select('other')
      await settle()
      test.session.select('old')
      await settle()
    }
    let answer!: (value: LabRunAnswer) => void
    test.api.labRunStart.mockReturnValue(new Promise(done => { answer = done }))
    const pressed = test.session.press(request)
    await settle()
    test.look({ isVisible: false })
    test.server.results = [row('new'), ...test.server.results]
    answer({ run: openRun({ id: lastId(test.api), state: 'done', result: 'new' }) })
    await pressed
    await settle()
    test.session.followPick('other')
    await settle()
    const calls = test.api.labResult.mock.calls.length
    test.session.followPick('other')
    expect(test.api.labResult).toHaveBeenCalledTimes(calls)
    test.look({ isVisible: true })
    await settle()
    expect(test.state()).toMatchObject({ selected: 'other', shown: { id: 'other' } })
    expect(test.spoken.at(-1)).toBe('load-step, nominal is done. It is in Simulation results.')
  })
  /** A run is pressed in Lab and ends after the person went to a board, which still shows the old one. */
  async function runEndsBehindABoard(beforeItEnds: (test: ReturnType<typeof setup>) => void = () => {}) {
    const test = setup()
    test.server.results = [row('old')]
    await settle()
    let answer!: (value: LabRunAnswer) => void
    test.api.labRunStart.mockReturnValue(new Promise(done => { answer = done }))
    const pressed = test.session.press(request)
    await settle()
    test.look({ isVisible: false })
    beforeItEnds(test)
    test.server.results = [row('new'), row('old')]
    answer({ run: openRun({ id: lastId(test.api), state: 'done', result: 'new' }) })
    await pressed
    await settle()
    return test
  }
  it('stays on display when it was there already and a run pressed before it ends', async () => {
    const test = await runEndsBehindABoard(({ session }) => session.followPick('old'))
    test.look({ isVisible: true })
    await settle()
    expect(test.state().selected).toBe('old')
  })
  it('stays on display when the other run has ended before somebody asks to see it', async () => {
    const test = await runEndsBehindABoard()
    test.session.touch()
    test.look({ isVisible: true })
    await settle()
    expect(test.state().selected).toBe('old')
    expect(test.spoken.at(-1)).toBe('load-step, nominal is done. It is in Simulation results.')
  })
  it('gives way to the run that was pressed when nobody used the results since', async () => {
    const test = await runEndsBehindABoard()
    test.look({ isVisible: true })
    await settle()
    expect(test.state().selected).toBe('new')
  })
})

describe('a run of less than a second', () => {
  const quick = (test: ReturnType<typeof setup>, answer = report()) => test.api.labRunStart.mockResolvedValue({ report: answer })
  it('shows its report at once and finds the stored copy, without an entry', async () => {
    const test = setup()
    quick(test)
    await settle()
    const pressed = test.session.press(request)
    expect(test.state().starting).toMatchObject({ revision: 'r1', again: null })
    let answerList!: (rows: LabResultSummary[]) => void
    test.api.labResults.mockReturnValueOnce(new Promise(done => { answerList = done }))
    await pressed
    expect(test.state()).toMatchObject({ starting: null, runs: [], isJustShown: true, shown: { id: '', isFromRun: true, sent: settings }, expected: { id: '' } })
    expect(test.api.labRunStart).toHaveBeenCalledWith('board', { id: expect.stringMatching(/^[0-9a-f]{32}$/), ...request }, 1, expect.any(AbortSignal))
    expect(test.onShown).toHaveBeenCalledWith(expect.anything(), true)
    answerList([row('one')])
    await settle()
    expect(test.state()).toMatchObject({ selected: 'one', shown: { id: 'one' }, expected: null })
    expect([...test.state().seen]).toEqual(['one'])
    expect(test.api.labResult).not.toHaveBeenCalled()
    await wait(1000)
    expect(test.state().isJustShown).toBe(false)
    expect(test.spoken).toEqual([])
  })
  it('keeps showing a report that the server did not store', async () => {
    const test = setup()
    quick(test)
    await test.session.press(request)
    await settle()
    expect(test.state()).toMatchObject({ selected: '', shown: { id: '' }, expected: null })
  })
  it('does not take a list that was asked for before the report for one that has it', async () => {
    const test = setup()
    await settle()
    let answerOld!: (rows: LabResultSummary[]) => void
    test.api.labResults.mockReturnValueOnce(new Promise(done => { answerOld = done }))
    test.session.retryList()
    let answerNew!: (rows: LabResultSummary[]) => void
    test.api.labResults.mockReturnValueOnce(new Promise(done => { answerNew = done }))
    quick(test)
    await test.session.press(request)
    answerOld([])
    await settle()
    expect(test.state().expected).not.toBeNull()
    answerNew([row('one')])
    await settle()
    expect(test.state().shown?.id).toBe('one')
  })
  it('refuses a report of another revision', async () => {
    const test = setup()
    quick(test, report({ revision: 'r0' }))
    await test.session.press(request)
    expect(test.state()).toMatchObject({ error: 'Lab result returned for a different revision.', shown: null })
  })
  it('only joins the list when the shown result was used meanwhile', async () => {
    const test = setup()
    test.server.results = [row('old', { settings: { bench: 'other' }, waveform_sha256: 'w0' })]
    await settle()
    let answer!: (value: LabRunAnswer) => void
    test.api.labRunStart.mockReturnValue(new Promise(done => { answer = done }))
    const pressed = test.session.press(request)
    await settle()
    test.session.touch()
    test.server.results = [row('one'), ...test.server.results]
    answer({ report: report() })
    await pressed
    await settle()
    expect(test.state()).toMatchObject({ selected: 'old', results: [{ id: 'one' }, { id: 'old' }] })
    expect(test.state().seen.has('one')).toBe(false)
    expect(test.spoken).toEqual(['load-step, nominal is done. It is in Simulation results.'])
  })
})

describe('a longer run', () => {
  it('gets an entry, is asked for each second and shows its result in one step', async () => {
    const test = setup()
    test.server.results = [row('old')]
    await settle()
    await test.session.press(request)
    const id = lastId(test.api)
    expect(test.state()).toMatchObject({ starting: null, runs: [{ id }], lastStarted: id, selected: 'old' })
    const asked = test.api.labOpenRuns.mock.calls.length
    await wait(3000)
    expect(test.api.labOpenRuns.mock.calls.length).toBe(asked + 3)
    test.finish(id, 'new')
    const seen: string[] = []
    test.session.subscribe(() => { const { runs, results, shown, selected } = test.state(); seen.push(`${runs.length} ${results.length} ${shown?.id} ${selected}`) })
    await wait(1000)
    expect(seen.filter((text, index) => text !== seen[index - 1])).toEqual(['1 1 old old', '0 2 new new'])
    expect(test.state()).toMatchObject({ isJustShown: true, shown: { isFromRun: true }, detailError: '' })
    expect(test.state().becameResult.get(id)).toBe('new')
    expect(test.onShown).toHaveBeenLastCalledWith(expect.anything(), false)
    expect(test.spoken).toEqual(['load-step, nominal is being simulated.'])
  })
  it('leaves the shown result alone when it was used', async () => {
    const test = setup()
    test.server.results = [row('old')]
    await settle()
    await test.session.press(request)
    test.session.touch()
    test.finish(lastId(test.api), 'new')
    await wait(1000)
    expect(test.state()).toMatchObject({ runs: [], selected: 'old', shown: { id: 'old' }, results: [{ id: 'new' }, { id: 'old' }] })
    expect(test.state().seen.has('new')).toBe(false)
    expect(test.spoken.at(-1)).toBe('load-step, nominal is done. It is in Simulation results.')
  })
  it('is overtaken by the last press', async () => {
    const test = setup()
    test.server.results = [row('old')]
    await settle()
    await test.session.press(request)
    const first = lastId(test.api)
    await test.session.press({ ...request, settings: { ...settings, corner: 'hot' } })
    const second = lastId(test.api)
    test.finish(first, 'a')
    await wait(1000)
    expect(test.state().selected).toBe('old')
    test.finish(second, 'b')
    await wait(1000)
    expect(test.state().selected).toBe('b')
  })
  it('waits with its result until Lab is open again', async () => {
    const test = setup()
    test.server.results = [row('old')]
    await settle()
    await test.session.press(request)
    test.look({ isVisible: false })
    test.finish(lastId(test.api), 'new')
    const asked = test.api.labOpenRuns.mock.calls.length
    await wait(60_000)
    expect(test.api.labOpenRuns.mock.calls.length).toBe(asked)
    expect(test.state().selected).toBe('old')
    test.look({ isVisible: true })
    await settle()
    expect(test.state()).toMatchObject({ selected: 'new', shown: { id: 'new' } })
  })
  it.each(['a report', 'an entry'] as const)('holds what ends as %s while the answer finds Lab closed', async kind => {
    const test = setup()
    test.server.results = [row('old', { waveform_sha256: 'w0' })]
    await settle()
    let answer!: (value: LabRunAnswer) => void
    test.api.labRunStart.mockReturnValue(new Promise(done => { answer = done }))
    const pressed = test.session.press(request)
    await settle()
    test.look({ isVisible: false })
    test.server.results = [row('new'), ...test.server.results]
    answer(kind === 'a report' ? { report: report() } : { run: openRun({ id: lastId(test.api), state: 'done', result: 'new' }) })
    await pressed
    await settle()
    expect(test.state().selected).toBe('old')
    test.look({ isVisible: true })
    await settle()
    expect(test.state()).toMatchObject({ selected: 'new', shown: { id: 'new', isFromRun: true } })
    expect(test.state().seen.has('new')).toBe(true)
  })
  it('never switches to the result of somebody else, but shows it when there is none', async () => {
    const test = setup()
    test.server.runs = [openRun({ id: 'x', source: 'agent' })]
    await settle()
    expect(test.state()).toMatchObject({ selected: '', runs: [{ id: 'x' }] })
    test.finish('x', 'first')
    await wait(1000)
    expect(test.state()).toMatchObject({ selected: 'first', shown: { id: 'first' } })
    test.server.runs = [openRun({ id: 'y', source: 'agent' })]
    await wait(10_000)
    test.finish('y', 'second')
    await wait(1000)
    expect(test.state()).toMatchObject({ selected: 'first', runs: [], results: [{ id: 'second' }, { id: 'first' }] })
    expect(test.spoken).toEqual([])
  })
  it('stays on the list when an old answer does not know it yet', async () => {
    const test = setup()
    await settle()
    let answerOld!: (list: Awaited<ReturnType<LabRunSessionApi['labOpenRuns']>>) => void
    test.api.labOpenRuns.mockReturnValueOnce(new Promise(done => { answerOld = done }))
    await wait(10_000)
    await test.session.press(request)
    answerOld({ runs: [], max_seconds: 600, default_seconds: 600 })
    await settle()
    expect(test.state().runs).toHaveLength(1)
    expect(test.api.labOpenRun).not.toHaveBeenCalled()
  })
  it('goes without a trace when the server knows it no more', async () => {
    const test = setup()
    await settle()
    await test.session.press(request)
    test.server.runs = []
    await wait(1000)
    expect(test.state()).toMatchObject({ runs: [], error: '' })
  })
})

describe('coming back', () => {
  it('finds open runs after a reload and does not announce them, nor switch to their result', async () => {
    const test = setup()
    test.server.runs = [openRun({ id: 'mine' }), openRun({ id: 'gone', state: 'limit', ended: '2026-12-25T11:59:00Z', reason: { code: 'LIMIT', text: 'Ended.' } })]
    test.server.results = [row('old')]
    await settle()
    expect(test.state()).toMatchObject({ runs: [{ id: 'mine' }, { id: 'gone' }], selected: 'old', limitS: 600 })
    test.finish('mine', 'new')
    await wait(1000)
    expect(test.state().selected).toBe('old')
    expect(test.spoken).toEqual(['load-step, nominal is done. It is in Simulation results.'])
  })
  it('keeps the runs on another revision and never switches there', async () => {
    const test = setup()
    test.server.results = [row('two', { revision: 'r2' }), row('one')]
    await settle()
    await test.session.press(request)
    const id = lastId(test.api)
    test.look({ revision: 'r2' })
    expect(test.state()).toMatchObject({ revision: 'r2', shown: null, runs: [{ id }], selected: 'two' })
    await settle()
    test.finish(id, 'new')
    await wait(1000)
    expect(test.state()).toMatchObject({ selected: 'two', runs: [] })
  })
  it('lets Run be pressed again on returning to a revision, with the same id for the same settings', async () => {
    const test = setup()
    await settle()
    test.api.labRunStart.mockReturnValueOnce(new Promise(() => {}))
    void test.session.press(request)
    await settle()
    const id = lastId(test.api)
    test.look({ revision: 'r2' })
    test.look({ revision: 'r1' })
    expect(test.state().starting).toBeNull()
    await test.session.press(request)
    expect(lastId(test.api)).toBe(id)
  })
})

describe('a lost connection', () => {
  it('finds the run whose first request broke off', async () => {
    const test = setup()
    await settle()
    test.api.labRunStart.mockImplementationOnce(async (_, { id }) => { test.server.runs = [openRun({ id })]; return lost() })
    await test.session.press(request)
    expect(test.state()).toMatchObject({ error: '', starting: null, runs: [{ id: lastId(test.api) }] })
  })
  it('shows the error of a request that was never accepted', async () => {
    const test = setup()
    await settle()
    test.api.labRunStart.mockImplementationOnce(lost)
    await test.session.press(request)
    expect(test.state()).toMatchObject({ error: 'Failed to fetch', starting: null, runs: [] })
  })
  it('finds the result of a run that was over before the page could ask', async () => {
    const test = setup()
    test.server.results = [row('one', { waveform_sha256: 'w0' })]
    await settle()
    test.api.labRunStart.mockImplementationOnce(() => { test.server.results = [row('new', { created: '2026-12-25T12:00:01Z' }), ...test.server.results]; return lost() })
    await test.session.press(request)
    expect(test.state()).toMatchObject({ error: '', selected: 'new', shown: { id: 'new' } })
  })
  it('asks for 5 s, then says so, and clears the error when the run turns up', async () => {
    const test = setup()
    await settle()
    test.api.labRunStart.mockImplementationOnce(lost)
    test.api.labOpenRun.mockImplementation(lost)
    test.api.labOpenRuns.mockImplementation(lost)
    const pressed = test.session.press(request)
    await wait(4000)
    expect(test.state()).toMatchObject({ starting: { again: null }, error: '' })
    await wait(2000)
    await pressed
    expect(test.state()).toMatchObject({ starting: null, error: 'Failed to fetch' })
    const id = lastId(test.api)
    test.api.labOpenRuns.mockImplementation(async () => ({ runs: [openRun({ id })], max_seconds: 600, default_seconds: 600 }))
    await wait(10_000)
    expect(test.state()).toMatchObject({ error: '', runs: [{ id }], lastStarted: id })
    expect(test.spoken).toEqual(['load-step, nominal is being simulated.'])
  })
  it('uses the same id when the person presses again, so that nothing runs twice', async () => {
    const test = setup()
    await settle()
    test.api.labRunStart.mockImplementationOnce(lost)
    test.api.labOpenRun.mockImplementation(lost)
    const pressed = test.session.press(request)
    await wait(6000)
    await pressed
    const id = lastId(test.api)
    await test.session.press(request)
    expect(lastId(test.api)).toBe(id)
    expect(test.state()).toMatchObject({ error: '', runs: [{ id }] })
    await test.session.press({ ...request, settings: { ...settings, corner: 'hot' } })
    expect(lastId(test.api)).not.toBe(id)
  })
  it('says after 5 s that there is none, with the clock standing, and recovers', async () => {
    const test = setup()
    await settle()
    await test.session.press(request)
    const id = lastId(test.api)
    await wait(1000)
    test.api.labOpenRuns.mockImplementation(lost)
    await wait(5900)
    expect(test.state().isOffline).toBe(false)
    await wait(200)
    expect(test.state().isOffline).toBe(true)
    const clock = test.session.clockNow(id)
    await wait(5000)
    expect(test.session.clockNow(id)).toBe(clock)
    test.api.labOpenRuns.mockImplementation(async () => ({ runs: test.server.runs, max_seconds: 600, default_seconds: 600 }))
    await wait(1000)
    expect(test.state().isOffline).toBe(false)
  })
  it('notices a server that takes the request and says nothing', async () => {
    const test = setup()
    await settle()
    await test.session.press(request)
    test.api.labOpenRuns.mockImplementation(() => new Promise(() => {}))
    await wait(6100)
    expect(test.state().isOffline).toBe(true)
  })
  it('passes a lost sign-in on', async () => {
    const test = setup()
    await settle()
    const unauthorized = new ApiError(401, 'Unauthorized')
    test.api.labRunStart.mockRejectedValue(unauthorized)
    await test.session.press(request)
    expect(test.onError).toHaveBeenCalledWith(unauthorized)
    expect(test.state().error).toBe('')
  })
})

describe('pressing Run for something that is open', () => {
  it('points at the entry and starts nothing', async () => {
    const test = setup()
    test.server.runs = [openRun({ id: 'x' })]
    await settle()
    await test.session.press(request)
    expect(test.api.labRunStart).not.toHaveBeenCalled()
    expect(test.state()).toMatchObject({ starting: null, focusRequest: { id: 'x' }, announcement: 'load-step, nominal is already open below.' })
  })
  it('compares the points of a generator by asking for the complete run', async () => {
    const test = setup()
    const wave = { ...settings, gen_wave: 'points' }
    test.server.runs = [openRun({ id: 'x', settings: { ...wave, gen_points_count: 2, gen_points_sha256: 'd' } })]
    test.server.details.set('x', { run: openRun({ id: 'x', settings: { ...wave, gen_points: '0,0;1,1' } }) })
    await settle()
    await test.session.press({ revision: 'r1', settings: { ...wave, gen_points: '0,0;1,1' } })
    expect(test.api.labRunStart).not.toHaveBeenCalled()
    await test.session.press({ revision: 'r1', settings: { ...wave, gen_points: '0,0;1,2' } })
    expect(test.api.labRunStart).toHaveBeenCalledOnce()
  })
  it('ignores a second press before the answer', async () => {
    const test = setup()
    await settle()
    const first = test.session.press(request)
    await test.session.press({ ...request, settings: { ...settings, corner: 'hot' } })
    await first
    expect(test.api.labRunStart).toHaveBeenCalledOnce()
  })
})

describe('stop, time and starting again', () => {
  const limitRun = openRun({ id: 'old', state: 'limit', ended: '2026-12-25T11:59:00Z', needs_seconds: 1430, reason: { code: 'LIMIT', text: 'Ended.' } })
  it('says that it stops, then keeps the ended entry', async () => {
    const test = setup()
    await settle()
    await test.session.press(request)
    const id = lastId(test.api)
    const stopped = test.session.stop(id)
    expect(test.state().stopping.has(id)).toBe(true)
    await test.session.stop(id)
    await stopped
    expect(test.api.labRunStop).toHaveBeenCalledOnce()
    expect(test.state()).toMatchObject({ runs: [{ id, state: 'stopped' }] })
    expect(test.state().stopping.size).toBe(0)
    expect(test.spoken).toEqual(['load-step, nominal is being simulated.', 'load-step, nominal: stopped after 0:03'])
  })
  it('does not run again in the entry because of an answer that was on its way', async () => {
    const test = setup()
    await settle()
    await test.session.press(request)
    let answerOld!: (list: Awaited<ReturnType<LabRunSessionApi['labOpenRuns']>>) => void
    test.api.labOpenRuns.mockReturnValueOnce(new Promise(done => { answerOld = done }))
    await wait(1000)
    const before = test.server.runs
    await test.session.stop(lastId(test.api))
    answerOld({ runs: before, max_seconds: 600, default_seconds: 600 })
    await settle()
    expect(test.state().runs[0].state).toBe('stopped')
  })
  it('keeps stopping while the server has only taken note, and gives up on an error', async () => {
    const test = setup()
    await settle()
    await test.session.press(request)
    const id = lastId(test.api)
    test.api.labRunStop.mockImplementationOnce(async () => test.server.runs[0])
    await test.session.stop(id)
    expect(test.state().stopping.has(id)).toBe(true)
    await wait(1000)
    expect(test.state().stopping.has(id)).toBe(true)
    const other = setup()
    await settle()
    await other.session.press(request)
    other.api.labRunStop.mockImplementationOnce(lost)
    await other.session.stop(lastId(other.api))
    expect(other.state()).toMatchObject({ error: 'Failed to fetch' })
    expect(other.state().stopping.size).toBe(0)
  })
  it('raises a run and with it the project, at once', async () => {
    const test = setup()
    await settle()
    await test.session.press(request)
    const id = lastId(test.api)
    const raised = test.session.raise(id, 1800)
    await raised
    expect(test.api.labLimit).toHaveBeenCalledWith('board', { max_seconds: 1800, run: id }, expect.any(AbortSignal))
    expect(test.state()).toMatchObject({ limitS: 1800, runs: [{ max_seconds: 1800 }] })
    expect(test.spoken.at(-1)).toBe('The time limit is now 30 minutes.')
  })
  it('saves the limit of the project, or says why not', async () => {
    const test = setup()
    await settle()
    expect(await test.session.saveLimit(90)).toBe(true)
    expect(test.api.labLimit).toHaveBeenCalledWith('board', { max_seconds: 90 }, expect.any(AbortSignal))
    expect(test.state().limitS).toBe(90)
    test.api.labLimit.mockRejectedValue(new ApiError(400, 'max_seconds: must be a number'))
    expect(await test.session.saveLimit(30)).toBe(false)
    expect(test.state()).toMatchObject({ limitS: 90, error: 'max_seconds: must be a number' })
  })
  it('does not fall back to the limit of an answer that was on its way', async () => {
    const test = setup()
    await settle()
    let answerOld!: (list: Awaited<ReturnType<LabRunSessionApi['labOpenRuns']>>) => void
    test.api.labOpenRuns.mockReturnValueOnce(new Promise(done => { answerOld = done }))
    await wait(10_000)
    test.api.labOpenRuns.mockReturnValueOnce(new Promise(() => {}))
    await test.session.saveLimit(1800)
    const limits: (number | null)[] = []
    test.session.subscribe(() => limits.push(test.state().limitS))
    answerOld({ runs: [], max_seconds: 600, default_seconds: 600 })
    await wait(1000)
    expect(new Set(limits)).toEqual(new Set([1800]))
  })
  it('starts an ended run again with its own settings and more time, in its place', async () => {
    const test = setup()
    test.server.runs = [{ ...limitRun, settings: { bench: 'shortened' } }]
    test.server.details.set('old', { run: { ...limitRun, settings: { bench: 'complete' } } })
    await settle()
    await test.session.again('old', 1800)
    await settle()
    const id = lastId(test.api)
    expect(test.api.labRunStart).toHaveBeenCalledWith('board', { id, revision: 'r1', settings: { bench: 'complete' } }, 1, expect.any(AbortSignal))
    expect(test.api.labLimit.mock.calls.map(([, body]) => body)).toEqual([{ max_seconds: 1800, raise_only: true }])
    expect(test.api.labLimit.mock.invocationCallOrder[0]).toBeLessThan(test.api.labRunStart.mock.invocationCallOrder[0])
    expect(test.state().dismissed).toEqual(['old'])
    expect(test.state().successors.get('old')).toBe(id)
    expect(test.state().limitS).toBe(1800)
  })
  it('remembers the last 200 dismissed runs in this browser', async () => {
    const test = setup()
    test.session.dismiss('run-0', 'run-1')
    test.session.dismiss(...Array.from({ length: 200 }, (_, index) => `run-${index + 2}`))
    expect(test.state().dismissed).toHaveLength(200)
    expect(setup().state().dismissed).toEqual(test.state().dismissed)
    expect(test.state().dismissed[0]).toBe('run-2')
  })
  it('opens the report of a run that was not stored', async () => {
    const test = setup()
    test.server.results = [row('old')]
    const run = openRun({ id: 'big', state: 'done', report_until: '2026-12-26T12:00:00Z', reason: { code: 'NOT_STORED', text: '' } })
    test.server.runs = [run]
    test.server.details.set('big', { run, report: report() })
    await settle()
    await test.session.showUnstored('big')
    expect(test.state()).toMatchObject({ shown: { id: '', isFromRun: false }, selected: '', expected: null })
    await wait(10_000)
    expect(test.state().shown?.id).toBe('')
    test.server.details.set('big', { run })
    await test.session.showUnstored('big')
    expect(test.state().error).toBe('This result is no longer stored.')
  })
})

describe('the server refuses', () => {
  it('shows the text of a queue that is full', async () => {
    const test = setup()
    await settle()
    const text = '20 simulations of this project are waiting already. Stop some of them, or start this one later.'
    test.api.labRunStart.mockRejectedValue(new ApiError(409, text))
    await test.session.press(request)
    expect(test.state()).toMatchObject({ error: text, starting: null })
  })
})

describe('results that were on display', () => {
  it('are known in this browser from then on, however they came there', async () => {
    const test = setup()
    test.server.results = [row('first'), row('chosen'), row('other')]
    await settle()
    test.session.select('chosen')
    await settle()
    expect([...test.state().seen]).toEqual(['first', 'chosen'])
    expect([...setup().state().seen]).toEqual(['first', 'chosen'])
  })
  it('are kept beside those that another window has shown', async () => {
    const [one, two] = [setup(), setup()]
    for (const test of [one, two]) test.server.results = [row('a'), row('b')]
    await settle()
    one.session.select('b')
    two.session.select('c')
    await settle()
    expect([...setup().state().seen].sort()).toEqual(['a', 'b', 'c'])
  })
})

describe('choosing a result', () => {
  it('loads it, keeps the cached one while asking again, and tells of one that is gone', async () => {
    const test = setup()
    test.server.results = [row('a'), row('b')]
    await settle()
    expect(test.state().shown?.id).toBe('a')
    test.session.select('b')
    expect(test.state()).toMatchObject({ selected: 'b', shown: null, isDetailBusy: true })
    await settle()
    expect(test.state()).toMatchObject({ shown: { id: 'b', isFromRun: false }, isDetailBusy: false })
    test.api.labResult.mockImplementation(missing)
    test.session.select('a')
    expect(test.state().shown?.id).toBe('a')
    await settle()
    expect(test.state().detailError).toBe('This result is no longer stored. Showing the saved report only. Later fault notices could not be checked.')
    test.session.select('c')
    await settle()
    expect(test.state()).toMatchObject({ shown: null, detailError: 'This result is no longer stored.' })
  })
})

describe('after the page has left the project', () => {
  it('asks and changes nothing any more', async () => {
    const test = setup()
    await settle()
    await test.session.press(request)
    test.session.close()
    const asked = test.api.labOpenRuns.mock.calls.length, before = test.state()
    await wait(60_000)
    expect(test.api.labOpenRuns.mock.calls.length).toBe(asked)
    expect(test.state()).toBe(before)
  })
})

const old = () => row('old', { settings: { bench: 'other' }, waveform_sha256: 'w0' })
/** Lab with an older result on display. */
async function opened() {
  const test = setup()
  test.server.results = [old()]
  await settle()
  return test
}
/** Presses Run beside a run that is open, so that the list is asked for each second. The answer comes when the test gives it. */
async function pressBesideAnother(test: ReturnType<typeof setup>) {
  await test.session.press({ ...request, settings: { bench: 'long' } })
  let answer!: (value: LabRunAnswer) => void
  test.api.labRunStart.mockImplementationOnce((_, { id, ...sent }) => {
    test.server.runs = [openRun({ id, ...sent }), ...test.server.runs]
    return new Promise(done => { answer = done })
  })
  const pressed = test.session.press(request)
  await settle()
  const id = lastId(test.api)
  return { id, pressed, answer, hasEntry: () => test.state().runs.some(run => run.id === id) }
}

describe('a request that never answers', () => {
  it('for the results does not hold up the runs, and says so', async () => {
    const test = await opened()
    await test.session.press(request)
    test.api.labResults.mockImplementation(never)
    await wait(11_000)
    const asked = test.api.labOpenRuns.mock.calls.length
    await wait(20_000)
    expect(test.api.labOpenRuns.mock.calls.length - asked).toBeGreaterThanOrEqual(19)
    expect(test.state()).toMatchObject({ isOffline: false, listError: 'The server did not answer in time.' })
  })
  it('for one run is asked again', async () => {
    const test = await opened()
    await test.session.press(request)
    test.api.labOpenRun.mockImplementationOnce(never)
    test.finish(lastId(test.api), 'new')
    await wait(13_000)
    expect(test.state()).toMatchObject({ runs: [], selected: 'new' })
  })
  it('for the start ends when a list has named the run for two seconds', async () => {
    const test = await opened()
    test.api.labRunStart.mockImplementationOnce((_, { id, ...sent }) => { test.server.runs = [openRun({ id, ...sent })]; return never() })
    void test.session.press(request)
    await wait(10_000)
    expect(test.state()).toMatchObject({ starting: null, runs: [{ id: lastId(test.api) }], error: '' })
    await wait(20_000)
    expect(test.state()).toMatchObject({ runs: [{ id: lastId(test.api) }], error: '' })
  })
  it('for the start and what follows lets Run be pressed again', async () => {
    const test = await opened()
    test.api.labRunStart.mockImplementationOnce(never)
    test.api.labOpenRun.mockImplementation(never)
    void test.session.press(request)
    await wait(17_000)
    expect(test.state()).toMatchObject({ starting: null, error: 'The server did not answer in time.' })
  })
  it('for Stop gives the button back', async () => {
    const test = await opened()
    await test.session.press(request)
    test.api.labRunStop.mockImplementationOnce(never)
    void test.session.stop(lastId(test.api))
    await wait(14_000)
    expect(test.state().stopping.size).toBe(0)
  })
  it('leaves the start and Stop the time that the server waits by itself', async () => {
    const test = await opened()
    const slow = <T>(value: T, milliseconds: number) => new Promise<T>(done => { setTimeout(() => done(value), milliseconds) })
    test.api.labRunStart.mockImplementationOnce(() => slow({ report: report() }, 10_900))
    void test.session.press(request)
    await wait(10_950)
    expect(test.state().shown?.report.waveform_sha256).toBe('w1')
    await test.session.press({ ...request, settings: { bench: 'long' } })
    const run = test.server.runs[0]
    test.api.labRunStop.mockImplementationOnce(() => slow({ ...run, state: 'stopped', ended: '2026-12-25T12:00:30Z' }, 12_900))
    void test.session.stop(run.id)
    await wait(12_950)
    expect(test.state()).toMatchObject({ runs: [{ state: 'stopped' }], error: '' })
  })
  it('is given up, not only forgotten', async () => {
    const test = await opened()
    test.api.labResults.mockImplementation(never)
    test.session.retryList()
    const signal = test.api.labResults.mock.lastCall![1]!
    await wait(9999)
    expect(signal.aborted).toBe(false)
    await wait(1)
    expect(signal.aborted).toBe(true)
  })
})

describe('a run that arrives only once', () => {
  it('has no entry although a list names it in its first second', async () => {
    const test = await opened()
    const { id, pressed, answer, hasEntry } = await pressBesideAnother(test)
    await wait(1000)
    expect(hasEntry()).toBe(false)
    test.finish(id, 'w1')
    answer({ report: report() })
    await pressed
    await settle()
    const { shown } = test.state()
    expect(shown?.id).toBe('w1')
    test.session.touch()
    await wait(5000)
    expect(test.state().shown).toBe(shown)
    expect(test.onShown).toHaveBeenCalledOnce()
    expect(test.api.labOpenRun).not.toHaveBeenCalled()
    expect(test.spoken).toEqual(['long is being simulated.'])
  })
  it('loses its entry with the report when that comes late', async () => {
    const test = await opened()
    const { id, pressed, answer, hasEntry } = await pressBesideAnother(test)
    await wait(2000)
    expect(hasEntry()).toBe(true)
    test.finish(id, 'w1')
    answer({ report: report() })
    await pressed
    expect(hasEntry()).toBe(false)
    expect(test.state().shown?.report.waveform_sha256).toBe('w1')
    await wait(3000)
    expect(test.onShown).toHaveBeenCalledOnce()
  })
  it('does not go on because of a late first answer', async () => {
    const test = await opened()
    const { id, pressed, answer, hasEntry } = await pressBesideAnother(test)
    const before = test.server.runs[0]
    await wait(1000)
    test.finish(id, 'new')
    await wait(1000)
    expect(test.state()).toMatchObject({ selected: 'new', starting: null })
    answer({ run: before })
    await pressed
    await settle()
    expect(hasEntry()).toBe(false)
    await wait(3000)
    expect(test.onShown).toHaveBeenCalledOnce()
  })
  it('gets no entry from a list that was on its way when its report came', async () => {
    const test = await opened()
    const { id, pressed, answer, hasEntry } = await pressBesideAnother(test)
    await wait(1000)
    let answerOld!: (list: Awaited<ReturnType<LabRunSessionApi['labOpenRuns']>>) => void
    test.api.labOpenRuns.mockReturnValueOnce(new Promise(done => { answerOld = done }))
    await wait(1000)
    const runs = test.server.runs
    test.finish(id, 'w1')
    answer({ report: report() })
    await pressed
    answerOld({ runs, max_seconds: 600, default_seconds: 600 })
    await settle()
    expect(hasEntry()).toBe(false)
  })
  it.each(['its report', 'its end'] as const)('is shown once when %s comes first and the other one is on its way', async first => {
    const test = await opened()
    const { id, pressed, answer } = await pressBesideAnother(test)
    await wait(1000)
    test.finish(id, 'w1')
    let answerResults!: () => void
    const { results } = test.server
    test.api.labResults.mockReturnValueOnce(new Promise(done => { answerResults = () => done(results) }))
    await wait(1000)
    if (first === 'its end') {
      answerResults()
      await settle()
    }
    answer({ report: report() })
    await pressed
    answerResults()
    await wait(3000)
    expect(test.state().selected).toBe('w1')
    expect(test.onShown).toHaveBeenCalledOnce()
    expect(test.spoken).toEqual(['long is being simulated.'])
  })
  it('is not lost when the first answer already names a result that cannot be read yet', async () => {
    const test = await opened()
    test.api.labRunStart.mockImplementationOnce(async (_, { id }) => {
      test.server.results = [row('new'), old()]
      return { run: openRun({ id, state: 'done', result: 'new' }) }
    })
    test.api.labResults.mockImplementationOnce(lost)
    await test.session.press(request)
    await wait(12_000)
    expect(test.state()).toMatchObject({ runs: [], shown: { id: 'new', isFromRun: true } })
  })
  it('stays ended when an older answer still has it open', async () => {
    const test = await opened()
    const { id, pressed, answer } = await pressBesideAnother(test)
    const before = test.server.runs[0]
    await wait(2000)
    await test.session.stop(id)
    answer({ run: before })
    await pressed
    expect(test.state().runs.find(run => run.id === id)?.state).toBe('stopped')
  })
  it('keeps its entry until its result can be read', async () => {
    const test = await opened()
    await test.session.press(request)
    const id = lastId(test.api)
    test.finish(id, 'new')
    test.api.labRunStop.mockImplementationOnce(async () => test.server.details.get(id)!.run)
    test.api.labResults.mockImplementationOnce(lost)
    await test.session.stop(id)
    expect(test.state().runs).toMatchObject([{ id, state: 'running' }])
    await wait(2000)
    expect(test.state()).toMatchObject({ runs: [], selected: 'new' })
  })
})

describe('Run again', () => {
  const stopped = openRun({ state: 'stopped', started: null, ended: '2026-12-25T11:59:59Z', reason: { code: 'STOPPED', text: '' } })
  async function openedWithEnded() {
    const test = setup()
    test.server.results = [old()]
    test.server.runs = [stopped]
    await settle()
    return test
  }
  it('that ends within a second gives its place to the result, and is not pressed twice', async () => {
    const test = await openedWithEnded()
    let answerList!: (rows: LabResultSummary[]) => void
    test.api.labRunStart.mockResolvedValue({ report: report() })
    test.api.labResults.mockReturnValueOnce(new Promise(done => { answerList = done }))
    await test.session.again(stopped.id, null)
    expect(test.state().dismissed).toEqual([])
    await test.session.again(stopped.id, null)
    expect(test.api.labRunStart).toHaveBeenCalledOnce()
    answerList([row('new'), old()])
    await settle()
    const id = lastId(test.api)
    expect(test.state().dismissed).toEqual([stopped.id])
    expect(test.state().successors.get(stopped.id)).toBe(id)
    expect(test.state().becameResult.get(id)).toBe('new')
  })
  it('has raised the limit before it starts, also when it ends within a second', async () => {
    const test = await openedWithEnded()
    const limitsAtStart: number[] = []
    test.api.labRunStart.mockImplementation(async () => {
      limitsAtStart.push(test.server.limitS)
      return { report: report() }
    })
    await test.session.again(stopped.id, 1800)
    await settle()
    expect(limitsAtStart).toEqual([1800])
    expect(test.state()).toMatchObject({ limitS: 1800, dismissed: [stopped.id], error: '' })
  })
  it.each([['the server refuses it', refused, 'Refused.'], ['there is no connection', lost, 'Failed to fetch']] as const)('starts nothing when the limit cannot be raised because %s', async (_, answer, error) => {
    const test = await openedWithEnded()
    test.api.labLimit.mockImplementationOnce(() => answer())
    await test.session.again(stopped.id, 1800)
    await settle()
    expect(test.api.labRunStart).not.toHaveBeenCalled()
    expect(test.state()).toMatchObject({ starting: null, limitS: 600, dismissed: [], runs: [{ id: stopped.id }] })
    expect(test.state().error).toBe(error)
  })
  it('keeps the raised limit when its start is refused', async () => {
    const test = await openedWithEnded()
    test.api.labRunStart.mockImplementation(() => refused())
    await test.session.again(stopped.id, 1800)
    await settle()
    expect(test.state()).toMatchObject({ limitS: 1800, error: 'Refused.', dismissed: [], runs: [{ id: stopped.id }] })
  })
  it('gets its time also when only the list tells of the run', async () => {
    const test = await openedWithEnded()
    test.api.labRunStart.mockImplementationOnce((_, { id, ...sent }) => { test.server.runs = [openRun({ id, ...sent }), stopped]; return never() })
    void test.session.again(stopped.id, 1800)
    await wait(11_000)
    expect(test.state()).toMatchObject({ dismissed: [stopped.id], limitS: 1800, starting: null })
    expect(test.api.labLimit).toHaveBeenCalledOnce()
  })
})

describe('a press that the server refuses', () => {
  const other = { ...request, settings: { bench: 'x' } }
  it.each([400, 409])('with %i leaves the press before it the last one', async status => {
    const test = await opened()
    await test.session.press(request)
    const id = lastId(test.api)
    test.api.labRunStart.mockImplementationOnce(() => refused(status))
    await test.session.press(other)
    test.finish(id, 'new')
    await wait(1000)
    expect(test.state().selected).toBe('new')
  })
  it.each(['before', 'during'] as const)('does not undo a use of the result %s it', async when => {
    const test = await opened()
    await test.session.press(request)
    const id = lastId(test.api)
    if (when === 'before') test.session.touch()
    test.api.labRunStart.mockImplementationOnce(() => { if (when === 'during') test.session.touch(); return refused() })
    await test.session.press(other)
    test.finish(id, 'new')
    await wait(1000)
    expect(test.state().selected).toBe('old')
  })
  it('shows the result that came while it had no answer', async () => {
    const test = await opened()
    await test.session.press(request)
    const id = lastId(test.api)
    let refuse!: (error: Error) => void
    test.api.labRunStart.mockImplementationOnce(() => new Promise((_, no) => { refuse = no }))
    const pressed = test.session.press(other)
    test.finish(id, 'new')
    await wait(1000)
    expect(test.state().selected).toBe('old')
    refuse(new ApiError(400, 'Refused.'))
    await pressed
    await settle()
    expect(test.state()).toMatchObject({ selected: 'new', shown: { id: 'new' }, error: 'Refused.' })
  })
  it.each([['got no answer', lost], ['met an error of the server', () => refused(500)]])('counts when it only %s', async (_, answer) => {
    const test = await opened()
    await test.session.press(request)
    const id = lastId(test.api)
    test.api.labRunStart.mockImplementationOnce(answer)
    await test.session.press(other)
    test.finish(id, 'new')
    await wait(1000)
    expect(test.state().selected).toBe('old')
  })
  it('says why only on the revision where it was pressed', async () => {
    const test = await opened()
    let refuse!: (error: Error) => void
    test.api.labRunStart.mockImplementationOnce(() => new Promise((_, no) => { refuse = no }))
    const pressed = test.session.press(request)
    await settle()
    test.look({ revision: 'r2' })
    refuse(new ApiError(400, 'Refused.'))
    await pressed
    expect(test.state().error).toBe('')
  })
})

describe('results that come while Lab is being left', () => {
  it.each([['mine', 'theirs'], ['theirs', 'mine']])('%s, then %s: the person’s own is shown on coming back', async (...order) => {
    const test = setup()
    await settle()
    await test.session.press(request)
    const ids: Record<string, string> = { mine: lastId(test.api), theirs: 'c'.repeat(32) }
    test.server.runs = [...test.server.runs, openRun({ id: ids.theirs, source: 'agent', settings: { bench: 'ripple' } })]
    await wait(1000)
    const answers: (() => void)[] = []
    test.api.labResults.mockImplementation(() => new Promise(done => { answers.push(() => done(test.server.results)) }))
    for (const name of order) {
      test.finish(ids[name], name)
      await wait(1000)
    }
    test.look({ isVisible: false })
    answers.forEach(answer => answer())
    await settle()
    test.api.labResults.mockImplementation(async () => test.server.results)
    test.look()
    await settle()
    expect(test.state().shown?.id).toBe('mine')
  })
})

describe('a report on a slow line', () => {
  /** The run has ended, its result is in the list, and its report is still on its way. */
  async function whileItComes(test: ReturnType<typeof setup>) {
    let give!: () => void
    test.api.labResult.mockImplementation((_, id) => id === 'new' ? new Promise(done => { give = () => done(stored(id)) }) : Promise.resolve(stored(id)))
    await test.session.press(request)
    const id = lastId(test.api)
    test.finish(id, 'new')
    await wait(4000)
    return { id, give: async () => { give(); await settle() }, asked: () => test.api.labResult.mock.calls.filter(([, result]) => result === 'new').length }
  }
  it('does not keep the result from the list, and is shown when it is there', async () => {
    const test = await opened()
    const { id, give, asked } = await whileItComes(test)
    expect(test.state()).toMatchObject({ runs: [], results: [{ id: 'new' }, { id: 'old' }], selected: 'old', shown: { id: 'old' } })
    expect(test.state().becameResult.get(id)).toBe('new')
    await wait(20_000)
    await give()
    expect(test.state()).toMatchObject({ selected: 'new', shown: { id: 'new', isFromRun: true, sent: settings }, isJustShown: true })
    expect(asked()).toBe(1)
  })
  it('replaces nothing that was used meanwhile, and says where the result is', async () => {
    const test = await opened()
    const { give } = await whileItComes(test)
    test.session.touch()
    await give()
    expect(test.state().shown?.id).toBe('old')
    expect(test.spoken.at(-1)).toContain('It is in Simulation results.')
  })
  it('is asked for once when the person opens the result meanwhile, and not announced', async () => {
    const test = await opened()
    const { give, asked } = await whileItComes(test)
    test.session.select('new')
    const before = test.spoken.length
    await give()
    expect(test.state()).toMatchObject({ selected: 'new', shown: { id: 'new' }, isDetailBusy: false })
    expect([asked(), test.spoken.length]).toEqual([1, before])
  })
  it('is asked for once when it is the first result', async () => {
    const test = setup()
    const { give, asked } = await whileItComes(test)
    await give()
    expect(test.state()).toMatchObject({ selected: 'new', shown: { id: 'new' }, isDetailBusy: false })
    expect(asked()).toBe(1)
  })
})

describe('an answer to a start that is cut in the middle', () => {
  afterEach(() => { vi.restoreAllMocks() })
  it('finds the run at once and shows no error', async () => {
    const test = await opened()
    test.api.labRunStart.mockImplementationOnce((...sent) => {
      const { id, ...body } = sent[1]
      test.server.runs = [openRun({ id, ...body })]
      const cut = new ReadableStream({ start: controller => { controller.enqueue(new TextEncoder().encode('{"run":')); controller.error(new TypeError('terminated')) } })
      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(new Response(cut, { status: 202 }))
      return createApi('').labRunStart(...sent)
    })
    await test.session.press(request)
    await settle()
    expect(test.state()).toMatchObject({ runs: [{ id: lastId(test.api) }], starting: null, error: '' })
  })
})

describe('runs of the emulated chip', () => {
  const progress = { progress: 0.34, reached: { axis: 's', value: 412, end: 1200 } }
  it('are asked for each second and announced while Circuit is not open, and no results are', async () => {
    const test = setup({ showsResults: false })
    await settle()
    expect(test.api.labResults).not.toHaveBeenCalled()
    test.server.firmware = [chipRun(progress)]
    await wait(10_000)
    expect(test.state()).toMatchObject({ firmware: [{ id: 'fw-one' }], places: 7, runs: [] })
    expect(test.spoken).toEqual(['Recorded start, 1200 s, is being emulated.'])
    const asked = test.api.labOpenRuns.mock.calls.length
    await wait(1000)
    expect(test.api.labOpenRuns.mock.calls.length).toBe(asked + 1)
  })
  it('keeps the result of a simulation for the return to Circuit', async () => {
    const test = setup()
    await settle()
    await test.session.press(request)
    const id = lastId(test.api)
    test.look({ showsResults: false })
    test.finish(id, 'one')
    await wait(1000)
    expect(test.state().shown).toBeNull()
    test.look()
    await settle()
    expect(test.state().shown?.id).toBe('one')
  })
  const ended = (more: Parameters<typeof chipRun>[0]) => chipRun({ ...progress, ended: '2026-12-25T12:10:00Z', ...more })
  async function firmwareAwaitingDetail() {
    const test = setup({ showsResults: false })
    test.server.firmware = [chipRun(progress)]
    await settle()
    const done = ended({ state: 'done', progress: 1 })
    test.api.firmwareRunStatus.mockImplementationOnce(never).mockImplementationOnce(lost).mockImplementationOnce(() => refused(500))
    test.server.firmware = []
    test.server.details.set('fw-one', { run: done })
    const seen: boolean[] = []
    test.session.subscribe(() => { const { firmware, endedFirmware } = test.state(); seen.push(firmware.some(run => run.state === 'running') !== endedFirmware.has('one')) })
    return { test, seen }
  }
  it('keeps the running entry while the detail cannot be retrieved', async () => {
    const { test } = await firmwareAwaitingDetail()
    await wait(10_500)
    expect(test.state().firmware).toMatchObject([{ id: 'fw-one', state: 'running' }])
    expect(test.state().endedFirmware.has('one')).toBe(false)
  })
  it('replaces the running entry with its ended row in one step', async () => {
    const { test, seen } = await firmwareAwaitingDetail()
    await wait(14_500)
    expect(test.state().endedFirmware.get('one')).toMatchObject({ status: 'unknown', work: { state: 'done' } })
    expect(test.state().becameResult.get('fw-one')).toBe('one')
    expect(test.spoken.at(-1)).toBe('Recorded start, 1200 s, is done.')
    expect(seen).not.toContain(false)
  })
  it('retains the ended row after the running entry leaves the list', async () => {
    const { test } = await firmwareAwaitingDetail()
    await wait(17_500)
    expect(test.state().firmware).toEqual([])
    expect(test.state().endedFirmware.has('one')).toBe(true)
  })
  it('is known by its own detail only until the list of ended runs has it', async () => {
    const test = setup({ showsResults: false })
    await settle()
    const end = (id: string) => test.session.follow(detailOf(ended({ id: `fw-${id}`, state: 'done', firmware: { run: id } }))!, { comesIntoView: false, takesFocus: false })
    end('one')
    test.session.showsFirmware('one')
    Array.from({ length: 21 }, (_, index) => end(`n${index}`))
    expect([...test.state().endedFirmware.keys()]).toEqual(['one', ...Array.from({ length: 20 }, (_, index) => `n${index + 1}`)])
    const listed = [...test.state().endedFirmware.values()].slice(1)
    test.session.firmwareListed({ listed, revision: 'other' })
    expect([...test.state().endedFirmware.keys()]).toEqual(['one'])
    test.session.firmwareListed({ listed, revision: 'r1' })
    expect(test.state().endedFirmware.size).toBe(0)
  })
  it('leaves the list when the server says that it has it no more, though no list would name it', async () => {
    const test = setup({ showsResults: false })
    await settle()
    const older = (id: string) => ({ ...detailOf(ended({ id: `fw-${id}`, state: 'done', firmware: { run: id } }))!, revision: 'older' })
    for (const id of ['gone', 'kept']) test.session.follow(older(id), { comesIntoView: false, takesFocus: false })
    test.session.showsFirmware('gone')
    const answered = async () => { test.session.firmwareListed({ listed: [], revision: 'r1' }); await settle(); return [...test.state().endedFirmware.keys()] }
    test.api.firmwareRunStatus.mockImplementation(() => refused(500))
    expect(await answered()).toEqual(['gone', 'kept'])
    test.api.firmwareRunStatus.mockImplementation(async (_, id) => id === 'gone' ? missing() : older(id)).mockClear()
    expect(await answered()).toEqual(['gone', 'kept'])
    expect(test.api.firmwareRunStatus).not.toHaveBeenCalled()
    await wait(30_000)
    expect(await answered()).toEqual(['kept'])
  })
  it('ends the same way when the list still names it, and says why', async () => {
    const test = setup({ showsResults: false })
    test.server.firmware = [chipRun(progress)]
    await settle()
    test.server.firmware = [ended({ state: 'limit', reason: { code: 'LIMIT', text: 'The 10 minute limit ended it.' } })]
    await wait(1000)
    expect(test.state().firmware).toMatchObject([{ state: 'limit' }])
    expect(test.spoken.at(-1)).toBe('Recorded start, 1200 s: the 10 minute limit ended it.')
    await wait(3000)
    expect(test.api.firmwareRunStatus).toHaveBeenCalledTimes(1)
  })
  it('is stopped and gets more time like a simulation', async () => {
    const test = setup({ showsResults: false })
    test.server.firmware = [chipRun(progress)]
    await settle()
    await test.session.raise('fw-one', 1800)
    expect(test.api.labLimit).toHaveBeenLastCalledWith('board', { max_seconds: 1800, run: 'fw-one' }, expect.any(AbortSignal))
    expect(test.state()).toMatchObject({ limitS: 1800, firmware: [{ max_seconds: 1800 }] })
    const stopped = chipRun({ ...progress, state: 'stopped', reason: { code: 'STOPPED', text: 'Stopped.' } })
    test.api.labRunStop.mockImplementationOnce(async () => { test.server.firmware = [stopped]; return stopped })
    const pressed = test.session.stop('fw-one')
    expect(test.state().stopping.has('fw-one')).toBe(true)
    await pressed
    await settle()
    expect(test.state()).toMatchObject({ firmware: [{ state: 'stopped' }] })
    expect(test.state().stopping.size).toBe(0)
    expect(test.state().endedFirmware.has('one')).toBe(true)
  })
  const accepted: FirmwareRun = { ...detailOf(chipRun({ state: 'waiting', started: null }))!, work: undefined }
  const inView = { comesIntoView: true, takesFocus: false }
  it('has its entry with the answer to the start, though no other request is answered', async () => {
    const test = setup({ showsResults: false })
    await settle()
    test.api.labOpenRuns.mockImplementation(never)
    test.session.follow(accepted, { comesIntoView: true, takesFocus: true })
    expect(test.state()).toMatchObject({
      firmware: [{ id: 'fw-one', state: 'waiting', waits_for: null, mine: true, source: 'page', max_seconds: 600, firmware: { run: 'one', kind: 'start', end_ns: 1200e9 } }],
      lastStarted: 'fw-one', focusRequest: { id: 'fw-one' },
    })
    await wait(4000)
    expect(test.state().firmware).toHaveLength(1)
  })
  it('is not taken away by a list that was asked for before the start, nor put back to waiting by the start', async () => {
    const test = setup({ showsResults: false })
    await settle()
    let answerOld!: () => void
    test.api.labOpenRuns.mockImplementationOnce(() => new Promise(done => { answerOld = () => done({ runs: [], firmware: [], max_seconds: 600, default_seconds: 600 }) }))
    await wait(10_000)
    test.server.firmware = [chipRun(progress)]
    test.session.follow(accepted, inView)
    answerOld()
    await settle()
    expect(test.state().firmware).toMatchObject([{ id: 'fw-one', state: 'running' }])
    test.session.follow(accepted, inView)
    expect(test.state().firmware).toMatchObject([{ state: 'running' }])
  })
  it('becomes a row when it was over before a list could name it', async () => {
    const test = setup({ showsResults: false })
    await settle()
    test.server.details.set('fw-one', { run: ended({ state: 'done' }) })
    test.session.follow(accepted, inView)
    expect(test.state().firmware).toMatchObject([{ state: 'waiting' }])
    await settle()
    expect(test.state().endedFirmware.has('one')).toBe(true)
  })
  it.each<[string, () => FirmwareRun]>([
    ['still at work, because only the list missed it', () => detailOf(chipRun(progress))!],
    ['another run', () => ({ ...detailOf(ended({ state: 'done' }))!, id: 'other' })],
  ])('does not end because its detail is %s', async (_, detail) => {
    const test = setup({ showsResults: false })
    await settle()
    test.api.firmwareRunStatus.mockImplementation(async () => detail())
    test.session.follow(accepted, inView)
    await wait(3000)
    expect(test.state().firmware).toHaveLength(1)
    expect(test.state().endedFirmware.size).toBe(0)
  })
  it('is taken as far as it is when it was found only later', async () => {
    const test = setup({ showsResults: false })
    await settle()
    test.api.labOpenRuns.mockImplementation(never)
    test.session.follow(detailOf(chipRun(progress))!, inView)
    expect(test.state().firmware).toMatchObject([{ state: 'running', progress: 0.34 }])
    const over = { ...detailOf(ended({ id: 'fw-two', state: 'done', firmware: { run: 'two' } }))! }
    test.session.follow(over, inView)
    expect(test.state().endedFirmware.get('two')).toBe(over)
    expect(test.state().firmware.find(({ id }) => id === 'fw-two')).toMatchObject({ state: 'done' })
  })
  it('leaves view and focus alone when something else was chosen since', async () => {
    const test = setup({ showsResults: false })
    await settle()
    test.session.follow(accepted, { comesIntoView: false, takesFocus: false })
    expect(test.state()).toMatchObject({ firmware: [{ id: 'fw-one' }], lastStarted: '', focusRequest: null })
  })
  it('is announced when it was started here before the first list came', async () => {
    const test = setup({ isVisible: false })
    test.api.labOpenRuns.mockImplementationOnce(never)
    test.look({ isVisible: true, showsResults: false })
    test.server.firmware = [chipRun()]
    test.session.follow(accepted, inView)
    await settle()
    expect(test.spoken).toEqual(['Recorded start, 1200 s, is being emulated.'])
  })
  it('points at one that is open already', async () => {
    const test = setup({ showsResults: false })
    await settle()
    test.session.pointAt(chipRun())
    expect(test.state().focusRequest).toEqual({ id: 'fw-one' })
    expect(test.spoken).toEqual(['Recorded start, 1200 s, is already open.'])
  })
  it('goes when the server knows it no more, and stays while nobody answers', async () => {
    const test = setup({ showsResults: false })
    test.server.firmware = [chipRun(progress)]
    await settle()
    test.server.firmware = []
    test.api.firmwareRunStatus.mockImplementation(lost)
    await wait(2000)
    expect(test.state().firmware).toHaveLength(1)
    test.api.firmwareRunStatus.mockImplementation(missing)
    await wait(1000)
    expect(test.state().firmware).toEqual([])
  })
})
