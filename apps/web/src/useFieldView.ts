import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { createApi } from './api'
import { fieldQuantities } from './fieldApi'
import type { FieldAnswer, FieldChannel, FieldMoment, FieldOptions, FieldQuantity, FieldRunState, FieldSamples, FieldScale, FieldTab, FieldTrace, ImpedanceAnswer } from './fieldApi'
import { createBoardHintStore, type BoardHintStore } from './boardHint'
import { createFieldClock, type FieldClock } from './fieldClock'
import type { FieldData, FieldPlace } from './fieldData'
import { fieldHeights } from './fieldPicture'
import { createFieldSession, emptySession, isActive, type FieldSession, type FieldSessionState, type ShownFields } from './fieldSession'
import type { LabResultSummary } from './lab'
import { kisiKey, kisiNets, remembered, withKisi, type KisiPieces, type KisiQuality } from './fieldKisi'
import { placeQuantity } from './fieldTexts'
import { readLabState, writeLabState } from './labPart'
import { resultTitle } from './labResults'
import type { SavedFieldDisplay } from './layoutView'
import type { ProjectLayoutView } from './useLayoutView'
import { prepareShown, type ShownPicture } from './useFieldPicture'
import { useSession } from './useSession'

export type { FieldChannel, FieldMoment, FieldOptions, FieldQuantity, FieldRunState, FieldSamples, FieldScale, FieldSummary, FieldTab, FieldTrace } from './fieldApi'
export type { FieldClock } from './fieldClock'

/** A listed run and the best known state of its fields. */
export type FieldRun = Pick<LabResultSummary, 'id' | 'revision' | 'created' | 'settings' | 'checks' | 'fault_case' | 'purpose'> & { fields?: FieldRunState }

export interface FieldAxis { unit: string; from: number; to: number }
export interface FieldResult {
  id: string
  label: string
  revision: string
  /** Channels are remembered per bench. */
  bench: string | null
  corner?: string
  /** In the unit of the data set, so s and never ms. */
  axis: FieldAxis | null
}
export interface FieldDisplay {
  flow: boolean
  places: boolean
  probes: boolean
  /** 0 to 1. */
  kicadOpacity: number
  /** 0 to 1. */
  modelOpacity: number
  board: boolean
  components: boolean
}

