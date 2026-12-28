import { ApiError, isUnreachable } from './api'
import type { createApi } from './api'
import type { FirmwareRun } from './firmwareLive'
import { isFirmwareRun } from './lab'
import type { LabAnyRun, LabFirmwareRun, LabReport, LabResultSummary, LabRun, LabRunDetail, LabRunList, LabSettings, LabStoredResult } from './lab'
import { cacheReport, expectedSummary, firstResult, loadReport, matchRun, storedCopies } from './labCircuitState'
import { endedBeyond, isActive, newestEnded } from './labFirmwareState'
import { clockSeconds, hasResult, isFromThisPerson, isOpen, newRunId, nextClock, nextEstimate, onArrival, runNews, runSubject, runTitle, sameRequest, stoppedClock } from './labOpenRuns'
import type { Estimate, RunClock } from './labOpenRuns'
import { readLabState, writeLabState } from './labPart'
import { minutesText } from './openRunTexts'
import { within } from './within'

export type LabRunSessionApi = Pick<ReturnType<typeof createApi>, 'labRunStart' | 'labOpenRuns' | 'labOpenRun' | 'labRunStop' | 'labLimit' | 'labResults' | 'labResult' | 'firmwareRunStatus'>

type Request = { revision: string; settings: LabSettings }

/** The result on display. */
type ShownResult = Pick<LabStoredResult, 'report' | 'additional_diagnostics'> & {
  /** Empty while the report has no stored copy that is known. */
  id: string
  sent: LabSettings
  /** It came by itself when its run ended. */
  isFromRun: boolean
}

type Starting = { revision: string; again: string | null }

export type LabRunSessionState = {
  /** The viewed revision, which what is shown and selected belongs to. */
  revision: string
  /** What the server knows of runs that are open or left no result. */
  runs: LabRun[]
  /** The same of runs of the emulated chip. One that is over stays open until its detail is there. */
  firmware: LabFirmwareRun[]
  /** The detail of runs of the chip that ended while the page was open, by the id of the firmware routes, until the list of ended ones has them. */
  endedFirmware: ReadonlyMap<string, FirmwareRun>
  /** So many emulators the server has, null until it is known. */
  places: number | null
  estimates: ReadonlyMap<string, Estimate>
  clocks: ReadonlyMap<string, RunClock>
  stopping: ReadonlySet<string>
  dismissed: readonly string[]
  isOffline: boolean
  /** The time limit of the project in seconds, null until it is known. */
  limitS: number | null
  /** The press that has no answer yet. `again` is the ended run it repeats. */
  starting: Starting | null
  results: LabResultSummary[]
  isListLoaded: boolean
  listError: string
  selected: string
  /** Stands for the shown report in the list until the server lists it. */
  expected: LabResultSummary | null
  shown: ShownResult | null
  /** The shown result came a moment ago. */
  isJustShown: boolean
  isDetailBusy: boolean
  detailError: string
  /** Results that were on display in this browser, and so are not new any more. */
  seen: ReadonlySet<string>
  error: string
  /** For `#lab-run-announce`. */
  announcement: string
  /** The entry that should get the focus, a new object each time. */
  focusRequest: { id: string } | null
  /** The own run that started last, in either part. */
  lastStarted: string
  /** What became of runs that have gone from the list: a result, the row of a run of the chip, or another run in their place. */
  becameResult: ReadonlyMap<string, string>
  successors: ReadonlyMap<string, string>
}

export type LabRunView = {
  revision: string
  /** Lab is the open tab. */
  isVisible: boolean
  /** So is its Circuit part, which shows the results. */
  showsResults: boolean
  canRun: boolean
}

type Options = {
  api: LabRunSessionApi
  project: string
  storageKey: string
  onError: (error: unknown) => void
  /** A result is shown because its run ended. */
  onShown: (report: LabReport, wasQuick: boolean) => void
}

const ASK_AGAIN_MS = 1000
const REST_MS = 10_000
const OFFLINE_AFTER_MS = 5000
const ANSWER_TIMEOUT_MS = 10_000
/** A report can have more than 8 MiB. */
const REPORT_TIMEOUT_MS = 60_000
/** So long the end of a run waits for its report, so that the list and the display change in one step. */
const REPORT_PATIENCE_MS = 2000
/** The server waits so long for the end of a run before it answers Stop. */
const STOP_WAIT_MS = 3000
const JUST_SHOWN_MS = 1000
/** How often the page asks for ended runs of the chip that no list would name. */
const RECHECK_MS = 30_000
const MS_PER_S = 1000
/** How long the first request waits for the report. A run that takes longer gets an entry. */
const WAIT_S = 1
/** Until then the answer to a press is on its way, and a list that names the run is ahead of it. */
const ENTRY_AFTER_MS = 2000
/** More than a project has in a day, for which the server keeps them. */
const MOST_DISMISSED = 200
/** More than a project stores. */
const MOST_SEEN = 100
const NOT_FOUND = 404
const FIRST_REFUSAL = 400, FIRST_SERVER_ERROR = 500
/** The ids of runs of the chip in the list of runs. The rest is the id that the firmware routes take. */
const FIRMWARE_PREFIX = 'fw-'
export const firmwareRunId = (id: string): string => `${FIRMWARE_PREFIX}${id}`
const NO_LONGER_STORED = 'This result is no longer stored.'

