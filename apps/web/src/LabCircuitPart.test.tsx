import type { ComponentProps } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { createApi } from './api'
import { testView } from './fieldTestView'
import type { LabInfo, LabResultSummary } from './lab'
import { LabCircuitPart } from './LabCircuitPart'
import { createLabRunSession, type LabRunSession } from './labRunSession'
import { createTestPage } from './reactTestPage'
import type { Project } from './types'

/** The page of this test cannot hold a select. */
vi.mock('./LabFields.tsx', () => ({ LabFields: () => null }))

const row = (id: string, bench: string): LabResultSummary => ({
  id, revision: 'v1', source: 'page', created: '2026-01-01T00:00:00Z', status: 'simulated', engine: 'engine', axis: 's',
  settings: { bench }, checks: { pass: 1, fail: 0, unknown: 0 }, check_status: {}, traces: [], points: 0, waveform_sha256: null, fields: 'none',
})
const info: LabInfo = {
  revision: 'v1', profile: 'general', label: 'General', fields: [], models: [], backends: [], defaults: {},
  benches: [
    { id: 'step', corners: [], probes: [{ id: 'out', kind: 'voltage', net: 'VOUT' }, { id: 'return', kind: 'voltage', net: 'RETURN' }] },
    { id: 'start', corners: [], probes: [{ id: 'in', kind: 'voltage', net: 'VIN' }] },
  ],
}
const project = { name: 'p', revision: 'v1', history: [], jobs: [], design: { components: [], simulation_spec: { ground: 'RETURN' } } } as unknown as Project
const { globals, place, someTasks } = createTestPage()
const mouse = { pointerType: 'mouse', currentTarget: {} }

let root: Root
beforeEach(() => {
  for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
  vi.stubGlobal('HTMLElement', class {})
  vi.stubGlobal('localStorage', { getItem: () => null, setItem: () => {} })
  root = createRoot(place as unknown as Element)
})
afterEach(async () => { root.unmount(); await someTasks(); vi.unstubAllGlobals() })

async function open(profile: LabInfo['profile'] = 'general') {
  const calls: string[] = []
  const api = {
    labInspect: async () => ({ ...info, profile }), labCampaigns: async () => [],
    labFields: vi.fn(), labTraces: vi.fn(), labFieldsRun: vi.fn(),
  }
  const field = testView({ result: null, shown: null, pickRun: run => { if (run) calls.push(`pick ${run.id}, hint ${field.hint.get()?.kind ?? 'none'}`) } })
  const stored = createLabRunSession({ api: {} as Parameters<typeof createLabRunSession>[0]['api'], project: 'p', storageKey: 'key', onError: () => {}, onShown: () => {} })
  const session: LabRunSession = { ...stored, select: id => { calls.push(`select ${id}`) } }
  const props = {
    project, api: api as unknown as ReturnType<typeof createApi>, onError: () => {}, revision: 'v1', canWrite: true, firmware: null, onShowTrace: () => {}, onLabel: () => {},
    storageKey: 'key', onCount: () => {}, limitRequest: null, board: { field } as ComponentProps<typeof LabCircuitPart>['board'], session,
    runs: { ...stored.get(), revision: 'v1', isListLoaded: true, results: [row('a', 'step'), row('b', 'start')] }, whenShown: { current: () => {} }, isOpenPart: true,
  }
  root.render(<LabCircuitPart {...props} />)
  await someTasks()
  const button = (id: string) => place.all().find(node => node.handlers?.['data-lab-result'] as unknown === id)!.handlers
  return { api, calls, field, button }
}

it('marks what the bench of a hovered result names, and selects nothing', async () => {
  const { api, calls, field, button } = await open()
  button('a').onPointerEnter(mouse)
  expect(field.hint.get()).toMatchObject({ kind: 'result', resultId: 'a', declared: [{ name: 'VOUT' }] })
  button('b').onPointerEnter({ ...mouse, currentTarget: {} })
  expect(field.hint.get()).toMatchObject({ kind: 'result', resultId: 'b', declared: [{ name: 'VIN' }] })
  expect(calls).toEqual([])
  for (const call of [api.labFields, api.labTraces, api.labFieldsRun]) expect(call).not.toHaveBeenCalled()
})

it('clears the hint before a clicked result is picked and selected', async () => {
  const { calls, field, button } = await open()
  button('b').onPointerEnter(mouse)
  expect(field.hint.get()).not.toBeNull()
  button('b').onClick()
  expect(calls).toEqual(['pick b, hint none', 'select b'])
  expect(field.hint.get()).toBeNull()
})

it('has no hints for a built-in circuit, and still selects', async () => {
  const { calls, field, button } = await open('buck')
  button('a').onPointerEnter(mouse)
  expect(field.hint.get()).toBeNull()
  button('a').onClick()
  expect(calls).toEqual(['select a'])
})