export interface FieldView {
  /** The runs of the viewed revision, newest first, with what is known of their fields. Loaded while Layout or 3D View is open. */
  runs: FieldRun[]
  /** The id of the run that a person chose last, in Lab or on a board. Null once the viewed revision changes or Lab shows another one. */
  pickedRun: string | null
  /** Shows this run in Lab, Layout and 3D View, also without fields. Null leaves the choice to the page again. */
  pickRun(run: FieldRun | null): void
  result: FieldResult | null
  /** What is listed about the run on display, which may belong to another revision than `runs`. Null while nothing is. */
  shownRun: FieldRun | null
  /** Lab only: the result it shows, or null. */
  selectResult(result: FieldResult | null): void
  /** Null until the first answer. */
  state: FieldRunState | null
  code: string
  reason: string
  endedBy: FieldAnswer['ended_by']
  needsS: number | null
  elapsedS: number
  /** 0 to 1. */
  progress: number
  /** The limit of this calculation. */
  limitS: number | null
  /** The newest known limit of the project. Null until the first answer. */
  projectLimitS: number | null
  ahead: number | null
  isStopping: boolean
  /** What the last calculation was asked for, also while it goes on. The fields on display have their own in `shown`. */
  options: FieldOptions | null
  /** What there is to see: one finished calculation, or null. */
  shown: ShownFields | null
  dataFailed: boolean
  retryData(): void
  /** Keeps the options in use unless replaced. */
  calculate(options?: FieldOptions): void
  /** Calculates again with at least this limit for the project. */
  recalculateWith(limitS: number): void
  stop(): void
  /** Lab saved another limit of the project. */
  limitChanged(limitS: number): void
  traces: FieldTrace[]
  moments: FieldMoment[]
  tracesState: 'loading' | 'ready' | 'failed'
  /** Why traces are missing, or empty. */
  tracesReason: string
  retryTraces(): void
  /** The full record, cached per result. "b:" and "e:" ids come from the data set; "diff:" ids are rejected. Another function once the records are others. */
  trace(id: string): Promise<FieldSamples>
  /** Nets whose pieces in the shown data are kisi's. All others have those of the calculation, from the formula. */
  kisiNets: Record<string, KisiQuality>
  /** kisi's values for a net of the shown result. Its pieces go into the shown data where they count. Rejects without a result. */
  impedance(net: string): Promise<ImpedanceAnswer>
  /** Asks for the precise values. */
  impedanceRun(net: string): Promise<ImpedanceAnswer>
  quantity: FieldQuantity
  setQuantity(quantity: FieldQuantity): void
  scale: FieldScale
  setScale(scale: FieldScale): void
  peak: boolean
  setPeak(peak: boolean): void
  /**
   * The height of the chosen field picture: positive above the top copper, negative below the bottom copper. Each quantity
   * keeps its own; Electric stress starts at the copper. Layout always shows the side it is viewed from.
   */
  sliceMm: number
  setSliceMm(height: number): void
  display: FieldDisplay
  setDisplay(change: Partial<FieldDisplay>): void
  place: string | null
  /** False while `place` is only the first one of the shown quantity. */
  isPlaceChosen: boolean
  /** Also moves the clock to the place's moment. */
  setPlace(id: string | null): void
  /** A pad to mark on the board while the person considers it. */
  hint: BoardHintStore
  channels: FieldChannel[]
  setChannels(channels: FieldChannel[]): void
  probe(trace: string): 'added' | 'full'
  replaceChannel(number: FieldChannel['number'], trace: string): void
  window: [number, number] | null
  setWindow(window: [number, number] | null): void
  clock: FieldClock
  /** Lab is always true. */
  shownIn(tab: FieldTab): boolean
  setShownIn(tab: 'PCB' | '3D', shown: boolean): void
}

type ListedResult = Pick<LabResultSummary, 'id' | 'revision' | 'settings' | 'fault_case'> & { fields?: FieldRunState }

const channelNumbers = [1, 2, 3, 4] as const
/** How often the board asks for new runs while the document is visible. */
const LIST_AGAIN_MS = 10_000
const DEFAULT_SLICES_MM = { 'magnetic-field': 0.5, 'electric-stress': 0 }
const sliceKey = (quantity: FieldQuantity) => quantity === 'electric-stress' ? quantity : 'magnetic-field'
const savedAs = { PCB: 'shownInLayout', '3D': 'shownIn3D' } as const

// Expired fields still keep their summary, so the result stays on the board as it did with its pictures.
const hasFields = (state: FieldRunState | null) => state === 'ready' || state === 'evicted' || isActive(state)

function listedResult(run: ListedResult): FieldResult {
  const { bench, corner } = run.settings ?? {}
  return { id: run.id, label: resultTitle(run), revision: run.revision, bench: bench === undefined ? null : String(bench), corner: corner === undefined ? undefined : String(corner), axis: null }
}

/**
 * The result Layout and 3D View show. What a person picked comes first, also without fields; Lab's own copy of it knows the axis.
 * Otherwise it is the one that Lab shows while it has fields or gets some, or else the newest such one.
 * `followed` stays as well, so that whoever waits for its fields sees how they ended and can try again.
 */
export function boardResult(chosen: FieldResult | null, chosenState: FieldRunState | null, results: ListedResult[], { revision, followed, picked }: { revision: string; followed: string | null; picked?: FieldRun | null }): FieldResult | null {
  if (picked) return chosen?.id === picked.id ? chosen : listedResult(picked)
  if (chosen && (chosenState === null || hasFields(chosenState) || chosen.id === followed)) return chosen
  const ofRevision = results.filter(item => item.revision === revision)
  const newest = ofRevision.find(item => item.id === followed) ?? ofRevision.find(item => hasFields(item.fields ?? null))
  if (!newest) return chosen
  return listedResult(newest)
}

