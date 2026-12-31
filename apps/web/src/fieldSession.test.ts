import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, createApi, NetworkError } from './api'
import type { FieldAnswer, FieldOptions, FieldRunState, FieldSummary, FieldTrace } from './fieldApi'
import { parseFieldData, type FieldData } from './fieldData'
import { createFieldSession, type FieldSessionApi } from './fieldSession'
import { plainHeader, TestFile } from './fieldTestFile'

const file = new TestFile()
const axis = file.add('f4', [3], [0, 1, 2])
const current = file.add('f4', [1, 3], [1, 2, 3])
const voltage = file.add('f4', [1, 3], [1, 2, 3])
const volume = (values: number[]) => ({
  origin_mm: [0, 0], pitch_mm: 1, size: [1, 1], heights_mm: [0.5],
  values: file.add('f4', [1, 1, 1, 1, 3], values),
})
const fieldFile = file.pack({ ...plainHeader, axis: { unit: 's', values: axis },
  bases: { current: { coefficients: current }, voltage: { coefficients: voltage } },
  magnetic: volume([3, 4, 0]), electric: volume([0, 0, 2]),
})
const parsed = parseFieldData(fieldFile)
if (!parsed.ok) throw new Error(parsed.error)
const readable = parsed.data
const samples = { x: Float64Array.of(0), values: Float32Array.of(5), imaginary: null }

const answer = (state: FieldRunState, more: Partial<FieldAnswer> = {}): FieldAnswer =>
  ({ state, code: null, reason: null, ended_by: null, needs_seconds: null, elapsed_s: null, progress: 0, limit_s: 600, project_limit_s: 600, ahead: null, options: {}, summary: null, data_id: state === 'ready' ? 'data 1' : null, ...more })
const pad = (id: string): FieldTrace => ({ id, label: id, unit: 'V', net: 'V5', ref: 'J2', pad: '1', report_name: null, default: null, points: 1, complex: false })

function setup(states: FieldAnswer[] = [answer('ready')]) {
  const queue = [...states]
  const next = () => Promise.resolve(queue.length > 1 ? queue.shift()! : queue[0])
  const api = {
    labFields: vi.fn<FieldSessionApi['labFields']>(next),
    labFieldsRun: vi.fn<FieldSessionApi['labFieldsRun']>(next),
    labFieldsStop: vi.fn<FieldSessionApi['labFieldsStop']>(next),
    labLimit: vi.fn<FieldSessionApi['labLimit']>(async (_, { max_seconds }) => ({ max_seconds })),
    labFieldsData: vi.fn<FieldSessionApi['labFieldsData']>(async () => fieldFile),
    labTraces: vi.fn<FieldSessionApi['labTraces']>(async () => ({ traces: [pad('v:J2.1')], moments: [] })),
    labTrace: vi.fn<FieldSessionApi['labTrace']>(async () => samples),
  }
  const onError = vi.fn()
  const prepare = vi.fn(async (_: FieldData) => {})
  return { api, onError, prepare, session: createFieldSession(api, 'board', onError, prepare) }
}
function setupLoading() {
  let failData!: () => void
  const all = setup()
  all.api.labFieldsData.mockReturnValueOnce(new Promise((_, reject) => { failData = () => reject(new ApiError(404, 'Not found')) }))
  return { ...all, failData: () => failData() }
}
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}
const aSignal = expect.any(AbortSignal)
const never = () => new Promise<never>(() => {})
const wait = (milliseconds: number) => vi.advanceTimersByTimeAsync(milliseconds)
const settle = () => vi.advanceTimersByTimeAsync(0)

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('asking for the state', () => {
  it('asks each second while waiting, recording and calculating, then loads the data and stops', async () => {
    const { api, session } = setup([answer('waiting'), answer('recording'), answer('calculating', { progress: 0.4, elapsed_s: 12 }), answer('ready', { progress: 1 })])
    session.select('one')
    expect(session.get().state).toBeNull()
    await settle()
    expect(session.get()).toMatchObject({ state: 'waiting', tracesState: 'loading' })
    await vi.advanceTimersByTimeAsync(999)
    expect(api.labFields).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1001)
    expect(session.get()).toMatchObject({ state: 'calculating', progress: 0.4, elapsedS: 12, traces: [pad('v:J2.1')], tracesState: 'ready' })
    expect(api.labFieldsData).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.labFields).toHaveBeenCalledTimes(4)
    expect(api.labTraces).toHaveBeenCalledTimes(1)
    expect(session.get()).toMatchObject({ state: 'ready', shown: { data: readable } })
  })

  it.each(['ready', 'failed', 'refused', 'none'] as const)('does not ask again in state %s', async state => {
    const { api, session } = setup([answer(state, { code: 'NOT_ROUTED', reason: 'Not routed.' })])
    session.select('one')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.labFields).toHaveBeenCalledTimes(1)
    expect(session.get()).toMatchObject({ state, code: 'NOT_ROUTED', reason: 'Not routed.' })
  })

  it('waits while the page is hidden', async () => {
    const page = { hidden: true }
    vi.stubGlobal('document', page)
    const { api, session } = setup([answer('calculating')])
    session.select('one')
    await vi.advanceTimersByTimeAsync(10_000)
    expect(api.labFields).toHaveBeenCalledTimes(1)
    page.hidden = false
    await vi.advanceTimersByTimeAsync(1000)
    expect(api.labFields).toHaveBeenCalledTimes(2)
  })

  it('tries again after a lost connection and says why another request failed', async () => {
    const { api, session } = setup()
    api.labFields.mockRejectedValueOnce(new NetworkError('offline'))
    session.select('one')
    await vi.advanceTimersByTimeAsync(4999)
    expect(session.get().state).toBeNull()
    await vi.advanceTimersByTimeAsync(1)
    expect(session.get().state).toBe('ready')
    api.labFields.mockRejectedValueOnce(new ApiError(404, 'Not found'))
    session.select('gone')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(session.get()).toMatchObject({ state: 'failed', reason: 'Not found', shown: null })
    expect(api.labFields).toHaveBeenCalledTimes(3)
  })

  it('asks again when the server cannot tell the state for a moment', async () => {
    const { api, session } = setup()
    api.labFields.mockRejectedValueOnce(new ApiError(409, 'Request could not be completed'))
    session.select('one')
    await settle()
    expect(session.get().state).toBe('failed')
    await vi.advanceTimersByTimeAsync(5000)
    expect(session.get()).toMatchObject({ state: 'ready', shown: { data: readable }, tracesState: 'ready' })
  })
})

