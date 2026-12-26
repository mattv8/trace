import { createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { createApi } from './api'
import type { FieldAnswer, ImpedanceAnswer } from './fieldApi'
import { useImpedance } from './FieldImpedance.tsx'
import { testShown, testSummary, testView } from './fieldTestView'
import { useFieldView, type FieldResult, type FieldView } from './useFieldView'

/** Nothing is put into the page, so React needs no more of it than this. */
const page = { nodeType: 9, addEventListener: () => {}, activeElement: null }
const place = { nodeType: 1, addEventListener: () => {}, ownerDocument: page, tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml' }
const someTasks = () => new Promise(done => { setTimeout(done, 40) })
const impedance: ImpedanceAnswer = { state: 'ready', net: 'V5', precise: false, segments: [], pairs: [], crosstalk: [], vias: [], reason: null, elapsed_s: null }

let root: Root
async function draw(use: () => void) {
  root.render(createElement(() => { use(); return null }))
  await someTasks()
}
beforeEach(() => {
  vi.stubGlobal('window', { document: page, HTMLIFrameElement: class {} })
  vi.stubGlobal('document', page)
  vi.stubGlobal('localStorage', { getItem: () => null, setItem: () => {} })
  root = createRoot(place as unknown as Element)
})
afterEach(async () => { root.unmount(); await someTasks(); vi.unstubAllGlobals() })

it('asks for the impedance of the fields on display while others are calculated, also after a reload', async () => {
  const earlier = { data_id: 'data 1', options: { detail: 'standard' }, summary: testSummary, limit_s: 600 } as const
  const calculating: FieldAnswer = {
    state: 'calculating', code: null, reason: null, ended_by: null, needs_seconds: null, elapsed_s: 1, progress: 0.2, limit_s: 600, project_limit_s: 600, ahead: null,
    options: { detail: 'fine' }, summary: null, data_id: null, earlier,
  }
  const api = {
    labFields: async () => calculating, labFieldsData: () => new Promise(() => {}), labTraces: async () => ({ traces: [], moments: [] }),
    labImpedance: vi.fn(async () => impedance), labImpedanceRun: vi.fn(async () => impedance),
  }
  const result: FieldResult = { id: 'one', label: 'one', revision: 'r1', bench: null, axis: { unit: 's', from: 0, to: 1 } }
  const layout = { fieldDisplay: {}, setFieldDisplay: () => {}, flipped: false } as unknown as Parameters<typeof useFieldView>[0]['layout']
  const options = { api: api as unknown as ReturnType<typeof createApi>, name: 'board', storageKey: 'key', revision: 'r1', tab: 'Lab', canRun: true, layout, onError: () => {} }
  let view!: FieldView
  await draw(() => { view = useFieldView(options) })
  view.selectResult(result)
  await someTasks()
  expect(view).toMatchObject({ state: 'calculating', options: { detail: 'fine' }, shown: { id: 'data 1', options: { detail: 'standard' }, isEarlier: true } })
  await view.impedance('V5')
  expect(api.labImpedance).toHaveBeenCalledExactlyOnceWith('board', 'one', 'V5', 'data 1')
  await view.impedanceRun('V5')
  expect(api.labImpedanceRun).toHaveBeenCalledExactlyOnceWith('board', 'one', 'V5', 'data 1')
})

it('asks for the impedance again once other fields are on display', async () => {
  const ask = vi.fn(async () => impedance)
  const Reader = ({ id }: { id: string }) => { useImpedance({ ...testView(), shown: testShown({ id }), impedance: ask }, 'V5'); return null }
  for (const [id, times] of [['data 1', 1], ['data 1', 1], ['data 2', 2]] as const) {
    root.render(createElement(Reader, { id }))
    await someTasks()
    expect(ask).toHaveBeenCalledTimes(times)
  }
})