/** The result that a person waits for, or whose calculation ended without fields before their eyes. Also after a reload a stopped one is meant. */
export function followedResult({ result, state, code, isFollowed }: Pick<FieldSessionState, 'result' | 'state' | 'code' | 'isFollowed'>): string | null {
  return state !== 'ready' && (isFollowed || (state === 'none' && code === 'STOPPED')) ? result : null
}

/** What still counts beside a new list from the server: only the state of the result that the session follows. */
export function statesBesideList(seen: ReadonlyMap<string, FieldRunState>, followed: string | null): Map<string, FieldRunState> {
  return new Map([...seen].filter(([id]) => id === followed))
}

/** The first voltage drop, where the board shows something, otherwise the tightest check. Undefined while the fields that decide it are on their way. */
export function firstMoment({ state, moments, places }: Pick<FieldView, 'state' | 'moments'> & { places: FieldPlace[] | undefined }): number | undefined {
  if (state === null || isActive(state)) return undefined
  return places?.find(place => place.kind === 'drop' && place.at !== null)?.at ?? moments[0]?.at
}

const isPageMade = (trace: string) => /^(b|e|diff):/.test(trace)

/** One of the four channels stays free at the start, so that a first probe does not cost another one. */
export const MOST_FIRST_CHANNELS = 3

/** The defaults of the server. Of four the last one goes that no check names. */
function firstTraces(traces: FieldTrace[], moments: FieldMoment[]): FieldTrace[] {
  const defaults = traces.filter(trace => trace.default !== null).sort((a, b) => a.default! - b.default!)
  if (defaults.length <= MOST_FIRST_CHANNELS) return defaults
  const spare = [...defaults].reverse().find(trace => !moments.some(moment => moment.trace === trace.id)) ?? defaults.at(-1)
  return defaults.filter(trace => trace !== spare)
}

export function firstChannels(traces: FieldTrace[], saved: FieldChannel[] = [], moments: FieldMoment[] = []): FieldChannel[] {
  if (!traces.length) return []
  const kept = saved.filter(channel => isPageMade(channel.trace) || traces.some(trace => trace.id === channel.trace))
  // The pad may lie on another net now, so only the present list names it. A difference takes the unit of its channels.
  const named = (known: FieldChannel[]) => kept.map(({ number, trace, shown }) => ({ ...channelFor(number, trace, traces, known), shown }))
  if (kept.length) return named(named([]))
  return firstTraces(traces, moments).map(({ id, label, unit }, index) => ({ number: channelNumbers[index], trace: id, label, unit, shown: true }))
}

export function channelFor(number: FieldChannel['number'], trace: string, traces: FieldTrace[], channels: FieldChannel[]): FieldChannel {
  const known = traces.find(item => item.id === trace)
  if (known) return { number, trace, label: known.label, unit: known.unit, shown: true }
  const [kind, place = ''] = trace.split(':')
  if (kind === 'diff') {
    const [first, second] = place.split('-')
    return { number, trace, label: `Channel ${first} − Channel ${second}`, unit: channels.find(item => item.number === Number(first))?.unit ?? '', shown: true }
  }
  const [x, y] = place.split(',').map(Number)
  return { number, trace, label: `${kind.toUpperCase()} at ${x.toFixed(1)}, ${y.toFixed(1)} mm`, unit: kind === 'b' ? 'T' : 'V/mm', shown: true }
}

export function putChannel(channels: FieldChannel[], channel: FieldChannel): FieldChannel[] {
  return [...channels.filter(item => item.number !== channel.number), channel].sort((a, b) => a.number - b.number)
}

/** The channels with one more, or null when all four are in use. A trace that has a channel is shown again. */
export function withProbe(channels: FieldChannel[], trace: string, traces: FieldTrace[]): FieldChannel[] | null {
  const existing = channels.find(channel => channel.trace === trace)
  if (existing) return putChannel(channels, { ...existing, shown: true })
  const free = channelNumbers.find(number => !channels.some(channel => channel.number === number))
  return free ? putChannel(channels, channelFor(free, trace, traces, channels)) : null
}

/** Whether Layout and 3D View have something to offer: a result with fields, or one that gets them. */
export function hasResults({ result, state }: Pick<FieldView, 'result' | 'state'>): boolean {
  return !!result && hasFields(state)
}

