import { ApiError, isUnreachable } from './api'
import type { createApi } from './api'
import type { FieldAnswer, FieldCode, FieldMoment, FieldOptions, FieldRunState, FieldSamples, FieldSummary, FieldTrace } from './fieldApi'
import { parseFieldData, type FieldData } from './fieldData'
import { fieldTrace } from './fieldPicture'
import { within } from './within'

export type FieldSessionApi = Pick<ReturnType<typeof createApi>, 'labFields' | 'labFieldsRun' | 'labFieldsStop' | 'labLimit' | 'labFieldsData' | 'labTraces' | 'labTrace'>

export interface FieldSessionState {
  /** The result the rest belongs to. */
  result: string | null
  /** Null until the first answer. */
  state: FieldRunState | null
  code: FieldCode | ''
  reason: string
  endedBy: FieldAnswer['ended_by']
  needsS: number | null
  elapsedS: number
  progress: number
  /** The limit of this calculation. */
  limitS: number | null
  /** The newest known limit of the project. Null until the first answer. */
  projectLimitS: number | null
  ahead: number | null
  /** Its calculation went on or was asked for while this page had the result open. */
  isFollowed: boolean
  /** Stop was pressed and the calculation has not ended yet. */
  isStopping: boolean
  options: FieldOptions | null
  summary: FieldSummary | null
  data: FieldData | null
  dataFailed: boolean
  traces: FieldTrace[]
  moments: FieldMoment[]
  tracesState: 'loading' | 'ready' | 'failed'
  /** Why traces are missing, or empty. */
  tracesReason: string
  /** Every simulated sample, known once a trace has been loaded. The data set keeps only some of them. */
  recordAxis: Float64Array | null
  /** Counts the lists of traces. With each one the samples of a trace may be others. */
  record: number
}

/** What the server knows about the fields of one result at a time. */
export interface FieldSession {
  get(): FieldSessionState
  subscribe(listener: () => void): () => void
  select(result: string | null): void
  /** Members who may run have the fields of a result without any started once. */
  allowStart(allowed: boolean): void
  calculate(options?: FieldOptions): void
  /** Calculates again with at least this limit for the project. */
  recalculateWith(limitS: number): void
  stop(): void
  /** Somebody saved another limit of the project in this page. */
  limitChanged(limitS: number): void
  retryData(): void
  retryTraces(): void
  trace(id: string): Promise<FieldSamples>
}

const ASK_AGAIN_MS = 1000
const RETRY_MS = 5000
/** So long nothing may arrive before a request is given up. */
const ANSWER_TIMEOUT_MS = 10_000
/** For the lists and files, which the server may have to prepare. */
const DOWNLOAD_TIMEOUT_MS = 60_000
/** So long the server may still take a start that got no answer. */
const LATE_START_MS = 120_000
const ACTIVE: readonly (FieldRunState | null)[] = ['waiting', 'recording', 'calculating']

export const isActive = (state: FieldRunState | null) => ACTIVE.includes(state)

export const emptySession: FieldSessionState = {
  result: null, state: null, code: '', reason: '', endedBy: null, needsS: null, elapsedS: 0, progress: 0,
  limitS: null, projectLimitS: null, ahead: null, isFollowed: false, isStopping: false, options: null, summary: null,
  data: null, dataFailed: false, traces: [], moments: [], tracesState: 'loading', tracesReason: '', recordAxis: null, record: 0,
}

/** What the currents of the pads depend on. */
const placementKey = (options: FieldOptions) => JSON.stringify(Object.entries(options.placement ?? {}).sort())

const message = (error: unknown) => error instanceof Error ? error.message : 'Request failed'

function probeSamples(data: FieldData | null, id: string): FieldSamples {
  const [kind, place] = id.split(':')
  const [x, y, height] = place.split(',').map(Number)
  const values = data && fieldTrace(data, kind === 'b' ? 'magnetic' : 'electric', [x, y], height)
  if (!data || !values) throw new Error('The fields have no value at this point.')
  return { x: data.axis, values, imaginary: null }
}

