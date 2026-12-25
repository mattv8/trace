import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, NetworkError } from './api'
import type { FieldAnswer, FieldRunState, FieldTrace } from './fieldApi'
import type { FieldData } from './fieldData'
import { createFieldSession, type FieldSessionApi } from './fieldSession'

const readable = { axis: Float64Array.of(0, 1, 2) } as FieldData
const samples = { x: Float64Array.of(0), values: Float32Array.of(5), imaginary: null }

vi.mock('./fieldData', () => ({
  parseFieldData: (buffer: ArrayBuffer) => buffer.byteLength ? { ok: true, data: readable } : { ok: false, error: 'damaged' },
}))
vi.mock('./fieldPicture', () => ({
  fieldTrace: (_: FieldData, kind: string, [x, y]: number[], height: number) => x < 100 ? Float32Array.of(kind === 'magnetic' ? 1 : 2, x + y, height) : null,
}))

const answer = (state: FieldRunState, more: Partial<FieldAnswer> = {}): FieldAnswer =>
  ({ state, code: null, reason: null, elapsed_s: null, progress: 0, options: {}, summary: null, ...more })
const pad = (id: string): FieldTrace => ({ id, label: id, unit: 'V', net: 'V5', ref: 'J2', pad: '1', report_name: null, default: null, points: 1, complex: false })

function setup(states: FieldAnswer[] = [answer('ready')]) {
  const queue = [...states]
  const next = () => Promise.resolve(queue.length > 1 ? queue.shift()! : queue[0])
  const api = {
    labFields: vi.fn<FieldSessionApi['labFields']>(next),
    labFieldsRun: vi.fn<FieldSessionApi['labFieldsRun']>(next),
    labFieldsData: vi.fn<FieldSessionApi['labFieldsData']>(async () => new ArrayBuffer(8)),
    labTraces: vi.fn<FieldSessionApi['labTraces']>(async () => ({ traces: [pad('v:J2.1')], moments: [] })),
    labTrace: vi.fn<FieldSessionApi['labTrace']>(async () => samples),
  }
  const onError = vi.fn()
  return { api, onError, session: createFieldSession(api, 'board', onError) }
}
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}
const settle = () => vi.advanceTimersByTimeAsync(0)

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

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
    expect(session.get()).toMatchObject({ state: 'ready', data: readable })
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
    expect(session.get()).toMatchObject({ state: 'failed', reason: 'Not found', data: null })
    expect(api.labFields).toHaveBeenCalledTimes(3)
  })

  it('asks again when the server cannot tell the state for a moment', async () => {
    const { api, session } = setup()
    api.labFields.mockRejectedValueOnce(new ApiError(409, 'Request could not be completed'))
    session.select('one')
    await settle()
    expect(session.get().state).toBe('failed')
    await vi.advanceTimersByTimeAsync(5000)
    expect(session.get()).toMatchObject({ state: 'ready', data: readable, tracesState: 'ready' })
  })
})

describe('changing the result', () => {
  it('drops everything at once and ignores answers for the earlier result', async () => {
    const { api, session } = setup()
    session.select('one')
    await settle()
    expect(session.get().data).toBe(readable)
    const late = deferred<FieldAnswer>()
    api.labFields.mockReturnValueOnce(late.promise).mockResolvedValueOnce(answer('refused'))
    session.select('two')
    expect(session.get()).toMatchObject({ result: 'two', state: null, data: null, traces: [], tracesState: 'loading' })
    session.select('three')
    await settle()
    late.resolve(answer('ready'))
    await vi.advanceTimersByTimeAsync(5000)
    expect(session.get()).toMatchObject({ result: 'three', state: 'refused', data: null })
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
    expect(session.get()).toMatchObject({ result: null, data: null, traces: [] })
  })
})

describe('starting', () => {
  it('starts a result without fields once when the member may run', async () => {
    const { api, session } = setup([answer('none'), answer('waiting'), answer('none', { code: 'REPLACED' })])
    session.allowStart(true)
    session.select('one')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.labFieldsRun).toHaveBeenCalledExactlyOnceWith('board', 'one', {})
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
    expect(api.labFieldsRun).toHaveBeenLastCalledWith('board', 'one', { placement: { supply: ['J1', '1'] }, stack, remember: ['stack'] })
    session.calculate({ stack, remember: ['stack'] })
    expect(api.labFieldsRun).toHaveBeenLastCalledWith('board', 'one', { placement: {}, stack, remember: ['stack'] })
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
    expect(api.labFieldsRun).toHaveBeenLastCalledWith('board', 'one', { placement: { load: ['J1', '2'] }, stack, remember: ['stack'] })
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
    expect(api.labFieldsRun).toHaveBeenCalledWith('board', 'one', {})
  })

  it('keeps the options in use unless replaced, and drops the picture of the old ones', async () => {
    const { api, session } = setup([answer('ready', { options: { detail: 'fine', placement: { supply: ['J1', '1'] } } }), answer('waiting')])
    session.select('one')
    await settle()
    session.calculate({ placement: {}, remember: ['placement'] })
    await settle()
    expect(api.labFieldsRun).toHaveBeenCalledWith('board', 'one', { detail: 'fine', placement: {}, stack: {}, remember: ['placement'] })
    expect(session.get()).toMatchObject({ state: 'waiting', data: null })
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
    expect(session.get()).toMatchObject({ state: 'ready', data: readable })
  })
})

describe('loading', () => {
  it.each([
    ['a failed', () => Promise.reject(new NetworkError('offline'))],
    ['a damaged', () => Promise.resolve(new ArrayBuffer(0))],
  ])('retries %s download', async (_, load) => {
    const { api, session } = setup()
    api.labFieldsData.mockImplementationOnce(load)
    session.select('one')
    await settle()
    expect(session.get()).toMatchObject({ data: null, dataFailed: true })
    session.retryData()
    await settle()
    expect(session.get()).toMatchObject({ data: readable, dataFailed: false })
  })

  it('says and logs why a file cannot be read', async () => {
    const log = vi.spyOn(console, 'error').mockImplementation(() => {})
    const { api, session } = setup()
    api.labFieldsData.mockResolvedValueOnce(new ArrayBuffer(0))
    session.select('one')
    await settle()
    expect(session.get()).toMatchObject({ state: 'ready', dataFailed: true, reason: 'damaged' })
    expect(log).toHaveBeenCalledExactlyOnceWith('damaged')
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
    await expect(session.trace('b:24,9.5,0.5')).rejects.toThrow('no value')
    session.select('one')
    await settle()
    await expect(session.trace('b:24,9.5,0.5')).resolves.toEqual({ x: readable.axis, values: Float32Array.of(1, 33.5, 0.5), imaginary: null })
    await expect(session.trace('e:1,2,-1')).resolves.toMatchObject({ values: Float32Array.of(2, 3, -1) })
    await expect(session.trace('e:100,2,1')).rejects.toThrow('no value')
    expect(api.labTrace).not.toHaveBeenCalled()
  })
})