describe('a request that never answers', () => {

  it('does not end the asking for the state', async () => {
    const { api, onError, session } = setup([answer('calculating', { progress: 0.4 }), answer('ready')])
    session.select('one')
    await settle()
    api.labFields.mockImplementationOnce(never)
    await wait(1000 + 10_000)
    expect(session.get()).toMatchObject({ state: 'calculating', progress: 0.4 })
    await wait(5000)
    expect(session.get()).toMatchObject({ state: 'ready', shown: { data: readable } })
    expect(onError).not.toHaveBeenCalled()
  })

  it('is aborted after 10 seconds', async () => {
    const { api, session } = setup()
    api.labFields.mockImplementationOnce(never)
    session.select('one')
    const signal = api.labFields.mock.lastCall![2]!
    await wait(9999)
    expect(signal.aborted).toBe(false)
    await wait(1)
    expect(signal.aborted).toBe(true)
  })

  it('does not disturb the result that is open by then', async () => {
    const { api, session } = setup([answer('refused')])
    api.labFields.mockImplementationOnce(never)
    session.select('one')
    session.select('two')
    await wait(60_000)
    expect(session.get()).toMatchObject({ result: 'two', state: 'refused' })
    expect(api.labFields).toHaveBeenCalledTimes(2)
  })

  it('starts a calculation by itself only once, and then shows what the server knows', async () => {
    const { api, onError, session } = setup([answer('none'), answer('calculating')])
    api.labFieldsRun.mockImplementation(never)
    session.allowStart(true)
    session.select('one')
    await wait(10_000)
    expect(session.get().state).toBe('calculating')
    expect(api.labFieldsRun).toHaveBeenCalledTimes(1)
    expect(onError).not.toHaveBeenCalled()
  })

  it('says so when it was to start or stop a calculation, and goes on asking', async () => {
    const { api, onError, session } = setup([answer('calculating')])
    session.select('one')
    await settle()
    for (const [act, request] of [[() => session.calculate({ detail: 'fine' }), api.labFieldsRun], [() => session.stop(), api.labFieldsStop]] as const) {
      onError.mockClear()
      request.mockImplementationOnce(never)
      act()
      await wait(9999)
      expect(onError).not.toHaveBeenCalled()
      const asked = api.labFields.mock.calls.length
      await wait(1)
      expect(onError).toHaveBeenCalledExactlyOnceWith(expect.any(NetworkError))
      expect(session.get().isStopping).toBe(false)
      await wait(1000)
      expect(api.labFields.mock.calls.length).toBe(asked + 2)
    }
  })

  it('finds a calculation that the server starts long after the request was given up', async () => {
    const { api, session } = setup([answer('none', { code: 'STOPPED' })])
    api.labFieldsRun.mockImplementationOnce(never)
    session.select('one')
    await settle()
    session.calculate()
    await wait(10_000 + 100_000)
    expect(session.get().state).toBe('none')
    api.labFields.mockResolvedValue(answer('calculating'))
    await wait(5000)
    expect(session.get().state).toBe('calculating')
  })

  it('finds it also after another result was open, and asks no more after two minutes', async () => {
    const { api, session } = setup([answer('refused')])
    api.labFieldsRun.mockImplementationOnce(never)
    session.select('one')
    await settle()
    session.calculate()
    session.select('two')
    await wait(60_000)
    session.select('one')
    await settle()
    const asked = api.labFields.mock.calls.length
    await wait(10_000)
    expect(api.labFields.mock.calls.length).toBe(asked + 2)
    await wait(65_000)
    const last = api.labFields.mock.calls.length
    await wait(60_000)
    expect(api.labFields.mock.calls.length).toBe(last)
  })

  const stopped = answer('none', { code: 'STOPPED' })
  it.each<[string, (api: ReturnType<typeof setup>['api'], session: ReturnType<typeof setup>['session']) => Promise<void>]>([
    ['started again and stopped', async (api, session) => {
      api.labFieldsRun.mockResolvedValueOnce(answer('calculating'))
      session.calculate()
      await settle()
      session.stop()
      await settle()
    }],
    ['started again with options that the server refuses', async (api, session) => {
      api.labFieldsRun.mockRejectedValueOnce(new ApiError(400, 'mesh_mm: too small'))
      session.calculate({ mesh_mm: 0 })
      await settle()
    }],
  ])('finds a late start also when it was %s in the meantime', async (_, meanwhile) => {
    const { api, session } = setup([stopped])
    api.labFieldsRun.mockImplementationOnce(never)
    session.select('one')
    await settle()
    session.calculate()
    await wait(10_000)
    await meanwhile(api, session)
    expect(session.get().state).toBe('none')
    api.labFields.mockResolvedValue(answer('calculating'))
    await wait(5000)
    expect(session.get().state).toBe('calculating')
  })

  it('finds a late start also when a second one was answered before the first was given up', async () => {
    const { api, session } = setup([stopped])
    api.labFieldsRun.mockImplementationOnce(never)
    session.select('one')
    await settle()
    session.calculate()
    await wait(1000)
    session.calculate()
    await wait(9000)
    expect(session.get().state).toBe('none')
    api.labFields.mockResolvedValue(answer('calculating'))
    await wait(5000)
    expect(session.get().state).toBe('calculating')
  })

  it.each<[string, (setup: ReturnType<typeof setupLoading>) => void]>([
    ['a missing download', ({ failData }) => failData()], ['Try again', ({ session }) => session.retryData()],
  ])('does not lose the answer to a start when %s asks for the state meanwhile', async (_, disturb) => {
    const all = setupLoading()
    all.session.select('one')
    await settle()
    const starting = deferred<FieldAnswer>()
    all.api.labFieldsRun.mockReturnValueOnce(starting.promise)
    all.session.calculate()
    disturb(all)
    await settle()
    starting.resolve(answer('waiting'))
    await settle()
    expect(all.session.get().state).toBe('waiting')
    const asked = all.api.labFields.mock.calls.length
    await wait(1000)
    expect(all.api.labFields.mock.calls.length).toBe(asked + 1)
  })

  it('finds a start that the server took after the Stop that followed it', async () => {
    const { api, session } = setup([answer('calculating')])
    session.select('one')
    await settle()
    const starting = deferred<FieldAnswer>()
    api.labFieldsRun.mockReturnValueOnce(starting.promise)
    session.calculate({ detail: 'fine' })
    api.labFieldsStop.mockResolvedValueOnce(stopped)
    session.stop()
    await settle()
    expect(session.get().state).toBe('none')
    api.labFields.mockResolvedValue(answer('calculating', { options: { detail: 'fine' } }))
    starting.resolve(answer('waiting', { options: { detail: 'fine' } }))
    await settle()
    expect(session.get().state).toBe('none')
    await wait(5000)
    expect(session.get()).toMatchObject({ state: 'calculating', options: { detail: 'fine' } })
  })

  it('asks only once more after a start that the server refused', async () => {
    const { api, session } = setup()
    session.select('one')
    await settle()
    api.labFieldsRun.mockRejectedValueOnce(new ApiError(400, 'mesh_mm: too small'))
    session.calculate({ mesh_mm: 0 })
    await wait(60_000)
    expect(api.labFields).toHaveBeenCalledTimes(2)
  })

  it('does not begin a download again while it goes on asking after a lost start', async () => {
    const { api, session } = setup()
    api.labFieldsRun.mockImplementationOnce(never)
    session.select('one')
    await settle()
    session.select('two')
    session.calculate()
    api.labFieldsData.mockImplementation(never)
    await wait(10_000 + 30_000)
    expect(session.get().state).toBe('ready')
    expect(api.labFieldsData).toHaveBeenCalledTimes(2)
  })

  it('says so when it was to raise the limit, and calculates nothing', async () => {
    const { api, onError, session } = setup()
    session.select('one')
    await settle()
    api.labLimit.mockImplementationOnce(never)
    session.recalculateWith(1200)
    await wait(10_000)
    expect(onError).toHaveBeenCalledExactlyOnceWith(expect.any(NetworkError))
    expect(api.labFieldsRun).not.toHaveBeenCalled()
  })

  it('offers to load the picture, the traces and a trace again after a minute', async () => {
    const { api, session } = setup()
    api.labFieldsData.mockImplementationOnce(never)
    api.labTraces.mockImplementationOnce(never)
    session.select('one')
    await wait(59_999)
    expect(session.get()).toMatchObject({ dataFailed: false, tracesState: 'loading' })
    await wait(1)
    expect(session.get()).toMatchObject({ dataFailed: true, tracesState: 'failed' })
    session.retryData()
    session.retryTraces()
    await settle()
    expect(session.get()).toMatchObject({ shown: { data: readable }, tracesState: 'ready' })
    api.labTrace.mockImplementationOnce(never)
    const failure = expect(session.trace('v:J2.1')).rejects.toThrow(NetworkError)
    await wait(60_000)
    await failure
    await expect(session.trace('v:J2.1')).resolves.toBe(samples)
  })
})

