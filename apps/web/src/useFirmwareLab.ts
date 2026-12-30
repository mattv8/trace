import { useEffect, useRef, useState } from 'react'
import { abortableWait } from './abortableWait'
import { ApiError, NetworkError, type createApi } from './api'
import type { FirmwareCapabilities, FirmwareEndings, FirmwareHistory, FirmwareRun, FirmwareTimes } from './firmwareLive'
import { isRequested, startFirmware, type StartRequest } from './firmwareStart'
import type { UploadPayload } from './labUpload'
import { isActive, notYetListed, reuseNotice, withRun, type StartedRun } from './labFirmwareState'
import { isFromThisPerson } from './labOpenRuns'
import { problemText, START_UNKNOWN, type LabAction } from './labProblems'
import { chipTimeRequest } from './labRecord'
import { within } from './within'
import type { RevisionMeta } from './RevisionSelect'

/** The button that was refused: one of the device card, Record, or one in the record of a run. */
export type ProblemPlace = 'device' | 'record' | `again ${string}` | `experiment ${string}`
export type DeviceNote = { busy: '' | 'upload' | 'power' | 'run' | 'reuse'; problems: Partial<Record<ProblemPlace, string>>; notice: string; uploadProblem: string; uploadOpen: boolean }
type Options = { revisionMeta?: RevisionMeta; api: ReturnType<typeof createApi>; name: string; revision: string; visible(): boolean; onUnauthorized(error: unknown): void }
type Context = {
  api: Options['api']; name: string; revision: string; active: boolean
  busy: Set<string>; pending: Map<string, StartedRun>; history: FirmwareHistory | null
  /** Every run that an answer has named. */
  known: Set<string>
  closed: AbortController
  capabilitiesRequest: number; historyRequest: number
}
const EMPTY_NOTE: DeviceNote = { busy: '', problems: {}, notice: '', uploadProblem: '', uploadOpen: false }
const POLL_MS = 3000
const ANSWER_TIMEOUT_MS = 10_000
/** The server may have to wait for the books of the owner before it takes a run. */
const START_TIMEOUT_MS = 20_000

/** What to say at a button. */
export const problemAt = ({ problems }: Pick<DeviceNote, 'problems'>, place: ProblemPlace): string => problems[place] ?? ''
const withProblem = ({ problems }: Pick<DeviceNote, 'problems'>, place: ProblemPlace, text: string): Pick<DeviceNote, 'problems'> => ({ problems: { ...problems, [place]: text } })

type StartOptions = { place?: ProblemPlace; prepare?: () => Promise<void> }
type Task = { ref: string; action: Extract<LabAction, 'upload' | 'run' | 'reuse'>; place?: ProblemPlace }

/** A new press clears only what stands at its own button. */
export const pressed = (note: DeviceNote, { action, place = 'device' }: Pick<Task, 'action' | 'place'>): DeviceNote =>
  ({ ...note, ...withProblem(note, place, ''), busy: action, notice: '', ...(action === 'upload' ? { uploadProblem: '' } : {}) })

