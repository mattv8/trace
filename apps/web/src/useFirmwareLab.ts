import { useEffect, useRef, useState } from 'react'
import { ApiError, NetworkError, type createApi } from './api'
import type { FirmwareCapabilities, FirmwareEndings, FirmwareHistory, FirmwareRun, FirmwareTimes } from './firmwareLive'
import type { UploadPayload } from './labUpload'
import { isActive, reuseNotice, withRun } from './labFirmwareState'
import { problemText, type LabAction } from './labProblems'

export type DeviceNote = { busy: '' | 'upload' | 'power' | 'run' | 'reuse'; problem: string; notice: string; uploadProblem: string; uploadOpen: boolean }
type Options = { api: ReturnType<typeof createApi>; name: string; revision: string; visible(): boolean; onUnauthorized(error: unknown): void }
type Context = {
  api: Options['api']; name: string; revision: string; active: boolean
  busy: Set<string>; pending: Map<string, FirmwareRun>; history: FirmwareHistory | null
  capabilitiesRequest: number; historyRequest: number
}
const EMPTY_NOTE: DeviceNote = { busy: '', problem: '', notice: '', uploadProblem: '', uploadOpen: false }
const POLL_MS = 3000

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
  async function refreshCapabilities(context: Context): Promise<void> {
    const request = ++context.capabilitiesRequest
    try {
      const answer = await context.api.firmwareCapabilities(context.name, context.revision)
      if (!valid(context) || request !== context.capabilitiesRequest) return
      if (answer.revision !== context.revision) throw new Error('Firmware data returned for a different revision.')
      for (const run of answer.runs) context.pending.delete(run.id)
      let runs = answer.runs
      for (const run of [...context.pending.values()].reverse()) runs = withRun(runs, run)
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
      const answer = await context.api.firmwareHistory(context.name, context.revision)
      if (!valid(context) || request !== context.historyRequest || answer.revision !== context.revision) return
      context.history = answer
      setHistory(answer)
    } catch (error) {
      if (valid(context) && request === context.historyRequest) unauthorized(error)
    }
  }
  function rememberIn(context: Context, run: FirmwareRun) {
    if (!valid(context) || run.revision !== context.revision) return
    context.pending.set(run.id, run)
    setCapabilities(previous => previous ? { ...previous, runs: withRun(previous.runs, run) } : previous)
    setStarted(previous => new Set([...previous, run.id]))
  }

  useEffect(() => {
    const context: Context = { api, name, revision, active: true, busy: new Set(), pending: new Map(), history: null, capabilitiesRequest: 0, historyRequest: 0 }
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
    return () => { context.active = false; if (timer) clearTimeout(timer) }
  }, [api, name, revision])

  async function perform<T>(ref: string, action: Extract<LabAction, 'upload' | 'run' | 'reuse'>, task: (context: Context) => Promise<T>, success: (context: Context, result: T) => Promise<void>): Promise<T | null> {
    const context = contextRef.current
    if (!context || !valid(context) || context.busy.has(ref) || notesRef.current[ref]?.busy) return null
    context.busy.add(ref)
    updateNote(context, ref, { busy: action, problem: '', notice: '', ...(action === 'upload' ? { uploadProblem: '' } : {}) })
    try {
      const result = await task(context)
      if (!valid(context)) return null
      await success(context, result)
      return valid(context) ? result : null
    } catch (error) {
      if (valid(context)) {
        unauthorized(error)
        updateNote(context, ref, action === 'upload' ? { uploadProblem: problemText(error, action) } : { problem: problemText(error, action) })
      }
      return null
    } finally {
      context.busy.delete(ref)
      updateNote(context, ref, { busy: '' })
    }
  }

  async function upload(ref: string, payload: UploadPayload): Promise<boolean> {
    const result = await perform(ref, 'upload', context => 'flash' in payload
      ? context.api.firmwareRegister(context.name, { expected: context.revision, ref, ...payload })
      : context.api.firmwareBuild(context.name, { expected: context.revision, ref, ...payload }), async context => {
      updateNote(context, ref, { uploadOpen: false })
      await Promise.all([refreshCapabilities(context), refreshHistory(context)])
    })
    return result !== null
  }
  /** Null if it was refused, which stands beside the device then. */
  function start(ref: string, request: (context: Context, body: { expected: string; ref: string }) => Promise<FirmwareRun>): Promise<FirmwareRun | null> {
    return perform(ref, 'run', context => request(context, { expected: context.revision, ref }), async (context, run) => { rememberIn(context, run) })
  }
  const record = (ref: string, endNs: number) => start(ref, ({ api, name }, body) => api.firmwareStart(name, { ...body, end_ns: endNs }))
  const qualify = (ref: string, id: string) => start(ref, ({ api, name }, body) => api.firmwareRun(name, { ...body, scenario_id: id }))
  const experiment = (ref: string, id: string) => start(ref, ({ api, name }, body) => api.firmwareExperiment(name, { ...body, scenario_id: id, kind: 'experiment' }))
  /** Starts an ended run again from power-on, with its own chip time or scenario. `prepare` comes before it. */
  function repeat({ id, ref, kind, scenario }: FirmwareRun, prepare: () => Promise<void>): Promise<FirmwareRun | null> {
    return start(ref, async ({ api, name }, body) => {
      await prepare()
      if (kind === 'start') return api.firmwareStart(name, { ...body, end_ns: scenario.end_ns })
      if (kind === 'qualification') return api.firmwareRun(name, { ...body, scenario_id: scenario.id })
      return api.firmwareExperiment(name, { ...body, scenario_id: scenario.id, kind: 'experiment', source_run: id })
    })
  }
  async function reuse(ref: string): Promise<boolean> {
    const context = contextRef.current
    const from = context?.history?.reusable[ref]?.revision
    if (!from) return false
    const result = await perform(ref, 'reuse', current => current.api.firmwareReuse(current.name, { expected: current.revision, ref, from_revision: from }), async (current, answer) => {
      updateNote(current, ref, { notice: reuseNotice(answer, from) })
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
    /** Reads the ended runs again, those of older revisions too. Never fails: the page asks again by itself. */
    refresh: async () => { const context = contextRef.current; if (context && valid(context)) await Promise.all([refreshCapabilities(context), refreshHistory(context)]) },
    isStarting: Object.values(notes).some(({ busy }) => busy === 'run'),
    note: (ref: string) => notes[ref] ?? EMPTY_NOTE,
    setNote: (ref: string, change: Partial<DeviceNote>) => { if (contextRef.current) updateNote(contextRef.current, ref, change) },
    upload, record, qualify, experiment, repeat, reuse,
    remember: (run: FirmwareRun) => { if (contextRef.current) rememberIn(contextRef.current, run) },
    started,
  }
}