it('goes on asking when the connection is cut in the middle of an answer', async () => {
  const cut = () => new Response(new ReadableStream({ pull: body => body.error(new TypeError('terminated')) }))
  const states = [() => Response.json(answer('waiting')), cut, () => Response.json(answer('waiting', { ahead: 3 }))]
  vi.stubGlobal('fetch', vi.fn(async () => (states.length > 1 ? states.shift()! : states[0])()))
  const session = createFieldSession(createApi(''), 'board', vi.fn())
  session.select('one')
  await vi.advanceTimersByTimeAsync(1000)
  expect(session.get()).toMatchObject({ state: 'waiting', ahead: null })
  await vi.advanceTimersByTimeAsync(5000)
  expect(session.get()).toMatchObject({ state: 'waiting', ahead: 3 })
})

describe('changing the result', () => {
  it('aborts the downloads of the earlier result', async () => {
    const never = () => new Promise<never>(() => {})
    const { api, session } = setup()
    session.select('one')
    await settle()
    api.labTrace.mockImplementationOnce(never)
    const failure = expect(session.trace('v:J2.1')).rejects.toThrow()
    api.labTraces.mockImplementationOnce(never)
    session.retryTraces()
    const earlier = [api.labTrace.mock.lastCall![4]!, api.labTraces.mock.lastCall![3]!]
    session.select('two')
    api.labFieldsData.mockImplementationOnce(never)
    await settle()
    earlier.push(api.labFieldsData.mock.lastCall![3]!)
    expect(earlier.map(({ aborted }) => aborted)).toEqual([true, true, false])
    session.select('three')
    await settle()
    expect(earlier.map(({ aborted }) => aborted)).toEqual([true, true, true])
    expect(session.get()).toMatchObject({ shown: { data: readable }, dataFailed: false, tracesState: 'ready' })
    await failure
  })

  it('drops everything at once and ignores answers for the earlier result', async () => {
    const { api, session } = setup()
    session.select('one')
    await settle()
    expect(session.get().shown?.data).toEqual(readable)
    const late = deferred<FieldAnswer>()
    api.labFields.mockReturnValueOnce(late.promise).mockResolvedValueOnce(answer('refused'))
    session.select('two')
    expect(session.get()).toMatchObject({ result: 'two', state: null, shown: null, traces: [], tracesState: 'loading' })
    session.select('three')
    await settle()
    late.resolve(answer('ready'))
    await vi.advanceTimersByTimeAsync(5000)
    expect(session.get()).toMatchObject({ result: 'three', state: 'refused', shown: null })
    expect(api.labFieldsData).toHaveBeenCalledTimes(1)
  })

  it('ignores data and traces that arrive for the earlier result', async () => {
    const { api, session } = setup()
    const data = deferred<ArrayBuffer>()
    const traces = deferred<{ traces: FieldTrace[]; moments: [] }>()
    api.labFieldsData.mockReturnValueOnce(data.promise)
    api.labTraces.mockReturnValueOnce(traces.promise)
    session.select('one')
    await settle()
    session.select(null)
    data.resolve(new ArrayBuffer(8))
    traces.resolve({ traces: [pad('v:J1.1')], moments: [] })
    await settle()
    expect(session.get()).toMatchObject({ result: null, shown: null, traces: [] })
  })
})