export function useFirmwareLab(options: Options) {
  const { api, name, revision } = options
  const optionsRef = useRef(options)
  optionsRef.current = options
  const contextRef = useRef<Context | null>(null)
  const [capabilities, setCapabilities] = useState<FirmwareCapabilities | null>(null)
  const [history, setHistory] = useState<FirmwareHistory | null>(null)
  const [loadProblem, setLoadProblem] = useState('')
  const [notes, setNotes] = useState<Record<string, DeviceNote>>({})
  const notesRef = useRef<Record<string, DeviceNote>>({})
  const [started, setStarted] = useState<ReadonlySet<string>>(() => new Set())

  function valid(context: Context): boolean {
    return context.active && contextRef.current === context
  }
  function unauthorized(error: unknown) {
    if (error instanceof ApiError && error.status === 401) optionsRef.current.onUnauthorized(error)
  }
  function updateNote(context: Context, ref: string, change: Partial<DeviceNote>) {
    if (!valid(context)) return
    notesRef.current = { ...notesRef.current, [ref]: { ...EMPTY_NOTE, ...notesRef.current[ref], ...change } }
    setNotes(notesRef.current)
  }
  const noteOf = (ref: string): DeviceNote => notesRef.current[ref] ?? EMPTY_NOTE
  function sayAt(context: Context, { ref, place = 'device' }: Pick<Task, 'ref' | 'place'>, problem: string) {
    updateNote(context, ref, withProblem(noteOf(ref), place, problem))
  }
  async function fetchCapabilities({ api, name, revision, known }: Context): Promise<FirmwareCapabilities> {
    const answer = await within(ANSWER_TIMEOUT_MS, signal => api.firmwareCapabilities(name, revision, signal))
    if (answer.revision !== revision) throw new Error('Firmware data returned for a different revision.')
    answer.runs.forEach(({ id }) => known.add(id))
    return answer
  }
  async function refreshCapabilities(context: Context): Promise<void> {
    const request = ++context.capabilitiesRequest
    const askedAt = performance.now()
    try {
      const answer = await fetchCapabilities(context)
      if (!valid(context) || request !== context.capabilitiesRequest) return
      context.pending = notYetListed(context.pending, { listed: answer.runs, askedAt })
      let runs = answer.runs
      for (const { run } of [...context.pending.values()].reverse()) runs = withRun(runs, run)
      setCapabilities({ ...answer, runs })
      setLoadProblem('')
    } catch (error) {
      if (valid(context) && request === context.capabilitiesRequest) {
        unauthorized(error)
        setLoadProblem(error instanceof NetworkError ? problemText(error, 'run') : error instanceof Error ? error.message : String(error))
      }
    }
  }
  async function refreshHistory(context: Context): Promise<void> {
    const request = ++context.historyRequest
    try {
      const answer = await within(ANSWER_TIMEOUT_MS, signal => context.api.firmwareHistory(context.name, context.revision, signal))
      if (!valid(context) || request !== context.historyRequest || answer.revision !== context.revision) return
      context.history = answer
      setHistory(answer)
    } catch (error) {
      if (valid(context) && request === context.historyRequest) unauthorized(error)
    }
  }
  function rememberIn(context: Context, run: FirmwareRun) {
    if (!valid(context) || run.revision !== context.revision) return
    context.pending.set(run.id, { run, at: performance.now() })
    context.known.add(run.id)
    setCapabilities(previous => previous ? { ...previous, runs: withRun(previous.runs, run) } : previous)
    setStarted(previous => new Set([...previous, run.id]))
  }

  useEffect(() => {
    const context: Context = { api, name, revision, active: true, busy: new Set(), pending: new Map(), history: null, known: new Set(), closed: new AbortController(), capabilitiesRequest: 0, historyRequest: 0 }
    contextRef.current = context
    notesRef.current = {}
    setCapabilities(null); setHistory(null); setLoadProblem(''); setNotes({}); setStarted(new Set())
    let timer: ReturnType<typeof setTimeout> | undefined
    async function poll() {
      if (!valid(context)) return
      if (optionsRef.current.visible()) {
        await refreshCapabilities(context)
        if (context.history?.older.some(isActive)) await refreshHistory(context)
      }
      if (valid(context)) timer = setTimeout(poll, POLL_MS)
    }
    void refreshHistory(context)
    void refreshCapabilities(context)
    timer = setTimeout(poll, POLL_MS)
    return () => { context.active = false; context.closed.abort(); if (timer) clearTimeout(timer) }
  }, [api, name, revision])

  async function perform<T>({ ref, action, place = 'device' }: Task, task: (context: Context) => Promise<T>, success: (context: Context, result: T) => Promise<void>): Promise<T | null> {
    const context = contextRef.current
    if (!context || !valid(context) || context.busy.has(ref) || notesRef.current[ref]?.busy) return null
    context.busy.add(ref)
    updateNote(context, ref, pressed(noteOf(ref), { action, place }))
    try {
      const result = await task(context)
      if (!valid(context)) return null
      await success(context, result)
      return valid(context) ? result : null
    } catch (error) {
      if (valid(context)) {
        unauthorized(error)
        if (action === 'upload') updateNote(context, ref, { uploadProblem: problemText(error, action) })
        else sayAt(context, { ref, place }, problemText(error, action))
      }
      return null
    } finally {
      context.busy.delete(ref)
      updateNote(context, ref, { busy: '' })
    }
  }

  async function upload(ref: string, payload: UploadPayload): Promise<boolean> {
    const result = await perform({ ref, action: 'upload' }, context => 'flash' in payload
      ? context.api.firmwareRegister(context.name, { expected: context.revision, ref, ...payload })
      : context.api.firmwareBuild(context.name, { expected: context.revision, ref, ...payload }), async context => {
      updateNote(context, ref, { uploadOpen: false })
      await Promise.all([refreshCapabilities(context), refreshHistory(context)])
    })
    return result !== null
  }
  /** The own run that was made since `before`, as asked for. Runs of others can look the same, so each says itself whose it is. */
  async function findStarted(context: Context, request: StartRequest, before: ReadonlySet<string>): Promise<FirmwareRun | null> {
    const { runs } = await fetchCapabilities(context)
    for (const { id } of runs.filter(run => !before.has(run.id) && isRequested(run, request))) {
      const run = await within(ANSWER_TIMEOUT_MS, signal => context.api.firmwareRunStatus(context.name, id, signal))
      if (run.work && isFromThisPerson(run.work)) return run
    }
    return null
  }
  /** Null if nothing was started, which stands at the button then. The device stays busy until this is certain. */
  function start(request: StartRequest, send: (context: Context, body: { expected: string; ref: string }, signal: AbortSignal) => Promise<FirmwareRun>, { place, prepare }: StartOptions = {}): Promise<FirmwareRun | null> {
    const { ref } = request
    return perform({ ref, action: 'run', place }, async context => {
      await prepare?.()
      const before = new Set(context.known)
      return startFirmware({
        send: () => within(START_TIMEOUT_MS, signal => send(context, { expected: context.revision, ref }, signal)),
        find: () => findStarted(context, request, before),
        onUnknown: () => sayAt(context, { ref, place }, START_UNKNOWN),
        wait: milliseconds => abortableWait(milliseconds, context.closed.signal),
      })
    }, async (context, run) => {
      sayAt(context, { ref, place }, '')
      rememberIn(context, run)
    })
  }
  const record = (ref: string, endNs: number, options: StartOptions = { place: 'record' }) =>
    start({ ref, kind: 'start', endNs }, ({ api, name }, body, signal) => api.firmwareStart(name, { ...body, ...chipTimeRequest(capabilities?.limits, endNs) }, signal), options)
  const qualify = (ref: string, scenarioId: string, options?: StartOptions) =>
    start({ ref, kind: 'qualification', scenarioId }, ({ api, name }, body, signal) => api.firmwareRun(name, { ...body, scenario_id: scenarioId }, signal), options)
  const experiment = (ref: string, scenarioId: string, { source, ...options }: StartOptions & { source?: string } = {}) =>
    start({ ref, kind: 'experiment', scenarioId }, ({ api, name }, body, signal) =>
      api.firmwareExperiment(name, { ...body, scenario_id: scenarioId, kind: 'experiment', ...(source ? { source_run: source } : {}) }, signal), options)
  /** Starts an ended run again from power-on, with its own chip time or scenario. `prepare` comes before it. */
  function repeat({ id, ref, kind, scenario }: FirmwareRun, prepare: () => Promise<void>): Promise<FirmwareRun | null> {
    const options: StartOptions = { place: `again ${id}`, prepare }
    if (kind === 'start') return record(ref, scenario.end_ns, options)
    return kind === 'qualification' ? qualify(ref, scenario.id, options) : experiment(ref, scenario.id, { source: id, ...options })
  }
  async function reuse(ref: string): Promise<boolean> {
    const context = contextRef.current
    const from = context?.history?.reusable[ref]?.revision
    if (!from) return false
    const result = await perform({ ref, action: 'reuse' }, current => current.api.firmwareReuse(current.name, { expected: current.revision, ref, from_revision: from }), async (current, answer) => {
      updateNote(current, ref, { notice: reuseNotice(answer, from, optionsRef.current.revisionMeta) })
      await Promise.all([refreshCapabilities(current), refreshHistory(current)])
    })
    return result !== null
  }

  return {
    capabilities, history,
    times: { ...(history?.times ?? {}), ...(capabilities?.times ?? {}) } as Record<string, FirmwareTimes>,
    endings: { ...(history?.endings ?? {}), ...(capabilities?.endings ?? {}) } as FirmwareEndings,
    loadProblem,
    retry: () => { const context = contextRef.current; if (context && valid(context)) { void refreshCapabilities(context); void refreshHistory(context) } },
    isStarting: Object.values(notes).some(({ busy }) => busy === 'run'),
    note: (ref: string) => notes[ref] ?? EMPTY_NOTE,
    setNote: (ref: string, change: Partial<DeviceNote>) => { if (contextRef.current) updateNote(contextRef.current, ref, change) },
    clearProblem: (ref: string, place: ProblemPlace) => { if (contextRef.current) sayAt(contextRef.current, { ref, place }, '') },
    upload, record, qualify, experiment, repeat, reuse,
    remember: (run: FirmwareRun) => { if (contextRef.current) rememberIn(contextRef.current, run) },
    started,
  }
}