/** The height that Layout shows, on the side it is viewed from. From below, the nearest one takes the place of the top copper. */
export function viewedSlice(chosen: number, flipped: boolean, heights: number[]): number {
  if (!flipped) return Math.abs(chosen)
  return chosen ? -Math.abs(chosen) : heights.filter(height => height < 0).at(-1) ?? 0
}

/** The place before or after the chosen one, in the order of the list and round its ends. */
export function placeBeside(places: FieldPlace[], chosen: string | null, offset: 1 | -1): FieldPlace | undefined {
  const index = places.findIndex(place => place.id === chosen)
  if (index < 0) return places.at(offset === 1 ? 0 : -1)
  return places[(index + offset + places.length) % places.length]
}

/** Shows a place with the result it belongs to. */
export function choosePlace(field: Pick<FieldView, 'setQuantity' | 'setPeak' | 'setPlace'>, place: FieldPlace): void {
  field.setQuantity(placeQuantity(place.kind))
  if (place.at !== null) field.setPeak(false)
  field.setPlace(place.id)
}

/** Which results a data set has. */
export function availableQuantities({ header, copper, magnetic, electric, electricSurface }: FieldData): FieldQuantity[] {
  const has: Record<FieldQuantity, boolean> = {
    'voltage-drop': copper.some(item => item.potential),
    'current-density': copper.some(item => item.density),
    'return-path': Object.values(header.nets).some(net => net.return),
    'impedance': header.impedance.length > 0,
    'magnetic-field': !!magnetic?.length,
    'electric-stress': !!electric?.length || !!electricSurface || header.places.some(place => place.kind === 'gap'),
  }
  return fieldQuantities.filter(quantity => has[quantity])
}

function withKisiData(data: FieldData, known: KisiPieces | null, key: string | null): FieldData {
  const header = withKisi(data.header, known, key)
  return header === data.header ? data : { ...data, header }
}

function dataAxis(data: FieldData): FieldAxis {
  return { unit: data.header.axis.unit, from: data.axis[0], to: data.axis[data.axis.length - 1] }
}

interface Settings {
  key: string
  quantity?: FieldQuantity
  scale: FieldScale
  peak: boolean
  slices: typeof DEFAULT_SLICES_MM
  marks: Pick<FieldDisplay, 'flow' | 'places' | 'probes'>
  channels: Record<string, FieldChannel[]>
}

function loadSettings(key: string): Settings {
  const saved = readLabState(key)
  return {
    key, quantity: saved.fieldQuantity, scale: saved.fieldScale ?? 'auto', channels: saved.channels ?? {},
    peak: false, slices: DEFAULT_SLICES_MM, marks: { flow: true, places: true, probes: true },
  }
}

/** What belongs to the shown result and goes with it. Until somebody chooses a place, the first one of the quantity is meant. */
interface ResultSettings { id: string | null; place: string | null | undefined; window: [number, number] | null; channels: FieldChannel[] | null }
const fresh = (id: string | null): ResultSettings => ({ id, place: undefined, window: null, channels: null })

interface FieldViewOptions {
  api: ReturnType<typeof createApi>
  name: string
  storageKey: string
  /** The viewed revision. */
  revision: string
  tab: string
  canRun: boolean
  selectedNet: string
  layout: Pick<ProjectLayoutView, 'fieldDisplay' | 'setFieldDisplay' | 'flipped'>
  onError: (error: unknown) => void
}