export function createFieldSession(api: FieldSessionApi, project: string, onError: (error: unknown) => void): FieldSession {
  const listeners = new Set<() => void>()
  let state = emptySession
  let mayStart = false
  /** Results that need no automatic start: started here, or seen while they were calculated. */
  const started = new Set<string>()
  /** Until when a start of a result that got no answer may still take effect. No answer to another request says that it will not. */
  const lateStarts = new Map<string, number>()
  const samples = new Map<string, Promise<FieldSamples>>()
  /** The placement of the traces that were asked for last. */
  let tracesPlacement: string | null = null
  let timer: ReturnType<typeof setTimeout> | undefined
  let loaded: { id: string; data: FieldData } | null = null
  /** The data sets that are on their way, that could not be loaded, and that the server no longer had when it was asked for them. */
  let loadingId: string | null = null, failedId: string | null = null, goneId: string | null = null
  /** Ends the downloads of a result once another one is open. */
  let downloads = new AbortController()
  /** Each counts requests of one kind; only the answer to the last one is used. */
  let asked = 0, dataAsked = 0, tracesAsked = 0

  function change(next: Partial<FieldSessionState>) {
    state = { ...state, ...next }
    listeners.forEach(listener => listener())
  }
  function later(milliseconds: number) {
    clearTimeout(timer)
    timer = setTimeout(() => {
      if (typeof document !== 'undefined' && document.hidden) later(milliseconds)
      else void ask()
    }, milliseconds)
  }

  const download = <T>(request: (signal: AbortSignal) => Promise<T>) => within(DOWNLOAD_TIMEOUT_MS, request, downloads.signal)

  async function follow(request: (result: string) => Promise<FieldAnswer>): Promise<void> {
    const { result } = state
    if (!result) return
    clearTimeout(timer)
    const number = ++asked
    try {
      const answer = await request(result)
      if (number === asked) accept(result, answer)
    } catch (error) {
      if (number === asked) throw error
    }
  }
  function ask(): Promise<void> {
    return follow(result => within(ANSWER_TIMEOUT_MS, signal => api.labFields(project, result, signal))).catch(error => {
      if (isUnreachable(error)) later(RETRY_MS)
      else {
        change({ ...emptySession, result: state.result, isFollowed: state.isFollowed, state: 'failed', reason: message(error), tracesState: 'failed' })
        // The server could not decide the state just now and may know it the next time.
        if (error instanceof ApiError && error.status === 409) later(RETRY_MS)
      }
    })
  }
  function start(options: FieldOptions, failed: (error: unknown) => void) {
    if (state.result) started.add(state.result)
    follow(result => requestStart(result, options)).catch(error => { failed(error); void ask() })
  }

  async function requestStart(result: string, options: FieldOptions): Promise<FieldAnswer> {
    try {
      return await within(ANSWER_TIMEOUT_MS, signal => api.labFieldsRun(project, result, options, signal))
    } catch (error) {
      if (isUnreachable(error)) expectLateStart(result)
      throw error
    }
  }
  function expectLateStart(result: string) {
    lateStarts.set(result, Date.now() + LATE_START_MS)
    // Another request may have been answered since, and then nobody would ask any more.
    if (result === state.result && !isActive(state.state)) later(RETRY_MS)
  }
  const mayStartLate = (result: string) => Date.now() < (lateStarts.get(result) ?? 0)

  function accept(result: string, answer: FieldAnswer) {
    if (isActive(answer.state)) started.add(result)
    if (answer.state === 'none' && answer.code !== 'STOPPED' && startOnce(result)) return
    const ready = answer.state === 'ready', newState = answer.state !== state.state
    const id = answer.data_id
    if (!ready) {
      dataAsked++
      loadingId = null
    }
    change({
      state: answer.state, code: answer.code ?? '', reason: answer.reason ?? '', endedBy: answer.ended_by, needsS: answer.needs_seconds,
      elapsedS: answer.elapsed_s ?? 0, progress: answer.progress, limitS: answer.limit_s, projectLimitS: answer.project_limit_s, ahead: answer.ahead,
      isStopping: state.isStopping && isActive(answer.state), options: answer.options, summary: answer.summary,
      isFollowed: state.isFollowed || isActive(answer.state), data: loaded && loaded.id === id ? loaded.data : null, dataFailed: state.dataFailed && id === failedId,
    })
    if (isActive(answer.state)) later(ASK_AGAIN_MS)
    else if (mayStartLate(result)) later(RETRY_MS)
    if (id !== null && !state.data && !state.dataFailed && id !== loadingId) void loadData(result, id)
    if (answer.state === 'waiting' || answer.state === 'recording') return
    const placement = placementKey(answer.options)
    if (placement === tracesPlacement && !(newState && !state.traces.length)) return
    tracesPlacement = placement
    void loadTraces(result)
  }
  function startOnce(result: string): boolean {
    if (!mayStart || started.has(result)) return false
    start({}, () => { /* The state that is asked for next offers to start it by hand. */ })
    return true
  }

  async function loadData(result: string, id: string) {
    const number = ++dataAsked
    loadingId = id
    const fail = (more: Partial<FieldSessionState> = {}) => {
      failedId = id
      change({ dataFailed: true, ...more })
    }
    try {
      const parsed = parseFieldData(await download(signal => api.labFieldsData(project, result, id, signal)))
      if (number !== dataAsked) return
      if (parsed.ok) {
        loaded = { id, data: parsed.data }
        return change({ data: parsed.data })
      }
      console.error(parsed.error)
      fail({ reason: parsed.error })
    } catch (error) {
      if (number !== dataAsked) return
      const isGone = error instanceof ApiError && error.status === 404
      if (!isGone || goneId === id) return fail()
      goneId = id
      void ask()
    } finally {
      if (number === dataAsked) loadingId = null
    }
  }
  async function loadTraces(result: string) {
    const number = ++tracesAsked
    try {
      const { traces, moments, reason } = await download(signal => api.labTraces(project, result, signal))
      if (number === tracesAsked) replaceTraces({ traces, moments, tracesState: 'ready', tracesReason: reason ?? '' })
    } catch {
      if (number === tracesAsked) replaceTraces({ traces: [], moments: [], tracesState: 'failed', tracesReason: '' })
    }
  }
  function replaceTraces(next: Pick<FieldSessionState, 'traces' | 'moments' | 'tracesState' | 'tracesReason'>) {
    samples.clear()
    change({ ...next, record: state.record + 1 })
  }

  function trace(id: string): Promise<FieldSamples> {
    const { result } = state
    if (id.startsWith('b:') || id.startsWith('e:')) return new Promise(resolve => resolve(probeSamples(state.data, id)))
    const known = state.traces.find(item => item.id === id)
    if (!result || !known) return Promise.reject(new Error('This result has no such trace.'))
    const cached = samples.get(id)
    if (cached) return cached
    const loading = download(signal => api.labTrace(project, result, known, signal))
    samples.set(id, loading)
    loading.then(
      ({ x }) => { if (samples.get(id) === loading && !state.recordAxis) change({ recordAxis: x }) },
      () => { if (samples.get(id) === loading) samples.delete(id) },
    )
    return loading
  }

  function calculate(options?: FieldOptions) {
    // An agent's own limit was for its calculation. From here the project's limit counts.
    const { max_seconds: _, ...inUse } = state.options ?? {}
    // The server takes an option that is not named from what the project remembers. So those in use are named, also an automatic one.
    const { remember, ...wanted } = { ...(state.state === 'ready' || isActive(state.state) ? { placement: {}, stack: {} } : {}), ...inUse, ...options }
    // In use from now on, so that a second change before the answer keeps this one.
    change({ options: wanted, isFollowed: true, isStopping: false })
    start({ ...wanted, ...(remember && { remember }) }, onError)
  }

  async function recalculateWith(limitS: number) {
    const { result } = state
    if (!result) return
    try {
      const { max_seconds: projectLimitS } = await within(ANSWER_TIMEOUT_MS, signal => api.labLimit(project, { max_seconds: limitS, raise_only: true }, signal))
      if (state.result !== result) return
      change({ projectLimitS })
      calculate()
    } catch (error) {
      onError(error)
    }
  }

  return {
    get: () => state,
    subscribe: listener => { listeners.add(listener); return () => { listeners.delete(listener) } },
    select: result => {
      if (result === state.result) return
      clearTimeout(timer)
      asked++; dataAsked++; tracesAsked++
      downloads.abort()
      downloads = new AbortController()
      loadingId = failedId = goneId = null
      samples.clear()
      tracesPlacement = null
      loaded = null
      change({ ...emptySession, result })
      void ask()
    },
    allowStart: allowed => { mayStart = allowed; if (state.result && state.state === 'none' && state.code !== 'STOPPED') startOnce(state.result) },
    calculate,
    recalculateWith: limitS => { void recalculateWith(limitS) },
    stop: () => {
      if (!isActive(state.state) || state.isStopping) return
      change({ isStopping: true })
      follow(result => within(ANSWER_TIMEOUT_MS, signal => api.labFieldsStop(project, result, signal))).catch(error => { change({ isStopping: false }); onError(error); void ask() })
    },
    limitChanged: limitS => {
      if (limitS === state.projectLimitS) return
      change({ projectLimitS: limitS })
      if (isActive(state.state)) void ask()
    },
    // The data may be gone because newer results took its room, so ask for the state first.
    retryData: () => { goneId = null; change({ dataFailed: false }); void ask() },
    retryTraces: () => { if (state.result) { change({ tracesState: 'loading' }); void loadTraces(state.result) } },
    trace,
  }
}
