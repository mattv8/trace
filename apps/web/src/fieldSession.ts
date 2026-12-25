import { ApiError, isUnreachable } from './api'
import type { createApi } from './api'
import type { FieldAnswer, FieldCode, FieldMoment, FieldOptions, FieldRunState, FieldSamples, FieldSummary, FieldTrace } from './fieldApi'
import { parseFieldData, type FieldData } from './fieldData'
import { fieldTrace } from './fieldPicture'

export type FieldSessionApi = Pick<ReturnType<typeof createApi>, 'labFields' | 'labFieldsRun' | 'labFieldsData' | 'labTraces' | 'labTrace'>

export interface FieldSessionState {
  /** The result the rest belongs to. */
  result: string | null
  /** Null until the first answer. */
  state: FieldRunState | null
  code: FieldCode | ''
  reason: string
  elapsedS: number
  progress: number
  options: FieldOptions | null
  summary: FieldSummary | null
  data: FieldData | null
  dataFailed: boolean
  traces: FieldTrace[]
  moments: FieldMoment[]
  tracesState: 'loading' | 'ready' | 'failed'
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
  retryData(): void
  retryTraces(): void
  trace(id: string): Promise<FieldSamples>
}

const ASK_AGAIN_MS = 1000
const RETRY_MS = 5000
const ACTIVE: readonly (FieldRunState | null)[] = ['waiting', 'recording', 'calculating']

export const isActive = (state: FieldRunState | null) => ACTIVE.includes(state)

export const emptySession: FieldSessionState = {
  result: null, state: null, code: '', reason: '', elapsedS: 0, progress: 0, options: null, summary: null,
  data: null, dataFailed: false, traces: [], moments: [], tracesState: 'loading', recordAxis: null, record: 0,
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
  const samples = new Map<string, Promise<FieldSamples>>()
  /** The placement of the traces that were asked for last. */
  let tracesPlacement: string | null = null
  let timer: ReturnType<typeof setTimeout> | undefined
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
    return follow(result => api.labFields(project, result)).catch(error => {
      if (isUnreachable(error)) later(RETRY_MS)
      else {
        change({ ...emptySession, result: state.result, state: 'failed', reason: message(error), tracesState: 'failed' })
        // The server could not decide the state just now and may know it the next time.
        if (error instanceof ApiError && error.status === 409) later(RETRY_MS)
      }
    })
  }
  function start(options: FieldOptions, failed: (error: unknown) => void) {
    if (state.result) started.add(state.result)
    follow(result => api.labFieldsRun(project, result, options)).catch(error => { failed(error); void ask() })
  }

  function accept(result: string, answer: FieldAnswer) {
    if (isActive(answer.state)) started.add(result)
    if (answer.state === 'none' && startOnce(result)) return
    const ready = answer.state === 'ready', newState = answer.state !== state.state
    if (!ready) dataAsked++
    change({
      state: answer.state, code: answer.code ?? '', reason: answer.reason ?? '', elapsedS: answer.elapsed_s ?? 0, progress: answer.progress,
      options: answer.options, summary: answer.summary, ...(ready ? {} : { data: null, dataFailed: false }),
    })
    if (isActive(answer.state)) later(ASK_AGAIN_MS)
    if (ready && !state.data && !state.dataFailed) void loadData(result)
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

  async function loadData(result: string) {
    const number = ++dataAsked
    try {
      const parsed = parseFieldData(await api.labFieldsData(project, result))
      if (number !== dataAsked) return
      if (parsed.ok) return change({ data: parsed.data })
      console.error(parsed.error)
      change({ dataFailed: true, reason: parsed.error })
    } catch {
      if (number === dataAsked) change({ dataFailed: true })
    }
  }
  async function loadTraces(result: string) {
    const number = ++tracesAsked
    try {
      const { traces, moments } = await api.labTraces(project, result)
      if (number === tracesAsked) replaceTraces({ traces, moments, tracesState: 'ready' })
    } catch {
      if (number === tracesAsked) replaceTraces({ traces: [], moments: [], tracesState: 'failed' })
    }
  }
  function replaceTraces(next: Pick<FieldSessionState, 'traces' | 'moments' | 'tracesState'>) {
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
    const loading = api.labTrace(project, result, known)
    samples.set(id, loading)
    loading.then(
      ({ x }) => { if (samples.get(id) === loading && !state.recordAxis) change({ recordAxis: x }) },
      () => { if (samples.get(id) === loading) samples.delete(id) },
    )
    return loading
  }

  return {
    get: () => state,
    subscribe: listener => { listeners.add(listener); return () => { listeners.delete(listener) } },
    select: result => {
      if (result === state.result) return
      clearTimeout(timer)
      asked++; dataAsked++; tracesAsked++
      samples.clear()
      tracesPlacement = null
      change({ ...emptySession, result })
      void ask()
    },
    allowStart: allowed => { mayStart = allowed; if (state.result && state.state === 'none') startOnce(state.result) },
    // The server takes an option that is not named from what the project remembers. So those in use are named, also an automatic one.
    calculate: options => {
      const { remember, ...wanted } = { ...(state.state === 'ready' || isActive(state.state) ? { placement: {}, stack: {} } : {}), ...state.options, ...options }
      // In use from now on, so that a second change before the answer keeps this one.
      change({ options: wanted })
      start({ ...wanted, ...(remember && { remember }) }, onError)
    },
    // The data may be gone because newer results took its room, so ask for the state first.
    retryData: () => { change({ dataFailed: false }); void ask() },
    retryTraces: () => { if (state.result) { change({ tracesState: 'loading' }); void loadTraces(state.result) } },
    trace,
  }
}