export function useFieldView({ api, name, storageKey, revision, tab, canRun, selectedNet, layout, onError }: FieldViewOptions): FieldView {
  const [clock] = useState(() => createFieldClock())
  const [hint] = useState(() => createBoardHintStore())
  const reportError = useRef(onError)
  reportError.current = onError
  /** What would be shown of any fields, as the page is set now. */
  const pictureOf = useRef<(data: FieldData | null, places: FieldPlace[] | undefined) => ShownPicture>(null)
  const session = useMemo(() => createFieldSession(api, name, error => reportError.current(error), data => prepareShown(data, () => pictureOf.current!(data, data.header.places))), [api, name])
  const answered = useSession(session)
  const [settings, setSettings] = useState(() => loadSettings(storageKey))
  if (settings.key !== storageKey) setSettings(loadSettings(storageKey))
  const [choice, setChoice] = useState<{ project: string; result: FieldResult | null }>({ project: name, result: null })
  const chosen = choice.project === name ? choice.result : null
  const [pick, setPick] = useState<{ project: string; revision: string; run: FieldRun | null }>({ project: name, revision, run: null })
  if (pick.project !== name || pick.revision !== revision) setPick({ project: name, revision, run: null })
  const picked = pick.project === name && pick.revision === revision ? pick.run : null
  const [listed, setListed] = useState<{ project: string; latest: LabResultSummary[]; atVisit: LabResultSummary[] }>({ project: name, latest: [], atVisit: [] })
  const lastWanted = useRef<{ session: FieldSession; result: FieldResult | null } | null>(null)
  const seenStates = useRef(new Map<string, FieldRunState>())
  const onBoard = tab === 'PCB' || tab === '3D'

  useEffect(() => () => session.select(null), [session])
  useEffect(() => { session.allowStart(canRun) }, [session, canRun])
  useEffect(() => { clock.pause() }, [clock, tab])

  useEffect(() => {
    if (!name || !revision || !onBoard) return
    let active = true
    let hasAnswer = false
    let timer: ReturnType<typeof setTimeout> | undefined
    async function ask() {
      try {
        const next = await api.labResults(name)
        if (!active) return
        const { result: followed, state } = session.get()
        seenStates.current = statesBesideList(seenStates.current, followed)
        const isFirst = !hasAnswer
        hasAnswer = true
        setListed(previous => {
          if (isFirst || previous.project !== name) return { project: name, latest: next, atVisit: next }
          return JSON.stringify(previous.latest) === JSON.stringify(next) ? previous : { ...previous, latest: next }
        })
        // Somebody else may have calculated it again after the session heard the end.
        const listedState = next.find(item => item.id === followed)?.fields
        if (state && !isActive(state) && listedState && listedState !== state) session.retryData()
      } catch { /* Without the list only Lab's result can be shown. */ }
      if (active) timer = setTimeout(askAgain, LIST_AGAIN_MS)
    }
    function askAgain() {
      if (document.hidden) timer = setTimeout(askAgain, LIST_AGAIN_MS)
      else void ask()
    }
    void ask()
    return () => { active = false; clearTimeout(timer) }
  }, [api, name, onBoard, revision, session])

  if (answered.result && answered.state) seenStates.current.set(answered.result, answered.state)
  // The session may have heard more about a result than the list, which is some seconds old.
  const [latest, atVisit] = useMemo(() => [listed.latest, listed.atVisit].map(list => listed.project !== name ? [] : list.map(item => ({ ...item, fields: seenStates.current.get(item.id) ?? item.fields }))), [listed, name, answered.result, answered.state])
  const runs = useMemo(() => latest.filter(item => item.revision === revision), [latest, revision])
  const knownState = chosen && (seenStates.current.get(chosen.id) ?? latest.find(item => item.id === chosen.id)?.fields ?? null)
  const onOtherTab = lastWanted.current?.session === session ? lastWanted.current.result : null
  const followed = followedResult(answered)
  // Decided with the list at the start of the visit: a run that comes later must not change the picture by itself.
  const forBoard = useMemo(() => boardResult(chosen, knownState, atVisit, { revision, followed, picked }), [chosen, knownState, atVisit, revision, followed, picked])
  // The fields of a pick stay loaded from a board to Lab, while Lab still loads the report.
  const wanted = tab === 'Lab' ? picked ? forBoard : chosen : onBoard ? forBoard : onOtherTab
  const wantedId = wanted?.id ?? null
  useEffect(() => {
    lastWanted.current = { session, result: wanted }
    session.select(wantedId)
  }, [session, wanted, wantedId])

  // The session follows after this render. Until then nothing of the earlier result may show.
  const server = answered.result === wantedId ? answered : emptySession
  const ownData = server.shown?.data ?? null, summary = server.shown?.summary ?? null
  const result = useMemo(() => wanted && (wanted.axis || !ownData ? wanted : { ...wanted, axis: dataAxis(ownData) }), [wanted, ownData])
  const id = result?.id ?? null
  useEffect(() => { hint.clear() }, [hint, id, tab])
  useEffect(() => () => hint.clear(), [hint])
  const shownRun = useMemo(() => latest.find(item => item.id === id) ?? (picked?.id === id ? picked : null), [latest, picked, id])
  const [ofResult, setOfResult] = useState(() => fresh(null))
  if (ofResult.id !== id) setOfResult(fresh(id))

  const [kisi, setKisi] = useState<KisiPieces | null>(null)
  const key = useMemo(() => kisiKey(name, server.result, summary), [name, server.result, summary])
  const data = useMemo(() => ownData && withKisiData(ownData, kisi, key), [ownData, kisi, key])
  const shown = useMemo(() => server.shown && { ...server.shown, data }, [server.shown, data])
  const fromKisi = useMemo(() => kisiNets(ownData?.header.impedance ?? [], kisi, key), [ownData, kisi, key])

  const places = data?.header.places ?? summary?.places
  const start = result?.axis?.from ?? 0
  // Another calculation of the same result leaves the time where it is until its own first moment is known.
  const opened = useRef<{ id: string | null; at: number | undefined }>({ id, at: undefined })
  if (opened.current.id !== id) opened.current = { id, at: undefined }
  opened.current.at = firstMoment({ state: shown ? 'ready' : server.state, moments: server.moments, places }) ?? opened.current.at
  const suggested = opened.current.at ?? start
  useEffect(() => { clock.reset(0) }, [clock, id])
  useEffect(() => {
    const axis = server.recordAxis ?? ownData?.axis ?? Float64Array.from(result?.axis ? [result.axis.from, result.axis.to] : [])
    clock.follow(axis, result?.axis?.unit === 'Hz')
  }, [clock, id, server.recordAxis, ownData, result?.axis])
  useEffect(() => { clock.suggest(suggested) }, [clock, id, suggested])

  const bench = result?.bench ?? null
  const channels = useMemo(
    () => ofResult.channels ?? firstChannels(server.traces, bench === null ? undefined : settings.channels[bench], server.moments),
    [ofResult.channels, server.traces, server.moments, settings.channels, bench],
  )
  const latestChannels = useRef(channels)
  latestChannels.current = channels
  const setChannels = useCallback((next: FieldChannel[]) => {
    latestChannels.current = next
    setOfResult(previous => ({ ...previous, channels: next }))
    if (bench === null) return
    setSettings(previous => ({ ...previous, channels: { ...previous.channels, [bench]: next } }))
    writeLabState(storageKey, { channels: { ...readLabState(storageKey).channels, [bench]: next } })
  }, [bench, storageKey])

  const { fieldDisplay, setFieldDisplay, flipped } = layout
  const quantity = settings.quantity ?? (result?.axis?.unit === 'Hz' ? 'magnetic-field' : 'voltage-drop')
  const chosenSlice = settings.slices[sliceKey(quantity)]
  pictureOf.current = (data, places) => ({
    quantity, scale: settings.scale, peak: settings.peak, selectedNet,
    sliceMm: tab === 'PCB' ? viewedSlice(chosenSlice, flipped, data ? fieldHeights(data, quantity) : []) : chosenSlice,
    place: ofResult.place === undefined ? places?.find(place => placeQuantity(place.kind) === quantity)?.id ?? null : ofResult.place,
  })
  const { sliceMm, place } = pictureOf.current(data, places)
  const latestKey = useRef(key)
  latestKey.current = key
  const shownFieldsId = server.shown?.id
  // For the fields as they are drawn: the session may be ahead of the page.
  const askKisi = useCallback(async (ask: typeof api.labImpedance, net: string) => {
    if (!server.result) throw new Error('No result is shown.')
    const answer = await ask(name, server.result, net, shownFieldsId)
    if (key && key === latestKey.current) setKisi(known => remembered(known, key, answer))
    return answer
  }, [name, server.result, shownFieldsId, key])
  // Whoever keeps samples asks for them again when this function changes.
  const trace = useCallback((id: string) => session.trace(id), [session, server.record])
  const actions = useMemo(() => ({
    selectResult: (next: FieldResult | null) => setChoice({ project: name, result: next }),
    pickRun: (run: FieldRun | null) => setPick(previous => previous.project === name && previous.revision === revision && previous.run === run ? previous : { project: name, revision, run }),
    retryData: session.retryData, calculate: session.calculate, recalculateWith: session.recalculateWith, stop: session.stop, limitChanged: session.limitChanged, retryTraces: session.retryTraces,
    setQuantity: (quantity: FieldQuantity) => {
      setSettings(previous => ({ ...previous, quantity }))
      setOfResult(previous => ({ ...previous, place: undefined }))
      writeLabState(storageKey, { fieldQuantity: quantity })
    },
    setScale: (scale: FieldScale) => { setSettings(previous => ({ ...previous, scale })); writeLabState(storageKey, { fieldScale: scale }) },
    setPeak: (peak: boolean) => setSettings(previous => ({ ...previous, peak })),
    impedance: (net: string) => askKisi(api.labImpedance, net),
    impedanceRun: (net: string) => askKisi(api.labImpedanceRun, net),
    setWindow: (window: [number, number] | null) => { clock.limit(window); setOfResult(previous => ({ ...previous, window })) },
  }), [api, askKisi, clock, name, revision, session, storageKey])

  return useMemo<FieldView>(() => ({
    ...actions, trace, result, shownRun, clock, runs, pickedRun: picked?.id ?? null,
    state: server.state, code: server.code, reason: server.reason, endedBy: server.endedBy, needsS: server.needsS, elapsedS: server.elapsedS, progress: server.progress,
    limitS: server.limitS, projectLimitS: server.projectLimitS, ahead: server.ahead, isStopping: server.isStopping,
    options: server.options, shown, kisiNets: fromKisi, dataFailed: server.dataFailed,
    traces: server.traces, moments: server.moments, tracesState: server.tracesState, tracesReason: server.tracesReason,
    quantity, scale: settings.scale, peak: settings.peak, sliceMm, hint,
    setSliceMm: height => setSettings(previous => ({ ...previous, slices: { ...previous.slices, [sliceKey(quantity)]: height } })),
    display: { ...settings.marks, kicadOpacity: fieldDisplay.kicadOpacity, modelOpacity: fieldDisplay.modelOpacity, board: fieldDisplay.board, components: fieldDisplay.components },
    setDisplay: change => {
      const { flow, places: placesShown, probes, ...saved } = change
      const own = Object.fromEntries(Object.entries({ flow, places: placesShown, probes }).filter(([, value]) => value !== undefined))
      if (Object.keys(own).length) setSettings(previous => ({ ...previous, marks: { ...previous.marks, ...own } }))
      if (Object.keys(saved).length) setFieldDisplay(saved satisfies Partial<SavedFieldDisplay>)
    },
    isPlaceChosen: ofResult.place !== undefined,
    place,
    setPlace: next => {
      setOfResult(previous => ({ ...previous, place: next }))
      const at = places?.find(place => place.id === next)?.at
      if (typeof at === 'number') clock.set(at)
    },
    channels, setChannels,
    probe: trace => {
      const next = withProbe(latestChannels.current, trace, server.traces)
      if (next) setChannels(next)
      return next ? 'added' : 'full'
    },
    replaceChannel: (number, trace) => setChannels(putChannel(latestChannels.current, channelFor(number, trace, server.traces, latestChannels.current))),
    window: ofResult.window,
    shownIn: view => view === 'Lab' || fieldDisplay[savedAs[view]],
    setShownIn: (view, shown) => setFieldDisplay({ [savedAs[view]]: shown }),
  }), [actions, trace, result, shownRun, clock, runs, picked, server, shown, fromKisi, settings, quantity, sliceMm, fieldDisplay, setFieldDisplay, ofResult, place, places, channels, setChannels])
}
