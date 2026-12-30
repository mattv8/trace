import { useEffect, useRef, useState } from 'react'
import type { createApi } from './api'
import { hintForDeclaredResult, hintForResult, isFocusVisible, type BoardHint, type HintFocusHandlers } from './boardHint'
import type { FieldRunState, FieldSummary, FieldTraceList } from './fieldApi'
import type { LabInfo, LabResultSummary } from './lab'
import { readLabState } from './labPart'
import { firstChannels, type FieldView } from './useFieldView'

/** So long the pointer or the focus rests on a row before anything is loaded for it. */
const HOVER_DELAY_MS = 120

export interface LabResultHintOptions {
  /** Only general circuits have a board to mark. */
  enabled: boolean
  projectName: string
  /** The viewed revision. */
  revision: string
  groundNet?: string
  info: Pick<LabInfo, 'benches' | 'diagnostic_suite'> | null
  field: Pick<FieldView, 'hint' | 'result' | 'shown' | 'channels' | 'quantity' | 'place'>
  api: Pick<ReturnType<typeof createApi>, 'labFields' | 'labTraces'>
  storageKey: string
  /** The rows of the list. What belongs to a row that is gone is dropped. */
  results?: readonly LabResultSummary[]
}

export interface LabResultHintController {
  /** Takes the options of the latest render, and drops what they make outdated. */
  update(options: LabResultHintOptions): void
  rowHintProps(row: LabResultSummary): HintFocusHandlers
  /** Drops the hint before another result is shown. Choosing the shown one again keeps it. */
  cancelForSelection(nextId: string): void
  /** Ends what goes on and forgets what was loaded. The controller can be used again. */
  dispose(): void
}

interface LoadedFields extends Pick<FieldTraceList, 'traces' | 'moments'> {
  fieldsState: FieldRunState | undefined
  dataId: string
  summary: FieldSummary
}

/** One stay of the pointer or the focus on a row. */
interface Interaction {
  rowId: string
  hint: BoardHint | null
  timer?: ReturnType<typeof setTimeout>
  request?: AbortController
}

const benchIdOf = ({ settings }: LabResultSummary): string | undefined => settings?.bench === undefined ? undefined : String(settings.bench)

/** Marks on the board what a result in the list is about. It only reads, and never selects or calculates anything.
 *  An event may come before the update of its render, so each one reads the latest options itself. */