describe('starting', () => {
  it('starts a result without fields once when the member may run', async () => {
    const { api, session } = setup([answer('none'), answer('waiting'), answer('none', { code: 'REPLACED' })])
    session.allowStart(true)
    session.select('one')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.labFieldsRun).toHaveBeenCalledExactlyOnceWith('board', 'one', {}, aSignal)
    expect(session.get()).toMatchObject({ state: 'none', code: 'REPLACED' })
  })

  it('never starts for a viewer, and starts once the member may run', async () => {
    const { api, session } = setup([answer('none'), answer('waiting')])
    session.select('one')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.labFieldsRun).not.toHaveBeenCalled()
    session.allowStart(true)
    await settle()
    expect(api.labFieldsRun).toHaveBeenCalledTimes(1)
    expect(session.get().state).toBe('waiting')
  })

  it('leaves a calculation that a newer request replaced to the person', async () => {
    const { api, session } = setup([answer('waiting'), answer('none', { code: 'REPLACED' })])
    session.allowStart(true)
    session.select('one')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.labFieldsRun).not.toHaveBeenCalled()
  })

  it('offers the start by hand when the automatic one fails', async () => {
    const { api, onError, session } = setup([answer('none')])
    api.labFieldsRun.mockRejectedValue(new ApiError(500, 'broken'))
    session.allowStart(true)
    session.select('one')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.labFieldsRun).toHaveBeenCalledTimes(1)
    expect(session.get().state).toBe('none')
    expect(onError).not.toHaveBeenCalled()
  })

  it('names the automatic choices in use, which the server would otherwise take from what the project remembers', async () => {
    const { api, session } = setup([answer('ready', { options: { placement: { supply: ['J1', '1'] } } }), answer('ready')])
    const stack = { layers: {}, resistivity_ohm_m: 1.72e-8, temperature_c: 20, via_plating_mm: 0.025, relative_uncertainty: 0.25 }
    session.select('one')
    await settle()
    session.calculate({ stack, remember: ['stack'] })
    await settle()
    expect(api.labFieldsRun).toHaveBeenLastCalledWith('board', 'one', { placement: { supply: ['J1', '1'] }, stack, remember: ['stack'] }, aSignal)
    session.calculate({ stack, remember: ['stack'] })
    expect(api.labFieldsRun).toHaveBeenLastCalledWith('board', 'one', { placement: {}, stack, remember: ['stack'] }, aSignal)
  })

  it('keeps a change when the next one comes before its answer', async () => {
    const { api, session } = setup([answer('ready', { options: { placement: { load: ['J1', '1'] } } })])
    session.select('one')
    await settle()
    const stack = { layers: {}, resistivity_ohm_m: 1.72e-8, temperature_c: 20, via_plating_mm: 0.025, relative_uncertainty: 0.25 }
    api.labFieldsRun.mockReturnValueOnce(new Promise(() => {}))
    session.calculate({ placement: { load: ['J1', '2'] }, remember: ['placement'] })
    expect(session.get().options).toEqual({ placement: { load: ['J1', '2'] }, stack: {} })
    session.calculate({ stack, remember: ['stack'] })
    expect(api.labFieldsRun).toHaveBeenLastCalledWith('board', 'one', { placement: { load: ['J1', '2'] }, stack, remember: ['stack'] }, aSignal)
  })

  it('returns to the options of the server when it refuses a change', async () => {
    const { api, session } = setup([answer('ready', { options: { detail: 'fine' } })])
    session.select('one')
    await settle()
    api.labFieldsRun.mockRejectedValueOnce(new ApiError(400, 'mesh_mm: too small'))
    session.calculate({ mesh_mm: 0 })
    await settle()
    expect(session.get().options).toEqual({ detail: 'fine' })
  })

  it('leaves what the project remembers to the server for a result without fields', async () => {
    const { api, session } = setup([answer('none')])
    session.select('one')
    await settle()
    session.calculate()
    expect(api.labFieldsRun).toHaveBeenCalledWith('board', 'one', {}, aSignal)
  })

  it('keeps the options in use unless replaced, and drops the picture of the old ones', async () => {
    const { api, session } = setup([answer('ready', { options: { detail: 'fine', placement: { supply: ['J1', '1'] } } }), answer('waiting')])
    session.select('one')
    await settle()
    session.calculate({ placement: {}, remember: ['placement'] })
    await settle()
    expect(api.labFieldsRun).toHaveBeenCalledWith('board', 'one', { detail: 'fine', placement: {}, stack: {}, remember: ['placement'] }, aSignal)
    expect(session.get()).toMatchObject({ state: 'waiting', shown: null })
  })

  it('reports a refused option and keeps the picture', async () => {
    const { api, onError, session } = setup()
    session.select('one')
    await settle()
    const refused = new ApiError(400, 'mesh_mm: too small')
    api.labFieldsRun.mockRejectedValueOnce(refused)
    session.calculate({ mesh_mm: 0 })
    await settle()
    expect(onError).toHaveBeenCalledWith(refused)
    expect(session.get()).toMatchObject({ state: 'ready', shown: { data: readable } })
  })
})

