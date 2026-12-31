import { useState } from 'react'
import type { FieldRunState, FieldView } from './useFieldView'

export function escapeAction(state: {
  focusedObjects: boolean; layersOpen?: boolean; hasRoute: boolean; hasSelectedNet: boolean
  hasSelection: boolean; objectsOpen: boolean; closeInspector: boolean
}): 'objects' | 'layers' | 'route' | 'net' | 'selection' | 'inspector' | null {
  if (state.focusedObjects) return 'objects'
  if (state.layersOpen) return 'layers'
  if (state.hasRoute) return 'route'
  if (state.hasSelectedNet) return 'net'
  if (state.hasSelection) return 'selection'
  if (state.objectsOpen) return 'objects'
  if (state.closeInspector) return 'inspector'
  return null
}

/** The views that show results on a board: Layout and 3D View. */
export type ResultTab = 'PCB' | '3D'
/** The independently remembered folds of the inspector. */
export const inspectorSectionNames = ['labRun', 'simulation', 'visualization', 'places', 'impedance', 'connections', 'validity', 'route', 'component', 'net', 'checks', 'bom', 'status', 'project', 'revisions'] as const
/** A section whose fold can be remembered. */
export type InspectorSectionName = typeof inspectorSectionNames[number]
/** The page facts that determine undecided defaults. */
export type InspectorSituation = { hasSimulation: boolean; hasSelection: boolean }
/** Explicit decisions, absent until a person changes a fold. */
export type InspectorDecisions = Partial<Record<InspectorSectionName, boolean>>
/** What a section needs to know about its fold, and how to record a decision. */
export interface InspectorFolds {
  isOpen: (name: InspectorSectionName) => boolean
  setOpen: (name: InspectorSectionName, open: boolean) => void
}

/** Returns the default until the person decides otherwise. */
export function defaultInspectorOpen(name: InspectorSectionName, situation: InspectorSituation): boolean {
  if (name === 'checks' || name === 'bom') return false
  if (name === 'status' || name === 'project' || name === 'revisions') return !situation.hasSimulation && !situation.hasSelection
  return name !== 'connections' && name !== 'validity'
}

/** Reads known boolean decisions, tolerating inaccessible or invalid storage. */
export function readInspectorSections(key: string): InspectorDecisions {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(key) ?? '{}')
    if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
    const record = value as Record<string, unknown>
    return Object.fromEntries(inspectorSectionNames.filter(name => typeof record[name] === 'boolean').map(name => [name, record[name]]))
  } catch {
    return {}
  }
}

/** Keeps fold decisions in browser storage under the caller's key. */
export function useInspectorFolds(storageKey: string, situation: InspectorSituation): InspectorFolds {
  const [saved, setSaved] = useState(() => ({ key: storageKey, decisions: readInspectorSections(storageKey) }))
  if (saved.key !== storageKey) setSaved({ key: storageKey, decisions: readInspectorSections(storageKey) })
  const decisions = saved.key === storageKey ? saved.decisions : readInspectorSections(storageKey)
  return {
    isOpen: (name: InspectorSectionName) => decisions[name] ?? defaultInspectorOpen(name, situation),
    setOpen: (name: InspectorSectionName, open: boolean) => {
      const next = { ...decisions, [name]: open }
      setSaved({ key: storageKey, decisions: next })
      try { localStorage.setItem(storageKey, JSON.stringify(next)) } catch { /* Storage can be unavailable. */ }
    },
  }
}

/** The states in which a run has fields, or is calculating them. */
const PICTURE_STATES: readonly FieldRunState[] = ['ready', 'waiting', 'recording', 'calculating']

/**
 * Whether a run can show fields: it has them or gets them, or the person may calculate them. The state of the
 * answer comes first; until it has arrived, the state listed for the run decides.
 */
export function canShowFields(state: FieldRunState | null, listed: FieldRunState | undefined, canRun: boolean): boolean {
  if (state) return PICTURE_STATES.includes(state)
  if (listed === 'failed' || listed === 'refused') return false
  if (listed === 'none') return canRun
  return true
}

/** The Simulation section stands while a run is on display, or one of the runs can have fields. */
export function showsSimulation({ result, runs }: Pick<FieldView, 'result' | 'runs'>): boolean {
  return !!result || runs.some(run => run.fields !== 'refused')
}

/** The Visualization section stands while the run on display can show fields. */
export function showsVisualization({ result, shownRun, state }: Pick<FieldView, 'result' | 'shownRun' | 'state'>, canRun: boolean): boolean {
  return !!result && canShowFields(state, shownRun?.fields, canRun)
}

/** Answers each request object once, also when the inspector mounts again. */
export function takeRequest(request: object | null, answered: WeakSet<object>): boolean {
  if (!request || answered.has(request)) return false
  answered.add(request)
  return true
}