export function createLabResultHintController(readLatestOptions: () => LabResultHintOptions): LabResultHintController {
  let options = readLatestOptions()
  /** The latest one, which alone may load and show something. */
  let active: Interaction | null = null
  let shownHint: BoardHint | null = null
  const cache = new Map<string, LoadedFields>()
  const pointerStays = new WeakMap<object, Interaction>()
  const focusStays = new WeakMap<object, Interaction>()

  const cacheKey = (row: LabResultSummary) => `${options.projectName}\0${row.id}`

  function isEligible(row: LabResultSummary): boolean {
    const { enabled, revision, field } = options
    return enabled && Boolean(row.id) && row.status !== 'unavailable' && row.revision === revision && (!field.result || field.result.revision === row.revision)
  }

  function dropOutdated(row: LabResultSummary) {
    const cached = cache.get(cacheKey(row))
    if (!cached) return
    const { result, shown } = options.field
    const hasOtherData = result?.id === row.id && !!shown && shown.id !== cached.dataId
    if (cached.fieldsState !== row.fields || hasOtherData) cache.delete(cacheKey(row))
  }

  function pruneCache(results: readonly LabResultSummary[]) {
    const listed = new Set(results.map(cacheKey))
    for (const key of cache.keys()) if (!listed.has(key)) cache.delete(key)
    results.forEach(dropOutdated)
  }

  function declaredHint(row: LabResultSummary): BoardHint | null {
    const { info, groundNet } = options
    const benchId = benchIdOf(row)
    const bench = [...(info?.benches ?? []), ...(info?.diagnostic_suite?.benches ?? [])].find(item => item.id === benchId)
    return hintForDeclaredResult({ resultId: row.id, bench, settings: row.settings, groundNet })
  }

  function selectedHint(row: LabResultSummary): BoardHint | null {
    const { shown, channels, quantity, place } = options.field
    const fields = shown?.data?.header ?? shown?.summary
    if (!fields) return declaredHint(row)
    return hintForResult({ resultId: row.id, channels, connections: fields.connections, places: fields.places, quantity, selectedPlaceId: place })
  }

  function loadedHint(row: LabResultSummary, { traces, moments, summary }: LoadedFields): BoardHint | null {
    const benchId = benchIdOf(row)
    const saved = benchId === undefined ? undefined : readLabState(options.storageKey).channels?.[benchId]
    return hintForResult({ resultId: row.id, channels: firstChannels(traces, saved, moments), connections: summary.connections, places: summary.places, quantity: options.field.quantity })
  }

  function knownHint(row: LabResultSummary): BoardHint | null {
    if (row.id === options.field.result?.id) return selectedHint(row)
    const cached = cache.get(cacheKey(row))
    return cached ? loadedHint(row, cached) : declaredHint(row)
  }

  const needsLoading = (row: LabResultSummary) => row.id !== options.field.result?.id && row.fields === 'ready' && !cache.has(cacheKey(row))

  function show(interaction: Interaction, hint: BoardHint | null) {
    interaction.hint = hint
    shownHint = hint
    if (hint) options.field.hint.set(hint)
    else options.field.hint.clear()
  }

  function clearOwnHint() {
    const { hint } = options.field
    if (shownHint && hint.get() === shownHint) hint.clear(shownHint)
    shownHint = null
  }

  function cancelActive() {
    clearTimeout(active?.timer)
    active?.request?.abort()
    active = null
  }

  function update(next: LabResultHintOptions) {
    options = next
    const { results } = options
    if (!results) return
    pruneCache(results)
    if (!active || results.some(({ id }) => id === active?.rowId)) return
    cancelActive()
    clearOwnHint()
  }

  async function loadFields(row: LabResultSummary, signal: AbortSignal): Promise<LoadedFields | null> {
    const { api, projectName } = options
    const { state, summary, data_id: dataId } = await api.labFields(projectName, row.id, signal)
    if (state !== 'ready' || !summary || !dataId || signal.aborted) return null
    const { traces, moments } = await api.labTraces(projectName, row.id, dataId, signal)
    return { fieldsState: row.fields, dataId, summary, traces, moments }
  }

  async function loadAndShow(interaction: Interaction, row: LabResultSummary) {
    const key = cacheKey(row)
    interaction.request = new AbortController()
    // Without the fields the bench still names something, so a failure needs no message.
    const loaded = await loadFields(row, interaction.request.signal).catch(() => null)
    if (active !== interaction) return
    if (loaded) cache.set(key, loaded)
    // Another result or revision may be on display by now.
    if (isEligible(row)) show(interaction, knownHint(row))
  }

  function enter(row: LabResultSummary, element: object, stays: WeakMap<object, Interaction>) {
    update(readLatestOptions())
    cancelActive()
    if (!isEligible(row)) {
      stays.delete(element)
      clearOwnHint()
      return
    }
    const interaction: Interaction = { rowId: row.id, hint: null }
    active = interaction
    stays.set(element, interaction)
    dropOutdated(row)
    if (!needsLoading(row)) {
      show(interaction, knownHint(row))
      return
    }
    clearOwnHint()
    interaction.timer = setTimeout(() => { void loadAndShow(interaction, row) }, HOVER_DELAY_MS)
  }

  /** The hint that this stay still has on the board, or null. */
  function endStay(element: object, stays: WeakMap<object, Interaction>): BoardHint | null {
    const interaction = stays.get(element)
    stays.delete(element)
    if (!interaction) return null
    if (active === interaction) cancelActive()
    // The store has one timer: to clear a hint that is gone would keep the present one from being cleared.
    return options.field.hint.get() === interaction.hint ? interaction.hint : null
  }

  function leave(element: object, stays: WeakMap<object, Interaction>) {
    const hint = endStay(element, stays)
    if (hint) options.field.hint.scheduleClear(hint)
  }

  return {
    update,
    rowHintProps: row => ({
      onPointerEnter: event => { if (event.pointerType !== 'touch') enter(row, event.currentTarget, pointerStays) },
      onPointerLeave: event => { if (event.pointerType !== 'touch') leave(event.currentTarget, pointerStays) },
      onPointerCancel: event => {
        const hint = endStay(event.currentTarget, pointerStays)
        if (hint) options.field.hint.clear(hint)
      },
      onFocus: event => { if (isFocusVisible(event.currentTarget)) enter(row, event.currentTarget, focusStays) },
      onBlur: event => leave(event.currentTarget, focusStays),
    }),
    cancelForSelection: nextId => {
      update(readLatestOptions())
      if (nextId === options.field.result?.id) return
      cancelActive()
      clearOwnHint()
    },
    dispose: () => {
      cancelActive()
      clearOwnHint()
      cache.clear()
    },
  }
}

export function useLabResultHints(options: LabResultHintOptions): LabResultHintController {
  const latestOptions = useRef(options)
  latestOptions.current = options
  const [controller] = useState(() => createLabResultHintController(() => latestOptions.current))
  const { projectName, revision } = options
  useEffect(() => () => controller.dispose(), [controller, projectName, revision])
  useEffect(() => controller.update(options), [controller, options])
  return controller
}
