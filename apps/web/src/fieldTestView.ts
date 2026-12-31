import { createFieldClock } from './fieldClock'
import { createBoardHintStore } from './boardHint'
import type { FieldSummary } from './fieldApi'
import type { FieldPlace } from './fieldData'
import type { ShownFields } from './fieldSession'
import type { FieldView } from './useFieldView'

const MICRO = 1e-6

export const testPlace = (more: Partial<FieldPlace> = {}): FieldPlace => ({
  id: 'drop-1', kind: 'drop', net: 'V5', other_net: null, layer: 'F.Cu', at_mm: [44, 10], value: 0.2033, unit: 'V', at: 0.55 * MICRO,
  title: 'V5 from J1.1 to J2.1', detail: 'Mostly inductance', text: 'V5 from J1.1 to J2.1: 203 mV at 550 ns.', ...more,
})

export const testSummary: FieldSummary = Object.freeze<FieldSummary>({
  analysis: 'tran', bytes: 1, impedance: [],
  places: [testPlace(), ...Array.from({ length: 6 }, (_, index) => testPlace({ id: `drop-${index + 2}`, net: 'GND', title: `Place ${index + 2}`, text: `Place ${index + 2}: 1 mV.` }))],
  nets: { V5: { state: 'ok' }, GND: { state: 'approximate' }, LOST: { state: 'missing', reason: 'U1 has no model.' } },
  limits: { highest_hz: 131516258.5, reproduction_error_pct: 1.34, mesh: { pitch_mm: 0.125, error_pct: 3, automatic: true }, notes: ['Parts count as flat connections between their pads.'] },
  stack: {
    layers: { 'F.Cu': [0, 0.035], 'B.Cu': [1.565, 0.035] }, resistivity_ohm_m: 1.72e-8, temperature_c: 20, via_plating_mm: 0.025, relative_uncertainty: 0.25,
    permittivity: [4.4], assumed: true,
  },
  connections: [
    { id: 'source:supply', kind: 'source', net: 'V5', pads: [['J1', '1']], return_pads: [], chosen: 'automatic', candidates: [['J1', '1'], ['C1', '1']] },
    { id: 'load:device', kind: 'load', net: 'V5', pads: [['J2', '1']], return_pads: [], chosen: 'bench', candidates: [['J2', '1']] },
  ],
})

export const testShown = (more: Partial<ShownFields> = {}): ShownFields => ({ id: 'data 1', options: {}, summary: testSummary, limitS: 600, data: null, isEarlier: false, ...more })

/** What a test may set: the view, and by themselves the summary and the data of the fields on display. */
export type TestView = Partial<FieldView> & Partial<Pick<ShownFields, 'summary' | 'data'>>

/** A finished calculation without its pictures, for tests of the parts around them. */
export function testView({ summary = testSummary, data = null, ...more }: TestView = {}): FieldView {
  const nothing = () => {}
  const result = more.result === undefined ? { id: 'r1', label: 'load-step, nominal', revision: 'v1', bench: 'load-step', axis: { unit: 's', from: 0, to: 4 * MICRO } } : more.result
  return {
    runs: [], shownRun: more.runs?.find(run => run.id === result?.id) ?? null, pickedRun: null, pickRun: nothing, selectResult: nothing,
    state: 'ready', code: '', reason: '', endedBy: null, needsS: null, elapsedS: 5, progress: 1, limitS: 600, projectLimitS: 600, ahead: null, isStopping: false, options: {}, shown: summary || data ? testShown({ summary, data }) : null, dataFailed: false, retryData: nothing,
    calculate: nothing, recalculateWith: nothing, stop: nothing, limitChanged: nothing, traces: [], moments: [], tracesState: 'ready', tracesReason: '', retryTraces: nothing, trace: () => Promise.reject(new Error('no trace')),
    quantity: 'voltage-drop', setQuantity: nothing, scale: 'auto', setScale: nothing, peak: false, setPeak: nothing, sliceMm: 0.5, setSliceMm: nothing,
    display: { flow: true, places: true, probes: true, kicadOpacity: 0.35, modelOpacity: 0.85, board: true, components: true }, setDisplay: nothing,
    place: null, isPlaceChosen: false, setPlace: nothing, hint: createBoardHintStore(), kisiNets: {}, impedance: () => new Promise(() => {}), impedanceRun: () => new Promise(() => {}), channels: [], setChannels: nothing, probe: () => 'added', replaceChannel: nothing, window: null, setWindow: nothing,
    clock: createFieldClock(), shownIn: () => true, setShownIn: nothing, ...more, result,
  } satisfies FieldView
}
