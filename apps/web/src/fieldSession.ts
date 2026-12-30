import { ApiError, isUnreachable } from './api'
import type { createApi } from './api'
import type { EarlierFields, FieldAnswer, FieldCode, FieldMoment, FieldOptions, FieldRunState, FieldSamples, FieldSummary, FieldTrace } from './fieldApi'
import { parseFieldData, type FieldData } from './fieldData'
import { fieldTrace } from './fieldPicture'
import { within } from './within'

export type FieldSessionApi = Pick<ReturnType<typeof createApi>, 'labFields' | 'labFieldsRun' | 'labFieldsStop' | 'labLimit' | 'labFieldsData' | 'labTraces' | 'labTrace'>

/** The fields on display. All of it belongs to one finished calculation, whatever is being calculated meanwhile. */
export interface ShownFields {
  /** Names their data. Null where the pictures expired and only the summary is kept. */
  id: string | null
  options: FieldOptions
  summary: FieldSummary | null
  /** The limit they were calculated with. */
  limitS: number | null
  /** Null until it has been loaded. */
  data: FieldData | null
  /** Others are on their way: still being calculated, or being loaded. */
  isEarlier: boolean
}

/** What goes on with the fields of a result, and apart from it in `shown` what there is to see. */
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
  /** What the last calculation was asked for, also while it goes on. */
  options: FieldOptions | null
  shown: ShownFields | null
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
/** So long the state may still change by an order whose outcome is not known. */
const LATE_START_MS = 120_000
const ACTIVE: readonly (FieldRunState | null)[] = ['waiting', 'recording', 'calculating']

export const isActive = (state: FieldRunState | null) => ACTIVE.includes(state)

export const emptySession: FieldSessionState = {
  result: null, state: null, code: '', reason: '', endedBy: null, needsS: null, elapsedS: 0, progress: 0,
  limitS: null, projectLimitS: null, ahead: null, isFollowed: false, isStopping: false, options: null, shown: null,
  dataFailed: false, traces: [], moments: [], tracesState: 'loading', tracesReason: '', recordAxis: null, record: 0,
}

/** What the currents of the pads depend on. */
const placementKey = (options: FieldOptions) => JSON.stringify(Object.entries(options.placement ?? {}).sort())

const message = (error: unknown) => error instanceof Error ? error.message : 'Request failed'

/** The fields that can be seen by now: the finished ones, the summary that is kept, or those from before the calculation that goes on. */
function readableFields({ state, data_id: id, options, summary, limit_s: limitS, earlier }: FieldAnswer): EarlierFields | null {
  if (state === 'ready' && id !== null) return { data_id: id, options, summary, limit_s: limitS }
  if (state === 'evicted' && summary) return { data_id: null, options, summary, limit_s: limitS }
  return isActive(state) && earlier ? earlier : null
}

function probeSamples(data: FieldData | null, id: string): FieldSamples {
  const [kind, place] = id.split(':')
  const [x, y, height] = place.split(',').map(Number)
  const values = data && fieldTrace(data, kind === 'b' ? 'magnetic' : 'electric', [x, y], height)
  if (!data || !values) throw new Error('The fields have no value at this point.')
  return { x: data.axis, values, imaginary: null }
}