const message = (error: unknown) => error instanceof Error ? error.message : 'Request failed'
const isMissing = (error: unknown) => error instanceof ApiError && error.status === NOT_FOUND
/** The server understood the request and started nothing. */
const isRefusal = (error: unknown) => error instanceof ApiError && error.status >= FIRST_REFUSAL && error.status < FIRST_SERVER_ERROR
const pause = (milliseconds: number) => new Promise<void>(done => { setTimeout(done, milliseconds) })

export const nothingShown = { selected: '', expected: null, shown: null, isJustShown: false, isDetailBusy: false, detailError: '' }

type Arrived = { runId: string; revision: string; sent: LabSettings; title: string } & ({ report: LabReport; result?: undefined } | { result: string; report?: undefined })
/** A press whose request has no answer yet. */
type Press = {
  request: Request
  /** The ended run that it repeats. */
  again: string | null
  at: number
  starting: Starting | null
  /** What a refusal gives back. */
  before: { lastPressed: string; isTouched: boolean }
  /** The result of the run pressed before, which only this press kept from being shown. */
  passedOver: Arrived | null
}

/** The runs of one project: what runs, what ended, which result is shown. Lives as long as the page shows the project. */
export function createLabRunSession({ api, project, storageKey, onError, onShown }: Options) {
  const listeners = new Set<() => void>()
  let state: LabRunSessionState = {
    ...nothingShown, revision: '', runs: [], firmware: [], endedFirmware: new Map(), places: null, estimates: new Map(), clocks: new Map(), stopping: new Set(), dismissed: readLabState(storageKey).dismissedRuns ?? [],
    isOffline: false, limitS: null, starting: null, results: [], isListLoaded: false, listError: '', seen: new Set(readLabState(storageKey).seenResults), error: '',
    announcement: '', focusRequest: null, lastStarted: '', becameResult: new Map(), successors: new Map(),
  }
  let view: LabRunView = { revision: '', isVisible: false, showsResults: false, canRun: false }
  let isClosed = true
  let wasVisible = false
  let showedResults = false
  let timer: ReturnType<typeof setTimeout> | undefined
  let offlineTimer: ReturnType<typeof setTimeout> | undefined
  let justShownTimer: ReturnType<typeof setTimeout> | undefined
  /** Requests of each kind are counted, so that an answer never undoes what a later one has said. */
  let runsAsked = 0, runsAnswered = 0, resultsAsked = 0, resultsAnswered = 0, detailAsked = 0
  let resultsAt = -Infinity
  /** The number of the last list request that was sent before a run, or the limit, was heard of in another way. */
  const heardAfter = new Map<string, number>()
  let limitHeardAfter = 0
  const said = new Map<string, Set<string>>()
  /** What runs or ended before the page came is not news. */
  let isFirstList = true
  const settling = new Set<string>()
  /** The run of the chip on display, by the id of the firmware routes. */
  let shownFirmware = ''
  let recheckedAt = -Infinity
  /** Runs of the chip that were started in this page. */
  const startedHere = new Set<string>()
  /** Presses whose request got no answer, by the id of the run. It may exist, so pressing again uses the same id. */
  const unanswered = new Map<string, Press>()
  /** Runs that a list named before their press was answered. Most end within the first second and never get an entry. */
  const early = new Map<string, LabRun>()
  /** Runs whose report or result the page has. Whatever comes later about them is old. */
  const arrived = new Set<string>()
  const reportsComing = new Map<string, Promise<LabStoredResult>>()
  /** The press whose failure the banner tells of. */
  let failedPress = ''
  const sentBy = new Map<string, LabSettings>()
  let lastPressed = ''
  let isTouched = false
  /** The result that waits for somebody to come back to Lab. */
  let held: Arrived | null = null
  let cache = new Map<string, LabReport>()
  /** The shown report whose stored copy the next list of results has. */
  let unlisted: { runId: string; report: LabReport; after: number } | null = null

  function change(next: Partial<LabRunSessionState>) {
    if (isClosed) return
    state = { ...state, ...next }
    listeners.forEach(listener => listener())
  }
  const isVisible = () => !isClosed && view.isVisible && (typeof document === 'undefined' || !document.hidden)
  const showsResults = () => isVisible() && view.showsResults
  const allRuns = (): LabAnyRun[] => [...state.runs, ...state.firmware]
  const findRun = (id: string) => allRuns().find(run => run.id === id)

  function say(...texts: string[]) {
    if (!texts.length) return
    const text = texts.join(' ')
    // A live region speaks only when its text changes.
    change({ announcement: text === state.announcement ? `${text}\u00a0` : text })
  }
  function fail(error: unknown) {
    if (error instanceof ApiError && error.status === 401) onError(error)
    else change({ error: message(error) })
  }

  // Asking

  function later() {
    clearTimeout(timer)
    if (isVisible()) timer = setTimeout(() => void ask(), allRuns().some(isOpen) ? ASK_AGAIN_MS : REST_MS)
  }
  async function ask() {
    // Not waited for: the runs go on being asked for whatever becomes of the results.
    if (showsResults() && performance.now() - resultsAt >= REST_MS) void askResults()
    await askRuns()
    later()
  }
  async function askRuns() {
    const number = ++runsAsked
    offlineTimer ??= setTimeout(goOffline, OFFLINE_AFTER_MS)
    try {
      const list = await within(ANSWER_TIMEOUT_MS, signal => api.labOpenRuns(project, signal))
      if (isClosed || number < runsAnswered) return
      runsAnswered = number
      clearTimeout(offlineTimer)
      offlineTimer = undefined
      acceptRuns(list, number)
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) onError(error)
    }
  }
  function goOffline() {
    const now = performance.now()
    change({ isOffline: true, clocks: new Map([...state.clocks].map(([id, clock]) => [id, stoppedClock(clock, now)])) })
  }

  const fetchResults = () => within(ANSWER_TIMEOUT_MS, signal => api.labResults(project, signal))
  /** A report that is on its way is not asked for again. */
  function fetchReport(id: string): Promise<LabStoredResult> {
    const coming = reportsComing.get(id) ?? within(REPORT_TIMEOUT_MS, signal => api.labResult(project, id, signal)).finally(() => reportsComing.delete(id))
    reportsComing.set(id, coming)
    return coming
  }
  const fetchAnyRun = (id: string, milliseconds = ANSWER_TIMEOUT_MS) => within(milliseconds, signal => api.labOpenRun(project, id, signal))
  async function fetchRun(id: string, milliseconds?: number): Promise<LabRunDetail & { run: LabRun }> {
    const { run, ...detail } = await fetchAnyRun(id, milliseconds)
    if (isFirmwareRun(run)) throw new Error('Another kind of run was returned.')
    return { run, ...detail }
  }

  async function askResults() {
    const number = ++resultsAsked
    resultsAt = performance.now()
    try {
      acceptResults(await fetchResults(), number)
    } catch (error) {
      if (number === resultsAsked) change({ isListLoaded: true, listError: message(error) })
    }
  }
  function acceptResults(results: LabResultSummary[], number: number, next: Partial<LabRunSessionState> = {}) {
    if (number < resultsAnswered) return change(next)
    resultsAnswered = number
    change({ results, isListLoaded: true, listError: '', ...storedCopy(results, number), ...next })
    chooseFirst()
  }
  function storedCopy(results: LabResultSummary[], number: number): Partial<LabRunSessionState> {
    if (!unlisted || number <= unlisted.after || !state.shown) return {}
    const { runId, report } = unlisted
    unlisted = null
    const found = matchRun(storedCopies(results, report), report.revision, report.settings)
    if (!found) return { expected: null, selected: '' }
    cache = cacheReport(cache, found.id, report)
    return { expected: null, selected: found.id, shown: { ...state.shown, id: found.id }, ...see(found.id), ...asResult(runId, found.id) }
  }
  function chooseFirst() {
    if (state.selected || state.shown || held || !showsResults()) return
    const first = firstResult(state.results, view.revision)
    if (first) void loadDetail(first)
  }

  // Runs

  const isNewerThan = (id: string, number: number) => (heardAfter.get(id) ?? -1) >= number

  const isEarly = (id: string) => performance.now() - (unanswered.get(id)?.at ?? -Infinity) < ENTRY_AFTER_MS

  function acceptRuns({ runs, firmware = [], places, max_seconds: limitS }: LabRunList, number: number) {
    const known = new Map(state.runs.map(run => [run.id, run]))
    const named = new Set(runs.map(({ id }) => id))
    const current = runs.filter(({ id }) => !arrived.has(id))
    current.filter(({ id }) => isEarly(id)).forEach(run => early.set(run.id, run))
    const listed = current.filter(({ id }) => !isEarly(id)).map(run => isNewerThan(run.id, number) ? known.get(run.id) ?? run : run)
    listed.forEach(({ id }) => takePress(id))
    // A run that the list leaves out has a result. It stays until this can take its place.
    const left = state.runs.filter(run => !named.has(run.id) && (isOpen(run) || hasResult(run) || isNewerThan(run.id, number)))
    const over = left.filter(run => (isOpen(run) || hasResult(run)) && !isNewerThan(run.id, number))
    const chip = acceptFirmware(firmware, number)
    replaceRuns([...listed, ...left], { firmware: chip.runs, places: places ?? null, isOffline: false, ...(number > limitHeardAfter ? { limitS } : {}) })
    isFirstList = false
    chip.over.forEach(id => void settleFirmware(id))
    const overBeforeAnswer = [...early.values()].filter(({ id }) => !named.has(id) && !isEarly(id))
    ;[...listed.filter(hasResult), ...over, ...overBeforeAnswer].forEach(run => void settle(run))
  }
  /** What the list says of the runs of the chip. One that is over stays open until its detail is there. */
  function acceptFirmware(listed: LabFirmwareRun[], number: number): { runs: LabFirmwareRun[]; over: string[] } {
    const openBefore = state.firmware.filter(isOpen)
    const isOver = (run: LabFirmwareRun) => !isNewerThan(run.id, number) && !listed.some(other => other.id === run.id && isOpen(other))
    const over = openBefore.filter(isOver).map(({ id }) => id)
    const kept = state.firmware.filter(run => over.includes(run.id) || isNewerThan(run.id, number))
    const fresh = listed.filter(run => !kept.some(({ id }) => id === run.id))
    return { runs: [...fresh, ...kept], over }
  }
  async function settleFirmware(id: string) {
    if (settling.has(id)) return
    settling.add(id)
    try {
      const detail = await within(ANSWER_TIMEOUT_MS, signal => api.firmwareRunStatus(project, id.slice(FIRMWARE_PREFIX.length), signal))
      if (firmwareRunId(detail.id) !== id) throw new Error('Another run was returned.')
      if (!isActive(detail)) endFirmware(id, detail)
      else if (detail.work && isOpen(detail.work)) putFirmware(detail.work)
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) onError(error)
      // After any other failure the next list brings it up again.
      if (isMissing(error)) replaceRuns(state.runs, { firmware: state.firmware.filter(run => run.id !== id) })
    } finally {
      settling.delete(id)
    }
  }
  function forgetEnded(id: string) {
    const endedFirmware = new Map(state.endedFirmware)
    if (endedFirmware.delete(id)) change({ endedFirmware })
  }
  /** Of runs that no list would name only the server can say that it has them no more. */
  async function recheckEnded(ids: string[]) {
    if (!ids.length || performance.now() - recheckedAt < RECHECK_MS) return
    recheckedAt = performance.now()
    for (const id of ids) {
      if (isClosed) return
      try {
        await within(ANSWER_TIMEOUT_MS, signal => api.firmwareRunStatus(project, id, signal))
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) return onError(error)
        if (isMissing(error)) forgetEnded(id)
      }
    }
  }
  function putFirmware(run: LabFirmwareRun, next: Partial<LabRunSessionState> = {}) {
    heardAfter.set(run.id, runsAsked)
    replaceRuns(state.runs, { firmware: [run, ...state.firmware.filter(({ id }) => id !== run.id)], ...next })
  }
  /** The row takes the place of the entry in one step. */
  function endFirmware(id: string, detail: FirmwareRun) {
    const next = { endedFirmware: newestEnded(new Map(state.endedFirmware).set(detail.id, detail), shownFirmware), ...asResult(id, detail.id) }
    if (detail.work) putFirmware(detail.work, next)
    else replaceRuns(state.runs, { firmware: state.firmware.filter(run => run.id !== id), ...next })
  }
  /** A run that the server has just accepted, until a list tells of it. */
  function acceptedFirmware({ id, revision, ref, kind, scenario, status }: FirmwareRun): LabFirmwareRun {
    return {
      id: firmwareRunId(id), revision, source: 'page', mine: true, by: null, stopped_by: null, state: 'waiting', ahead: 0, waits_for: null,
      created: new Date().toISOString(), started: null, ended: null, seconds: 0, max_seconds: kind === 'qualification' ? null : state.limitS, own_limit: false,
      progress: null, reached: null, needs_seconds: null, reason: null,
      firmware: { run: id, ref, kind, scenario: scenario.id, end_ns: scenario.end_ns, status, events: 0 },
    }
  }
  function hearFirmware(run: LabFirmwareRun) {
    const known = findRun(run.id)
    if (known && !isOpen(known) && isOpen(run)) return
    if (known && isOpen(known) && !isOpen(run)) void settleFirmware(run.id)
    else putFirmware(run)
  }
  const hearAny = (run: LabAnyRun) => isFirmwareRun(run) ? hearFirmware(run) : hearRun(run)
  function hearRun(run: LabRun) {
    const known = state.runs.find(({ id }) => id === run.id)
    // No run opens again, so this answer is older than what the page knows.
    if (arrived.has(run.id) || (known && !isOpen(known) && isOpen(run))) return
    heardAfter.set(run.id, runsAsked)
    // With a result, the entry stays as it is until this can take its place.
    replaceRuns([hasResult(run) && known ? known : run, ...state.runs.filter(({ id }) => id !== run.id)])
    if (hasResult(run)) void settle(run)
  }
  function forgetPress(id: string): Press | undefined {
    const press = unanswered.get(id)
    unanswered.delete(id)
    early.delete(id)
    if (press?.starting && press.starting === state.starting) change({ starting: null })
    return press
  }
  /** The first sign that the server has taken a press and that its run goes on. */
  function takePress(id: string) {
    const press = forgetPress(id)
    if (!press) return
    if (press.again) dismiss(press.again)
    change({ ...(failedPress === id ? { error: '' } : {}), ...(id === lastPressed ? { lastStarted: id } : {}) })
  }
  function replaceRuns(runs: LabRun[], next: Partial<LabRunSessionState> = {}) {
    const now = performance.now()
    const all: LabAnyRun[] = [...runs, ...(next.firmware ?? state.firmware)]
    const estimates = new Map(all.map(run => [run.id, nextEstimate(state.estimates.get(run.id), run, now)]))
    const clocks = new Map(all.map(run => [run.id, nextClock(state.clocks.get(run.id), run, now)]))
    const stopping = new Set([...state.stopping].filter(id => all.some(run => run.id === id && isOpen(run))))
    change({ runs, estimates, clocks, stopping, ...next })
    say(...news())
  }
  function news(): string[] {
    return allRuns().filter(run => view.canRun && isFromThisPerson(run)).flatMap(run => {
      const before = said.get(run.id) ?? new Set()
      said.set(run.id, before)
      const now = runNews(run, state.estimates.get(run.id)).filter(({ key }) => !before.has(key))
      now.forEach(({ key }) => before.add(key))
      return isFirstList && run.id !== lastPressed && !startedHere.has(run.id) ? [] : now.map(({ text }) => text)
    })
  }
  const without = (id: string) => state.runs.filter(run => run.id !== id)

  const asResult = (runId: string, result: string) => ({ becameResult: new Map(state.becameResult).set(runId, result) })

  /** Finds out how a run ended that is not open any more. */
  async function settle(run: LabRun) {
    if (settling.has(run.id)) return
    settling.add(run.id)
    try {
      const ended = hasResult(run) ? run : (await fetchRun(run.id)).run
      if (hasResult(ended)) await arrive(ended, ended.result!)
      else {
        takePress(ended.id)
        hearRun(ended)
      }
    } catch (error) {
      // Without an answer the next list brings it up again.
      if (!isUnreachable(error)) {
        early.delete(run.id)
        change({ runs: without(run.id) })
        void askResults()
      }
    } finally {
      settling.delete(run.id)
    }
  }
  const decide = (runId: string, revision: string) => onArrival({
    isLastPressed: runId === lastPressed, isTouched, isVisible: showsResults(), isViewedRevision: revision === view.revision, hasShownResult: !!state.shown || !!state.selected,
  })
  /** Puts the result of a run into the list, and on display if nobody would mind. */
  async function arrive({ id: runId, revision, ...run }: LabRun, result: string) {
    const number = ++resultsAsked
    resultsAt = performance.now()
    const report = decide(runId, revision) === 'show' ? fetchReport(result).catch(() => null) : null
    const [results, inTime] = await Promise.all([fetchResults(), report && Promise.race([report, pause(REPORT_PATIENCE_MS)])])
    if (arrived.has(runId)) return
    arrived.add(runId)
    const again = forgetPress(runId)?.again
    if (again) dismiss(again)
    const sent = sentBy.get(runId) ?? null
    const gone = { runs: without(runId), ...asResult(runId, result) }
    const shown = ({ report, additional_diagnostics }: LabStoredResult) =>
      display({ id: result, report, additional_diagnostics, sent: sent ?? report.settings, isFromRun: true })
    const leave = (decision: 'list' | 'later') =>
      putAside({ runId, revision, sent: sent ?? run.settings, title: runTitle(run), result }, { decision, isOwn: isFromThisPerson(run) && view.canRun })

    const decision = decide(runId, revision)
    if (decision === 'show' && inTime) {
      acceptResults(results, number, { ...gone, ...shown(inTime) })
      return onShown(inTime.report, false)
    }
    if (decision !== 'show') leave(decision)
    acceptResults(results, number, gone)
    if (decision !== 'show') return
    const late = await report
    const lateDecision = decide(runId, revision)
    if (lateDecision !== 'show') {
      if (state.selected !== result) leave(lateDecision)
    } else if (late) {
      change(shown(late))
      onShown(late.report, false)
    } else await loadDetail(result)
  }
  /** For a result that is not shown now. */
  function putAside(result: Arrived, { decision, isOwn }: { decision: 'list' | 'later'; isOwn: boolean }) {
    if (decision === 'later' && (!held || result.runId === lastPressed)) {
      held = result
      return
    }
    for (const press of unanswered.values()) if (press.before.lastPressed === result.runId) press.passedOver = result
    if (isOwn) say(doneText(result.title))
  }
  const doneText = (title: string) => `${title} is done. It is in Simulation results.`

  // The shown result

  /** Another window may have shown others since. */
  function see(id: string): Partial<LabRunSessionState> {
    if (state.seen.has(id)) return {}
    writeLabState(storageKey, { seenResults: [...(readLabState(storageKey).seenResults ?? []).filter(known => known !== id), id].slice(-MOST_SEEN) })
    return { seen: new Set(state.seen).add(id) }
  }
  /** What to change to put a result on display. */
  function display(shown: ShownResult): Partial<LabRunSessionState> {
    detailAsked++
    unlisted = null
    held = null
    if (shown.id) cache = cacheReport(cache, shown.id, shown.report)
    clearTimeout(justShownTimer)
    if (shown.isFromRun) justShownTimer = setTimeout(() => change({ isJustShown: false }), JUST_SHOWN_MS)
    return {
      ...nothingShown, shown, selected: shown.id, isJustShown: shown.isFromRun,
      ...(shown.id ? see(shown.id) : {}),
    }
  }
  function displayReport(runId: string, { report, sent, wasQuick }: { report: LabReport; sent: LabSettings; wasQuick: boolean }): Promise<void> {
    change({ ...display({ id: '', report, sent, isFromRun: true }), expected: expectedSummary(report, new Date().toISOString()), runs: without(runId) })
    unlisted = { runId, report, after: resultsAsked }
    onShown(report, wasQuick)
    return askResults()
  }
  async function reportArrived(runId: string, { revision, settings }: Request, report: LabReport) {
    const again = forgetPress(runId)?.again
    if (report.revision !== revision) throw new Error('Lab result returned for a different revision.')
    if (arrived.has(runId)) return
    arrived.add(runId)
    const decision = decide(runId, revision)
    let listed: Promise<void>
    if (decision === 'show') listed = displayReport(runId, { report, sent: settings, wasQuick: true })
    else {
      putAside({ runId, revision, sent: settings, title: runTitle(report), report }, { decision, isOwn: true })
      change({ runs: without(runId) })
      listed = askResults()
    }
    // Together with the row of the result, which takes the focus over from the entry.
    if (again) void listed.then(() => dismiss(again))
  }
  function releaseHeld() {
    if (!held) return
    const { runId, revision, sent, report, result, title } = held
    held = null
    const decision = decide(runId, revision)
    if (decision !== 'show') return say(doneText(title))
    if (report) void displayReport(runId, { report, sent, wasQuick: false })
    else void loadDetail(result, { isFromRun: true, sent })
  }

  async function loadDetail(id: string, { isFromRun, sent }: { isFromRun: boolean; sent: LabSettings | null } = { isFromRun: false, sent: null }) {
    const number = ++detailAsked
    const cached = cache.get(id)
    unlisted = null
    change({ selected: id, expected: null, isDetailBusy: true, detailError: '', ...(cached || isFromRun ? {} : { shown: null }) })
    try {
      await loadReport(id, {
        cached, fetch: fetchReport,
        show: ({ report, additional_diagnostics }) => {
          if (number !== detailAsked) return
          cache = cacheReport(cache, id, report)
          change({ shown: { id, report, additional_diagnostics, sent: sent ?? report.settings, isFromRun }, ...see(id) })
        },
      })
    } catch (error) {
      if (number !== detailAsked) return
      const text = isMissing(error) ? NO_LONGER_STORED : message(error)
      change({ detailError: cached ? `${text} Showing the saved report only. Later fault notices could not be checked.` : text })
    } finally {
      if (number === detailAsked) change({ isDetailBusy: false })
    }
  }

  // Starting

  async function openLike(request: Request): Promise<LabRun | undefined> {
    for (const run of state.runs.filter(isOpen)) {
      const same = sameRequest({ revision: run.revision, settings: sentBy.get(run.id) ?? run.settings }, request)
      if (same === true) return run
      if (same !== 'unknown') continue
      const { run: complete } = await fetchRun(run.id)
      if (sameRequest(complete, request) === true) return run
    }
  }
  /** One press at a time: `starting` is set until there is an answer, or a list names the run. */
  async function begin(starting: Starting, work: () => Promise<void>) {
    if (state.starting) return
    const { revision: viewed } = view
    change({ starting, error: '' })
    try {
      await work()
    } catch (error) {
      if (view.revision === viewed) fail(error)
      else if (error instanceof ApiError && error.status === 401) onError(error)
    } finally {
      if (state.starting === starting) change({ starting: null })
    }
  }
  async function send(request: Request, again: string | null) {
    const id = [...unanswered].find(([, earlier]) => sameRequest(earlier.request, request) === true)?.[0] ?? newRunId()
    const known = new Map(state.results.map(result => [result.id, result.created]))
    const press: Press = { request, again, at: performance.now(), starting: state.starting, before: { lastPressed, isTouched }, passedOver: null }
    unanswered.set(id, press)
    sentBy.set(id, request.settings)
    lastPressed = id
    failedPress = ''
    isTouched = false
    // Known before the answer, because the list of runs may name the new run first.
    if (again) change({ successors: new Map(state.successors).set(again, id) })
    try {
      const answer = await within(WAIT_S * MS_PER_S + ANSWER_TIMEOUT_MS, signal => api.labRunStart(project, { id, ...request }, WAIT_S, signal))
      if (answer.report) return await reportArrived(id, request, answer.report)
      takePress(id)
      hearRun(answer.run)
      later()
    } catch (error) {
      if (!isUnreachable(error)) {
        forgetPress(id)
        if (isRefusal(error)) takeBack(id, press)
        throw error
      }
      if (!await findAfterBreak(id, request, known)) {
        failedPress = id
        throw error
      }
    }
  }
  /** A refused press starts nothing, so everything is as if it had not been. */
  function takeBack(id: string, { before, passedOver }: Press) {
    if (lastPressed !== id) return
    lastPressed = before.lastPressed
    isTouched ||= before.isTouched
    if (!passedOver || decide(passedOver.runId, passedOver.revision) !== 'show') return
    held = passedOver
    releaseHeld()
  }
  /** The request may have been accepted although its answer never came. */
  async function findAfterBreak(id: string, request: Request, known: ReadonlyMap<string, string>): Promise<boolean> {
    const deadline = performance.now() + OFFLINE_AFTER_MS
    // A list may name the run meanwhile.
    while (!isClosed && unanswered.has(id)) {
      try {
        const { run } = await fetchRun(id, Math.max(ASK_AGAIN_MS, deadline - performance.now()))
        takePress(id)
        hearRun(run)
        later()
      } catch (error) {
        if (isMissing(error)) return findStored(id, request, known)
        if (!isUnreachable(error)) throw error
        if (performance.now() >= deadline) return !unanswered.has(id)
        await pause(ASK_AGAIN_MS)
      }
    }
    return true
  }
  /** A run of less than a second leaves nothing but its result. */
  async function findStored(id: string, request: Request, known: ReadonlyMap<string, string>): Promise<boolean> {
    const number = ++resultsAsked
    const results = await fetchResults().catch(() => null)
    if (!unanswered.has(id)) return true
    if (!results) return false
    const found = matchRun(results.filter(result => known.get(result.id) !== result.created), request.revision, request.settings)
    if (!found) {
      acceptResults(results, number)
      return false
    }
    arrived.add(id)
    const again = forgetPress(id)?.again
    if (again) dismiss(again)
    acceptResults(results, number, asResult(id, found.id))
    const decision = decide(id, request.revision)
    if (decision === 'show') await loadDetail(found.id, { isFromRun: true, sent: request.settings })
    else putAside({ runId: id, revision: request.revision, sent: request.settings, title: runTitle(request), result: found.id }, { decision, isOwn: true })
    return true
  }

  // The time limit

  function hearLimit(limitS: number) {
    limitHeardAfter = runsAsked
    change({ limitS })
  }
  async function raiseProject(seconds: number) {
    const { max_seconds: limitS } = await within(ANSWER_TIMEOUT_MS, signal => api.labLimit(project, { max_seconds: seconds, raise_only: true }, signal))
    hearLimit(limitS)
    say(`The time limit is now ${minutesText(limitS)}.`)
  }
  async function raise(id: string, seconds: number) {
    try {
      const { max_seconds: limitS } = await within(ANSWER_TIMEOUT_MS, signal => api.labLimit(project, { max_seconds: seconds, run: id }, signal))
      hearLimit(limitS)
      const run = findRun(id)
      if (run && run.max_seconds !== null) hearAny({ ...run, max_seconds: Math.max(run.max_seconds, seconds) })
      say(`The time limit is now ${minutesText(seconds)}.`)
      void askRuns()
    } catch (error) {
      fail(error)
    }
  }

  function dismiss(...ids: string[]) {
    const dismissed = [...state.dismissed.filter(known => !ids.includes(known)), ...ids].slice(-MOST_DISMISSED)
    writeLabState(storageKey, { dismissedRuns: dismissed })
    change({ dismissed })
  }

  function checkVisibility() {
    const [visible, results] = [isVisible(), showsResults()]
    if (visible === wasVisible && results === showedResults) return
    const comesToResults = results && !showedResults
    wasVisible = visible
    showedResults = results
    if (comesToResults) {
      resultsAt = -Infinity
      releaseHeld()
      chooseFirst()
    }
    if (visible) return void ask()
    clearTimeout(timer)
    clearTimeout(offlineTimer)
    offlineTimer = undefined
  }

  return {
    get: () => state,
    subscribe: (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener) } },
    open: () => {
      isClosed = false
      if (typeof document !== 'undefined') document.addEventListener('visibilitychange', checkVisibility)
      checkVisibility()
    },
    close: () => {
      isClosed = true
      wasVisible = showedResults = false
      ;[timer, offlineTimer, justShownTimer].forEach(clearTimeout)
      offlineTimer = undefined
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', checkVisibility)
    },
    /** What the person looks at. Another revision starts without a shown result, but no run is forgotten. */
    look: (next: LabRunView) => {
      const isOther = next.revision !== view.revision
      view = next
      if (isOther) {
        detailAsked++
        unlisted = held = null
        change({ ...nothingShown, revision: next.revision, starting: null, error: '' })
        chooseFirst()
      }
      checkVisibility()
    },
    /** Something in the shown result was used. */
    touch: () => { isTouched = true },
    press: (request: Request) => begin({ revision: request.revision, again: null }, async () => {
      const same = await openLike(request)
      if (!same) return send(request, null)
      change({ focusRequest: { id: same.id } })
      say(`${runTitle(same)} is already open below.`)
    }),
    /** Takes up a run of the chip that was just started here. Its entry is there at once, whatever becomes of the requests after the start. */
    follow: (run: FirmwareRun, { comesIntoView, takesFocus }: { comesIntoView: boolean; takesFocus: boolean }) => {
      const id = firmwareRunId(run.id)
      startedHere.add(id)
      if (!findRun(id)) {
        // One that was only found after its start had no answer can be further already.
        if (run.work && !isOpen(run.work)) endFirmware(id, run)
        else putFirmware(run.work ?? acceptedFirmware(run))
      }
      change({ ...(comesIntoView ? { lastStarted: id } : {}), ...(takesFocus ? { focusRequest: { id } } : {}) })
      void askRuns().then(later)
    },
    showsFirmware: (id: string) => { shownFirmware = id },
    /** What the list of ended runs of the chip has, needs no detail of its own any more. */
    firmwareListed: (answer: { listed: FirmwareRun[]; revision: string }) => {
      const endedFirmware = endedBeyond(state.endedFirmware, answer)
      if (endedFirmware !== state.endedFirmware) change({ endedFirmware })
      const named = new Set(answer.listed.map(({ id }) => id))
      void recheckEnded([...endedFirmware.keys()].filter(id => !named.has(id)))
    },
    /** Points at an open run of the chip instead of starting the same again. */
    pointAt: (run: LabFirmwareRun) => {
      change({ focusRequest: { id: run.id } })
      say(`${runSubject(run)} is already open.`)
    },
    /** Repeats an ended run with its own settings. A limit is raised before, so that the run and its fields have it from the start. */
    again: async (id: string, limitS: number | null) => {
      // Done already, only the entry has not gone yet.
      if (arrived.has(state.successors.get(id) ?? '')) return
      const { revision } = state.runs.find(run => run.id === id) ?? view
      return begin({ revision, again: id }, async () => {
        const { run: { settings } } = await fetchRun(id)
        if (limitS !== null) await raiseProject(limitS)
        await send({ revision, settings }, id)
      })
    },
    stop: async (id: string) => {
      if (state.stopping.has(id)) return
      change({ stopping: new Set(state.stopping).add(id), error: '' })
      try {
        hearAny(await within(STOP_WAIT_MS + ANSWER_TIMEOUT_MS, signal => api.labRunStop(project, id, signal)))
      } catch (error) {
        change({ stopping: new Set([...state.stopping].filter(known => known !== id)) })
        fail(error)
      }
    },
    /** Gives the project at least this much time. Throws if this failed. */
    raiseProject,
    raise: (id: string, seconds: number) => { change({ error: '' }); return raise(id, seconds) },
    /** Changes the limit of the project. False if this failed. */
    saveLimit: async (seconds: number): Promise<boolean> => {
      change({ error: '' })
      try {
        const { max_seconds: limitS } = await within(ANSWER_TIMEOUT_MS, signal => api.labLimit(project, { max_seconds: seconds }, signal))
        hearLimit(limitS)
        say(`The time limit is now ${minutesText(limitS)}.`)
        void askRuns()
        return true
      } catch (error) {
        fail(error)
        return false
      }
    },
    /** The limit was changed elsewhere in the page. */
    limitChanged: (limitS: number) => { if (limitS !== state.limitS) { hearLimit(limitS); void askRuns() } },
    dismiss,
    /** Shows the report of a run whose result could not be stored. */
    showUnstored: async (id: string) => {
      try {
        const { run, report } = await fetchRun(id, REPORT_TIMEOUT_MS)
        if (!report) throw new Error(NO_LONGER_STORED)
        isTouched = true
        change({ ...display({ id: '', report, sent: run.settings, isFromRun: false }), error: '' })
      } catch (error) {
        fail(isMissing(error) ? new Error(NO_LONGER_STORED) : error)
      }
    },
    select: (id: string) => {
      isTouched = true
      held = null
      void loadDetail(id)
    },
    /** Shows a result that was chosen on a board. That is a use of Lab, so a run that ended meanwhile joins the list and is told of on return. */
    followPick: (id: string) => {
      if (isClosed) return
      isTouched = true
      if (state.selected !== id) void loadDetail(id)
    },
    retryDetail: () => { if (state.selected) void loadDetail(state.selected) },
    retryList: () => { void askResults() },
    dismissError: () => { change({ error: '' }) },
    /** For the clock of an entry, which goes on between two answers. */
    clockNow: (id: string): number | null => {
      const clock = state.clocks.get(id)
      return clock ? clockSeconds(clock, performance.now()) : null
    },
  }
}

export type LabRunSession = ReturnType<typeof createLabRunSession>