describe('earlier fields during a recalculation', () => {
  const [standard, fine] = [{ detail: 'standard' }, { detail: 'fine' }] as const
  const summaryOf = (bytes: number) => ({ bytes }) as FieldAnswer['summary']
  const before = { data_id: 'data 1', options: standard, summary: summaryOf(1), limit_s: 60 }
  const readyAs = (id: string, options: FieldOptions, bytes: number) => answer('ready', { data_id: id, options, summary: summaryOf(bytes) })
  const during = (options: FieldOptions, more: Partial<FieldAnswer> = {}) => answer('calculating', { options, earlier: before, ...more })
  const shownBefore = { id: 'data 1', options: standard, summary: summaryOf(1) }

  it('stay with their own options, summary and data until the new ones have been loaded', async () => {
    const { api, session } = setup([readyAs('data 1', standard, 1), during(fine), during(fine), readyAs('data 2', fine, 2)])
    session.select('one')
    await settle()
    const seen: string[] = []
    session.subscribe(() => {
      const { shown, options } = session.get()
      seen.push(`${shown?.id} ${shown?.options.detail} ${shown?.summary?.bytes} ${!!shown?.data} ${shown?.isEarlier} ${options?.detail}`)
    })
    const download = deferred<ArrayBuffer>()
    api.labFieldsData.mockReturnValueOnce(download.promise)
    session.calculate(fine)
    await wait(3000)
    expect(session.get()).toMatchObject({ state: 'ready', options: fine, shown: { ...shownBefore, data: readable, isEarlier: true } })
    download.resolve(fieldFile)
    await settle()
    expect(session.get().shown).toMatchObject({ id: 'data 2', options: fine, summary: summaryOf(2), data: readable, isEarlier: false })
    expect(new Set(seen)).toEqual(new Set(['data 1 standard 1 true false fine', 'data 1 standard 1 true true fine', 'data 2 fine 2 true false fine']))
    expect(api.labFieldsData.mock.calls.map(call => call[2])).toEqual(['data 1', 'data 2'])
  })

  it('are loaded with their traces after a reload in the middle', async () => {
    const { api, session } = setup([during(fine, { state: 'waiting' })])
    session.select('one')
    await settle()
    expect(session.get()).toMatchObject({ state: 'waiting', options: fine, shown: { ...shownBefore, limitS: 60, data: readable, isEarlier: true }, traces: [pad('v:J2.1')] })
    expect(api.labFieldsData).toHaveBeenCalledExactlyOnceWith('board', 'one', 'data 1', aSignal)
    expect(api.labTraces).toHaveBeenCalledExactlyOnceWith('board', 'one', 'data 1', aSignal)
    await session.trace('v:J2.1')
    expect(api.labTrace).toHaveBeenLastCalledWith('board', 'one', pad('v:J2.1'), 'data 1', aSignal)
    await wait(5000)
    expect(api.labFieldsData).toHaveBeenCalledTimes(1)
  })

  it('keep their pads until those of another placement arrive together with the new fields', async () => {
    const placement = { supply: ['C1', '1'] as [string, string] }
    const { api, session } = setup([readyAs('data 1', standard, 1), during({ placement }), during({ placement }), answer('ready', { data_id: 'data 2', options: { placement } })])
    session.select('one')
    await settle()
    const pairs = new Set<string>()
    session.subscribe(() => pairs.add(`${session.get().shown?.id} ${session.get().traces[0]?.id}`))
    api.labTraces.mockResolvedValue({ traces: [pad('v:C1.1')], moments: [] })
    session.calculate({ placement })
    await wait(3000)
    expect([...pairs]).toEqual(['data 1 v:J2.1', 'data 2 v:C1.1'])
    expect(api.labTraces).toHaveBeenCalledTimes(2)
    expect(api.labTraces).toHaveBeenLastCalledWith('board', 'one', 'data 2', aSignal)
  })

  it('take their traces, samples and time steps with them, also when the placement stays', async () => {
    const { api, session } = setup([readyAs('data 1', standard, 1), during(fine), readyAs('data 2', fine, 2)])
    const [old, fresh] = [{ ...samples, x: Float64Array.of(1) }, { ...samples, x: Float64Array.of(2) }]
    api.labTrace.mockResolvedValueOnce(old).mockResolvedValueOnce(fresh)
    session.select('one')
    await settle()
    await session.trace('v:J2.1')
    expect(session.get().recordAxis).toBe(old.x)
    const seen = new Set<string>()
    session.subscribe(() => seen.add(`${session.get().shown?.id} ${session.get().recordAxis?.[0] ?? 'none'} ${session.get().record}`))
    session.calculate(fine)
    await wait(3000)
    expect([...seen]).toEqual(['data 1 1 1', 'data 2 none 2'])
    expect(api.labTraces).toHaveBeenLastCalledWith('board', 'one', 'data 2', aSignal)
    await expect(session.trace('v:J2.1')).resolves.toBe(fresh)
    expect(session.get().recordAxis).toBe(fresh.x)
  })

  it('do not lend their traces to a first calculation that simulates again', async () => {
    const { api, session } = setup([answer('calculating'), answer('recording'), answer('calculating'), answer('ready')])
    session.select('one')
    await wait(5000)
    expect(api.labTraces.mock.calls.map(call => call[2])).toEqual([null, null])
  })

  it('stay until the new ones can be drawn at once, and first fields need not wait for that', async () => {
    const { prepare, session } = setup([readyAs('data 1', standard, 1), during(fine), readyAs('data 2', fine, 2)])
    const prepared = deferred<void>()
    prepare.mockReturnValueOnce(prepared.promise)
    session.select('one')
    await settle()
    expect(session.get().shown).toMatchObject({ id: 'data 1', data: readable })
    expect(prepare).not.toHaveBeenCalled()
    session.calculate(fine)
    await wait(3000)
    expect(session.get()).toMatchObject({ state: 'ready', shown: { id: 'data 1', isEarlier: true } })
    prepared.resolve()
    await settle()
    expect(session.get().shown).toMatchObject({ id: 'data 2', isEarlier: false })
  })

  it.each(['STOPPED', 'CRASHED'] as const)('are the fields again after %s, without another download', async code => {
    const { api, session } = setup([readyAs('data 1', standard, 1), during(fine), answer('ready', { ...before, code })])
    session.select('one')
    await settle()
    session.calculate(fine)
    await wait(2000)
    expect(session.get()).toMatchObject({ state: 'ready', code, options: standard, shown: { ...shownBefore, data: readable, isEarlier: false } })
    expect(api.labFieldsData).toHaveBeenCalledTimes(1)
  })

  it('stay on display when the new ones cannot be loaded, which can be tried again', async () => {
    const { api, session } = setup([readyAs('data 1', standard, 1), during(fine), readyAs('data 2', fine, 2)])
    session.select('one')
    await settle()
    api.labFieldsData.mockRejectedValueOnce(new NetworkError('offline'))
    session.calculate(fine)
    await wait(5000)
    expect(session.get()).toMatchObject({ state: 'ready', dataFailed: true, shown: { ...shownBefore, data: readable, isEarlier: true } })
    session.retryData()
    await settle()
    expect(session.get()).toMatchObject({ dataFailed: false, shown: { id: 'data 2', data: readable, isEarlier: false } })
  })

  it('stay while the server cannot tell the state for a moment', async () => {
    const { api, session } = setup([during(fine)])
    session.select('one')
    await settle()
    api.labFields.mockRejectedValueOnce(new ApiError(409, 'Request could not be completed'))
    await wait(1000)
    expect(session.get()).toMatchObject({ state: 'calculating', shown: { ...shownBefore, data: readable } })
    await wait(5000)
    expect(api.labFields).toHaveBeenCalledTimes(3)
  })
})