/** `prepare` gets new fields ready to be drawn before they take the place of others. */
export function createFieldSession(api: FieldSessionApi, project: string, onError: (error: unknown) => void, prepare: (data: FieldData) => Promise<void> = async () => {}): FieldSession {
  const listeners = new Set<() => void>()
  let state = emptySession
  let mayStart = false
  /** Results that need no automatic start: started here, or seen while they were calculated. */
  const started = new Set<string>()
  /** Until when a start of a result may still take effect that got no answer, or one after a later order. No other answer says that it will not. */
  const lateStarts = new Map<string, number>()
  const samples = new Map<string, Promise<FieldSamples>>()
  /** What the traces that were asked for last belong to. The id is null while their calculation goes on and nothing earlier is shown. */
  let tracesOf: { id: string | null; placement: string } | null = null
  let timer: ReturnType<typeof setTimeout> | undefined
  /** What the server has to show by its last answer. */
  let readable: EarlierFields | null = null
  /** The data sets that are on their way, that could not be loaded, and that the server no longer had when it was asked for them. */
  let loadingId: string | null = null, failedId: string | null = null, goneId: string | null = null
  /** Ends the downloads of a result once another one is open. */
  let downloads = new AbortController()
  /** Each counts requests of one kind; only the answer to the last one is used. */
  let asked = 0, dataAsked = 0, tracesAsked = 0
  /** The start or Stop without an answer yet, as counted in `asked`. */
  let ordered = 0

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

  async function follow(request: (result: string) => Promise<FieldAnswer>, isOrder = false): Promise<void> {
    const { result } = state
    if (!result) return
    clearTimeout(timer)
    const number = ++asked
    if (isOrder) ordered = number
    try {
      const answer = await request(result)
      if (number === asked) {
        ordered = 0
        accept(result, answer)
      } else if (isOrder) {
        // The server may have taken it after what was asked for later, so the last answer may not be the last state.
        expectLateStart(result)
      }
    } catch (error) {
      if (number !== asked) return
      ordered = 0
      throw error
    }
  }
  async function ask(): Promise<void> {
    // The answer to a start or a Stop says the state as well, and a newer one than a question before it.
    if (ordered === asked) return
    return follow(result => within(ANSWER_TIMEOUT_MS, signal => api.labFields(project, result, signal))).catch(error => {
      // The server could not decide the state just now and may know it the next time.
      const isUndecided = error instanceof ApiError && error.status === 409
      if (!isUnreachable(error) && !(isUndecided && state.shown)) {
        readable = null
        change({ ...emptySession, result: state.result, isFollowed: state.isFollowed, state: 'failed', reason: message(error), tracesState: 'failed' })
      }
      if (isUnreachable(error) || isUndecided) later(RETRY_MS)
    })
  }
  function start(options: FieldOptions, failed: (error: unknown) => void) {
    if (state.result) started.add(state.result)
    follow(result => requestStart(result, options), true).catch(error => { failed(error); void ask() })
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

  /** While expired fields are calculated again, their kept summary stays on show until the new fields are ready. */
  function keptSummary(next: FieldRunState): EarlierFields | null {
    const kept = state.shown
    return isActive(next) && kept && kept.id === null && kept.summary
      ? { data_id: null, options: kept.options, summary: kept.summary, limit_s: kept.limitS }
      : null
  }

  function accept(result: string, answer: FieldAnswer) {
    if (isActive(answer.state)) started.add(result)
    if (answer.state === 'none' && answer.code !== 'STOPPED' && startOnce(result)) return
    const isNewState = answer.state !== state.state
    readable = readableFields(answer) ?? keptSummary(answer.state)
    const id = readable?.data_id ?? null
    if (id !== loadingId) {
      dataAsked++
      loadingId = null
    }
    change({
      state: answer.state, code: answer.code ?? '', reason: answer.reason ?? '', endedBy: answer.ended_by, needsS: answer.needs_seconds,
      elapsedS: answer.elapsed_s ?? 0, progress: answer.progress, limitS: answer.limit_s, projectLimitS: answer.project_limit_s, ahead: answer.ahead,
      isStopping: state.isStopping && isActive(answer.state), options: answer.options, shown: shownBeside(readable, answer.state),
      isFollowed: state.isFollowed || isActive(answer.state), dataFailed: state.dataFailed && id === failedId,
    })
    if (isActive(answer.state)) later(ASK_AGAIN_MS)
    else if (mayStartLate(result)) later(RETRY_MS)
    // Expired pictures have no data to load: the kept summary is all there is.
    if (readable && id !== null && !hasShown(readable) && !state.dataFailed && id !== loadingId) void loadData(result, readable, id)
    if (state.shown && state.shown.id !== id) return // Its traces come together with its data.
    if (!readable && (answer.state === 'waiting' || answer.state === 'recording')) {
      // The simulation may run again, and its new record can have other samples.
      tracesOf = null
      return
    }
    const wanted = { id, placement: placementKey(readable?.options ?? answer.options) }
    const isLoaded = haveTraces(wanted)
    tracesOf = wanted
    if (!isLoaded || (isNewState && !state.traces.length)) void loadTraces(result, id)
  }
  /** The traces of a calculation that went on are still those of its fields when they are published. */
  const haveTraces = ({ id, placement }: { id: string | null; placement: string }) =>
    !!tracesOf && (tracesOf.id === null ? tracesOf.placement === placement : tracesOf.id === id)
  const hasShown = ({ data_id: id }: EarlierFields) => state.shown?.id === id && !!state.shown.data

  /** Fields with a picture stay until the data of others has been loaded, so that the board is never empty between the two. */
  function shownBeside(fields: EarlierFields | null, newState: FieldRunState): ShownFields | null {
    if (!fields) return null
    const { shown } = state
    if (fields.data_id === null) return shownFrom(fields, null, newState)
    if (shown?.data && shown.id !== fields.data_id) return { ...shown, isEarlier: true }
    return shownFrom(fields, shown?.id === fields.data_id ? shown.data : null, newState)
  }
  const shownFrom = ({ data_id: id, options, summary, limit_s: limitS }: EarlierFields, data: FieldData | null, newState: FieldRunState | null): ShownFields =>
    ({ id, options, summary, limitS, data, isEarlier: isActive(newState) })

  function startOnce(result: string): boolean {
    if (!mayStart || started.has(result)) return false
    start({}, () => { /* The state that is asked for next offers to start it by hand. */ })
    return true
  }

  async function loadData(result: string, { options }: EarlierFields, id: string) {
    const number = ++dataAsked
    loadingId = id
    const fail = (more: Partial<FieldSessionState> = {}) => {
      failedId = id
      change({ dataFailed: true, ...more })
    }
    try {
      const bringsTraces = !!state.shown?.data && tracesOf?.id !== id
      const [buffer, traces] = await Promise.all([
        download(signal => api.labFieldsData(project, result, id, signal)),
        bringsTraces ? readTraces(result, id) : null,
      ])
      if (number !== dataAsked) return
      const parsed = parseFieldData(buffer)
      if (!parsed.ok) {
        console.error(parsed.error)
        return fail({ reason: parsed.error })
      }
      if (state.shown?.data) await prepare(parsed.data).catch(() => { /* It can still be prepared when it is drawn. */ })
      if (number !== dataAsked) return
      const shown = shownFrom(readable!, parsed.data, state.state)
      if (!traces) return change({ shown })
      tracesAsked++
      tracesOf = { id, placement: placementKey(options) }
      replaceTraces(traces, { shown })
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
  type Traces = Pick<FieldSessionState, 'traces' | 'moments' | 'tracesState' | 'tracesReason'>
  async function readTraces(result: string, dataId: string | null | undefined): Promise<Traces> {
    try {
      const { traces, moments, reason } = await download(signal => api.labTraces(project, result, dataId, signal))
      return { traces, moments, tracesState: 'ready', tracesReason: reason ?? '' }
    } catch {
      return { traces: [], moments: [], tracesState: 'failed', tracesReason: '' }
    }
  }
  async function loadTraces(result: string, dataId: string | null | undefined) {
    const number = ++tracesAsked
    const traces = await readTraces(result, dataId)
    if (number === tracesAsked) replaceTraces(traces)
  }
  function replaceTraces(next: Traces, more: Pick<FieldSessionState, 'shown'> | null = null) {
    samples.clear()
    change({ ...next, ...more, recordAxis: null, record: state.record + 1 })
  }

  function trace(id: string): Promise<FieldSamples> {
    const { result } = state
    if (id.startsWith('b:') || id.startsWith('e:')) return new Promise(resolve => resolve(probeSamples(state.shown?.data ?? null, id)))
    const known = state.traces.find(item => item.id === id)
    if (!result || !known) return Promise.reject(new Error('This result has no such trace.'))
    const cached = samples.get(id)
    if (cached) return cached
    const loading = download(signal => api.labTrace(project, result, known, state.shown?.id, signal))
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
      readable = null
      samples.clear()
      tracesOf = null
      change({ ...emptySession, result })
      void ask()
    },
    allowStart: allowed => { mayStart = allowed; if (state.result && state.state === 'none' && state.code !== 'STOPPED') startOnce(state.result) },
    calculate,
    recalculateWith: limitS => { void recalculateWith(limitS) },
    stop: () => {
      if (!isActive(state.state) || state.isStopping) return
      change({ isStopping: true })
      follow(result => within(ANSWER_TIMEOUT_MS, signal => api.labFieldsStop(project, result, signal)), true).catch(error => { change({ isStopping: false }); onError(error); void ask() })
    },
    limitChanged: limitS => {
      if (limitS === state.projectLimitS) return
      change({ projectLimitS: limitS })
      if (isActive(state.state)) void ask()
    },
    // The data may be gone because newer results took its room, so ask for the state first.
    retryData: () => { goneId = null; change({ dataFailed: false }); void ask() },
    retryTraces: () => { if (state.result) { change({ tracesState: 'loading' }); void loadTraces(state.result, state.shown?.id) } },
    trace,
  }
}