describe('stopping', () => {
  const stopped = answer('none', { code: 'STOPPED', reason: 'The calculation was stopped.' })

  it('says so at once, asks until it has ended, and does not start it again', async () => {
    const { api, session } = setup([answer('calculating', { progress: 0.4 }), answer('calculating', { progress: 0.4 }), stopped])
    session.allowStart(true)
    session.select('one')
    await settle()
    session.stop()
    session.stop()
    expect(session.get()).toMatchObject({ state: 'calculating', isStopping: true })
    await settle()
    expect(api.labFieldsStop).toHaveBeenCalledExactlyOnceWith('board', 'one', aSignal)
    expect(session.get().isStopping).toBe(true)
    await vi.advanceTimersByTimeAsync(60_000)
    expect(session.get()).toMatchObject({ state: 'none', code: 'STOPPED', isStopping: false })
    expect(api.labFieldsRun).not.toHaveBeenCalled()
  })

  it('stays stopped after a reload and when the result is opened again', async () => {
    const { api, session } = setup([stopped])
    session.allowStart(true)
    session.select('one')
    await settle()
    session.allowStart(false)
    session.allowStart(true)
    session.select('two')
    await settle()
    session.select('one')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.labFieldsRun).not.toHaveBeenCalled()
    session.calculate()
    expect(api.labFieldsRun).toHaveBeenCalledExactlyOnceWith('board', 'one', {}, aSignal)
  })

  it('goes on when the server cannot stop it', async () => {
    const { api, onError, session } = setup([answer('calculating')])
    session.select('one')
    await settle()
    const broken = new ApiError(500, 'broken')
    api.labFieldsStop.mockRejectedValueOnce(broken)
    session.stop()
    await settle()
    expect(onError).toHaveBeenCalledWith(broken)
    expect(session.get()).toMatchObject({ state: 'calculating', isStopping: false })
  })

  it('loads the picture when it is another one than before', async () => {
    const { api, session } = setup([answer('ready'), answer('waiting'), answer('ready', { data_id: 'data 2', code: 'STOPPED' })])
    session.select('one')
    await settle()
    session.calculate({ detail: 'fine' })
    await vi.advanceTimersByTimeAsync(5000)
    expect(session.get()).toMatchObject({ state: 'ready', shown: { data: readable } })
    expect(api.labFieldsData).toHaveBeenCalledTimes(2)
  })
})

describe('the time limit', () => {
  it('raises that of the project, then calculates with the options in use', async () => {
    const { api, session } = setup([answer('ready', { options: { detail: 'fine', max_seconds: 60 } }), answer('waiting', { limit_s: 1200, project_limit_s: 1200 })])
    session.select('one')
    await settle()
    session.recalculateWith(1200)
    await settle()
    expect(api.labLimit).toHaveBeenCalledExactlyOnceWith('board', { max_seconds: 1200, raise_only: true }, aSignal)
    expect(api.labFieldsRun).toHaveBeenCalledExactlyOnceWith('board', 'one', { detail: 'fine', placement: {}, stack: {} }, aSignal)
    expect(session.get()).toMatchObject({ state: 'waiting', limitS: 1200, projectLimitS: 1200 })
  })

  it('takes the higher limit that somebody else saved in the meantime', async () => {
    const { api, session } = setup([answer('ready')])
    session.select('one')
    await settle()
    api.labLimit.mockResolvedValueOnce({ max_seconds: 1800 })
    api.labFieldsRun.mockReturnValueOnce(new Promise(() => {}))
    session.recalculateWith(1200)
    await settle()
    expect(session.get().projectLimitS).toBe(1800)
    expect(api.labFields).toHaveBeenCalledTimes(1)
  })

  it('calculates nothing when the limit is refused, or another result is open by then', async () => {
    const { api, onError, session } = setup()
    session.select('one')
    await settle()
    const refused = new ApiError(403, 'read-only')
    api.labLimit.mockRejectedValueOnce(refused)
    session.recalculateWith(1200)
    await settle()
    expect(onError).toHaveBeenCalledWith(refused)
    const late = deferred<{ max_seconds: number }>()
    api.labLimit.mockReturnValueOnce(late.promise)
    session.recalculateWith(1200)
    await settle()
    session.select('two')
    late.resolve({ max_seconds: 1200 })
    await settle()
    expect(api.labFieldsRun).not.toHaveBeenCalled()
  })

  it('is known at once when Lab saves another one, also to a running calculation', async () => {
    const { api, session } = setup([answer('ready')])
    session.select('one')
    await settle()
    session.limitChanged(1800)
    expect(session.get().projectLimitS).toBe(1800)
    expect(api.labFields).toHaveBeenCalledTimes(1)
    api.labFields.mockResolvedValueOnce(answer('calculating')).mockResolvedValue(answer('calculating', { limit_s: 1800, project_limit_s: 1800 }))
    session.select('two')
    await settle()
    session.limitChanged(1800)
    session.limitChanged(1800)
    expect(api.labFields).toHaveBeenCalledTimes(3)
    await settle()
    expect(session.get().limitS).toBe(1800)
  })
})

describe('the published data', () => {
  const gone = new ApiError(404, 'Not found')

  it('is asked for by the id of the state on display, and after a new publication the state is read again', async () => {
    const { api, session } = setup([answer('ready', { options: { detail: 'standard' } }), answer('ready', { data_id: 'data 2', options: { detail: 'fine' } })])
    api.labFieldsData.mockRejectedValueOnce(gone)
    const pairs: string[] = []
    session.subscribe(() => { if (session.get().shown?.data) pairs.push(session.get().shown!.options.detail!) })
    session.select('one')
    await settle()
    expect(api.labFieldsData.mock.calls.map(call => call[2])).toEqual(['data 1', 'data 2'])
    expect(session.get()).toMatchObject({ options: { detail: 'fine' }, shown: { data: readable }, dataFailed: false })
    expect(new Set(pairs)).toEqual(new Set(['fine']))
  })

  it('failed to load when the server does not have what its state names', async () => {
    const { api, session } = setup()
    api.labFieldsData.mockRejectedValue(gone)
    session.select('one')
    await wait(60_000)
    expect(session.get()).toMatchObject({ state: 'ready', dataFailed: true })
    expect(api.labFieldsData).toHaveBeenCalledTimes(2)
    api.labFieldsData.mockResolvedValue(fieldFile)
    session.retryData()
    await settle()
    expect(session.get()).toMatchObject({ shown: { data: readable }, dataFailed: false })
  })

  it('is loaded when another calculation is published after a failed download', async () => {
    const { api, session } = setup([answer('ready'), answer('ready', { data_id: 'data 2' })])
    api.labFieldsData.mockRejectedValueOnce(new NetworkError('offline'))
    api.labFieldsRun.mockImplementationOnce(never)
    session.select('one')
    await settle()
    expect(session.get().dataFailed).toBe(true)
    session.calculate()
    await wait(10_000)
    expect(session.get()).toMatchObject({ shown: { data: readable }, dataFailed: false })
  })
})

describe('following a calculation', () => {
  it('is known after its end, also when the state cannot be read, and is over with another result', async () => {
    const { api, session } = setup([answer('calculating'), answer('failed', { code: 'TIMEOUT' })])
    session.select('one')
    await wait(1000)
    expect(session.get()).toMatchObject({ state: 'failed', isFollowed: true })
    api.labFields.mockRejectedValue(new ApiError(409, 'busy'))
    session.retryData()
    await settle()
    expect(session.get()).toMatchObject({ state: 'failed', isFollowed: true })
    session.select('two')
    expect(session.get().isFollowed).toBe(false)
  })
  it('begins when somebody asks for one, not when the page only looks at an ended one', async () => {
    const { session } = setup([answer('failed', { code: 'TIMEOUT' })])
    session.select('one')
    await settle()
    expect(session.get().isFollowed).toBe(false)
    session.calculate()
    await settle()
    expect(session.get()).toMatchObject({ state: 'failed', isFollowed: true })
  })
})

describe('loading', () => {
  it('keeps the reason why traces are missing', async () => {
    const { api, session } = setup()
    api.labTraces.mockResolvedValueOnce({ traces: [], moments: [], reason: 'More than 64 MiB.' })
    session.select('one')
    await settle()
    expect(session.get()).toMatchObject({ tracesState: 'ready', tracesReason: 'More than 64 MiB.' })
  })

  it.each([
    ['a failed', () => Promise.reject(new NetworkError('offline'))],
    ['a damaged', () => Promise.resolve(new ArrayBuffer(0))],
  ])('retries %s download', async (_, load) => {
    const { api, session } = setup()
    api.labFieldsData.mockImplementationOnce(load)
    session.select('one')
    await settle()
    expect(session.get()).toMatchObject({ shown: { data: null }, dataFailed: true })
    session.retryData()
    await settle()
    expect(session.get()).toMatchObject({ shown: { data: readable }, dataFailed: false })
  })

  it('says and logs why a file cannot be read', async () => {
    const log = vi.spyOn(console, 'error').mockImplementation(() => {})
    const { api, session } = setup()
    api.labFieldsData.mockResolvedValueOnce(new ArrayBuffer(0))
    session.select('one')
    await settle()
    expect(session.get()).toMatchObject({ state: 'ready', dataFailed: true, reason: expect.stringContaining('The field data cannot be used') })
    expect(log).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('The field data cannot be used'))
    log.mockRestore()
  })

  it('loads traces and samples again for another placement', async () => {
    const at = (pin: string): Partial<FieldAnswer> => ({ options: { placement: { load: ['J1', pin] } } })
    const { api, session } = setup([answer('ready', at('1')), answer('waiting', at('2')), answer('calculating', at('2')), answer('ready', at('2'))])
    const idle = { ...samples, values: Float32Array.of(0) }
    api.labTrace.mockResolvedValueOnce(samples).mockResolvedValue(idle)
    session.select('one')
    await settle()
    const before = session.get().record
    await expect(session.trace('v:J2.1')).resolves.toBe(samples)
    session.calculate({ placement: { load: ['J1', '2'] }, remember: ['placement'] })
    await settle()
    expect(session.get()).toMatchObject({ state: 'waiting', record: before })
    await vi.advanceTimersByTimeAsync(1000)
    expect(session.get()).toMatchObject({ state: 'calculating', record: before + 1, traces: [pad('v:J2.1')] })
    await expect(session.trace('v:J2.1')).resolves.toBe(idle)
    await vi.advanceTimersByTimeAsync(5000)
    expect(session.get()).toMatchObject({ state: 'ready', record: before + 1 })
    expect(api.labTraces).toHaveBeenCalledTimes(2)
    expect(api.labTrace).toHaveBeenCalledTimes(2)
  })

  it('keeps no trace of the earlier placement when the new list fails', async () => {
    const { api, session } = setup([answer('ready'), answer('failed', { options: { placement: { load: ['J1', '2'] } } })])
    session.select('one')
    await settle()
    api.labTraces.mockRejectedValueOnce(new NetworkError('offline'))
    session.calculate({ placement: { load: ['J1', '2'] } })
    await settle()
    expect(session.get()).toMatchObject({ traces: [], tracesState: 'failed' })
  })

  it('retries the list of traces', async () => {
    const { api, session } = setup()
    api.labTraces.mockRejectedValueOnce(new NetworkError('offline'))
    session.select('one')
    await settle()
    expect(session.get().tracesState).toBe('failed')
    session.retryTraces()
    await settle()
    expect(session.get()).toMatchObject({ tracesState: 'ready', traces: [pad('v:J2.1')] })
  })

  it('loads each trace once per result and again after a failure', async () => {
    const { api, session } = setup()
    session.select('one')
    await settle()
    api.labTrace.mockRejectedValueOnce(new NetworkError('offline'))
    await expect(session.trace('v:J2.1')).rejects.toThrow('offline')
    await expect(session.trace('v:J2.1')).resolves.toBe(samples)
    await session.trace('v:J2.1')
    expect(api.labTrace).toHaveBeenCalledTimes(2)
    expect(session.get().recordAxis).toBe(samples.x)
    session.select('two')
    await settle()
    expect(session.get().recordAxis).toBeNull()
    await session.trace('v:J2.1')
    expect(api.labTrace).toHaveBeenCalledTimes(3)
    await expect(session.trace('v:J9.9')).rejects.toThrow('no such trace')
    await expect(session.trace('diff:2-1')).rejects.toThrow('no such trace')
  })

  it('takes a probe in the field from the data set', async () => {
    const { api, session } = setup()
    await expect(session.trace('b:0.5,0.5,0.5')).rejects.toThrow('no value')
    session.select('one')
    await settle()
    await expect(session.trace('b:0.5,0.5,0.5')).resolves.toEqual({ x: readable.axis, values: Float32Array.of(5, 10, 15), imaginary: null })
    await expect(session.trace('e:0.5,0.5,0.5')).resolves.toMatchObject({ values: Float32Array.of(2, 4, 6) })
    await expect(session.trace('e:100,2,1')).rejects.toThrow('no value')
    expect(api.labTrace).not.toHaveBeenCalled()
  })
})

describe('expired pictures', () => {
  const summary = { places: [] } as unknown as FieldSummary
  it('keep the summary without data, and start nothing by themselves', async () => {
    const { api, session } = setup([answer('evicted', { code: 'EVICTED', summary })])
    session.allowStart(true)
    session.select('one')
    await settle()
    expect(session.get()).toMatchObject({ state: 'evicted', code: 'EVICTED', shown: { id: null, data: null, summary, isEarlier: false } })
    expect(api.labFieldsRun).not.toHaveBeenCalled()
    expect(api.labFieldsData).not.toHaveBeenCalled()
  })
  it('calculate again on demand, and keep the summary until the new fields are ready', async () => {
    const { api, session } = setup([answer('evicted', { code: 'EVICTED', summary }), answer('calculating', { progress: 0.1 })])
    session.select('one')
    await settle()
    session.calculate()
    await settle()
    expect(api.labFieldsRun).toHaveBeenCalledTimes(1)
    expect(session.get()).toMatchObject({ state: 'calculating', shown: { summary, data: null } })
  })
})
