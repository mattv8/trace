// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { createApi } from './api'
import type { FieldAnswer, FieldRunState, ImpedanceAnswer } from './fieldApi'
import { useImpedance } from './FieldImpedance.tsx'
import { parseFieldData, type FieldData } from './fieldData'
import { fieldPicture, isPeakReady, needsPreparation } from './fieldPicture'
import { useRecordHere } from './FieldValueHere.tsx'
import { useFirstChannel } from './FieldStrip.tsx'
import { testShown, testSummary, testView } from './fieldTestView'
import { prepareShown, useFieldPicture, type ShownPicture } from './useFieldPicture'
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
afterEach(async () => {
  await act(async () => { root.unmount() })
  vi.restoreAllMocks()
  vi.useRealTimers()
  await someTasks()
  vi.unstubAllGlobals()
})

const file = readFileSync(new URL('../../../tests/data/fields/plane-feed.trcf', import.meta.url)).buffer.slice(0) as ArrayBuffer
function readFields(): FieldData {
  const parsed = parseFieldData(file.slice(0))
  if (!parsed.ok) throw new Error(parsed.error)
  return parsed.data
}
/** Without the ends of the scale, which the page then has to search. */
function readUnranked(): FieldData {
  const data = readFields()
  for (const net of Object.values(data.header.nets)) delete net.drop_range
  return data
}
const answerOf = (state: FieldAnswer['state'], more: Partial<FieldAnswer> = {}): FieldAnswer => ({
  state, code: null, reason: null, ended_by: null, needs_seconds: null, elapsed_s: 1, progress: 0.2, limit_s: 600, project_limit_s: 600, ahead: null,
  options: {}, summary: null, data_id: null, ...more,
})
/** The hook on a result in Lab, with these calls of the api. */
async function open(api: object) {
  const result: FieldResult = { id: 'one', label: 'one', revision: 'r1', bench: null, axis: { unit: 's', from: 0, to: 1 } }
  const layout = { fieldDisplay: {}, setFieldDisplay: () => {}, flipped: false } as unknown as Parameters<typeof useFieldView>[0]['layout']
  const options = {
    api: { labTraces: async () => ({ traces: [], moments: [] }), ...api } as unknown as ReturnType<typeof createApi>,
    name: 'board', storageKey: 'key', revision: 'r1', tab: 'Lab', canRun: true, selectedNet: '', layout, onError: () => {},
  }
  const views: FieldView[] = []
  await draw(() => { views.push(useFieldView(options)) })
  views.at(-1)!.selectResult(result)
  await someTasks()
  return views
}

it('keeps a board pick while Lab reports no result and drops it when the revision changes', async () => {
  const labFields = vi.fn(async () => answerOf('none', { code: 'STOPPED' }))
  const layout = { fieldDisplay: {}, setFieldDisplay: () => {}, flipped: false } as unknown as Parameters<typeof useFieldView>[0]['layout']
  const options = {
    api: { labResults: async () => [], labFields, labTraces: async () => ({ traces: [], moments: [] }) } as unknown as ReturnType<typeof createApi>,
    name: 'board', storageKey: 'key', revision: 'r1', tab: 'PCB', canRun: false, selectedNet: '', layout, onError: () => {},
  }
  let view!: FieldView
  const render = () => draw(() => { view = useFieldView(options) })
  await render()
  view.pickRun({ id: 'picked', revision: 'r1', created: '', settings: null, checks: { pass: 0, fail: 0, unknown: 0 } })
  await someTasks()
  view.selectResult(null)
  await someTasks()
  expect(view.result?.id).toBe('picked')
  options.revision = 'r2'
  await render()
  options.revision = 'r1'
  await render()
  expect(view.pickedRun).toBeNull()
})

describe('picking a run across views', () => {
  const picked = { id: 'picked', revision: 'r1', created: '', settings: null, checks: { pass: 0, fail: 0, unknown: 0 } }
  const result: FieldResult = { id: 'lab', label: 'lab', revision: 'r1', bench: null, axis: null }
  function fixture(canRun = false) {
    const labFieldsRun = vi.fn(async () => answerOf('calculating'))
    const labFields = vi.fn(async () => answerOf('none', { code: 'NOT_CALCULATED' }))
    const labResults = vi.fn(async () => [] as { id: string; revision: string; created: string; settings: null; checks: typeof picked.checks; fields: FieldRunState }[])
    const options = {
      api: { labResults, labFields, labFieldsRun, labTraces: async () => ({ traces: [], moments: [] }) } as unknown as ReturnType<typeof createApi>,
      name: 'board', storageKey: 'key', revision: 'r1', tab: 'PCB', canRun, selectedNet: '',
      layout: { fieldDisplay: {}, setFieldDisplay: () => {}, flipped: false } as unknown as Parameters<typeof useFieldView>[0]['layout'], onError: () => {},
    }
    let view!: FieldView
    let draws = 0
    const Reader = () => { view = useFieldView(options); draws++; return null }
    const render = async () => { root.render(createElement(Reader)); await someTasks() }
    return { options, labFields, labFieldsRun, labResults, render, view: () => view, draws: () => draws }
  }

  it.each([true, false])('starts missing fields only when allowed: %s', async canRun => {
    const test = fixture(canRun)
    await test.render()
    test.view().pickRun(picked)
    await someTasks()
    expect(test.view().result?.id).toBe('picked')
    expect(test.labFieldsRun).toHaveBeenCalledTimes(canRun ? 1 : 0)
  })

  it('drops a pick across project changes and does not draw for an empty pick', async () => {
    const test = fixture()
    await test.render()
    const before = test.draws()
    test.view().pickRun(null)
    await someTasks()
    expect(test.draws()).toBe(before)
    test.view().pickRun(picked)
    await someTasks()
    test.options.name = 'other'
    await test.render()
    test.options.name = 'board'
    await test.render()
    expect(test.view().pickedRun).toBeNull()
  })

  it('drops a pick across revision changes', async () => {
    const test = fixture()
    await test.render()
    test.view().pickRun(picked)
    await someTasks()
    test.options.revision = 'r2'
    await test.render()
    test.options.revision = 'r1'
    await test.render()
    expect(test.view().pickedRun).toBeNull()
  })

  it('knows the checks of the run on display, also of one of another revision', async () => {
    const test = fixture()
    const checks = { pass: 3, fail: 1, unknown: 0 }
    test.labResults.mockResolvedValue([{ ...picked, id: 'old', revision: 'r0', checks, fields: 'ready' }])
    await test.render()
    test.view().selectResult({ ...result, id: 'old', revision: 'r0' })
    await someTasks()
    expect(test.view().runs).toEqual([])
    expect(test.view().shownRun).toMatchObject({ id: 'old', checks })
    test.view().selectResult(null)
    await someTasks()
    expect(test.view().shownRun).toBeNull()
  })

  it('uses the whole list to know that an older Lab result lacks fields', async () => {
    const test = fixture()
    test.labFields.mockResolvedValue(answerOf('calculating'))
    test.labResults.mockResolvedValue([
      { ...picked, id: 'ready', fields: 'ready' },
      { ...picked, id: 'old', revision: 'r0', fields: 'none' },
    ])
    await test.render()
    test.view().selectResult({ ...result, id: 'old', revision: 'r0' })
    await someTasks()
    expect(test.view().result?.id).toBe('ready')
  })

  it('keeps a pick while Lab loads, then follows Lab after the pick ends', async () => {
    const test = fixture()
    await test.render()
    test.view().pickRun(picked)
    await someTasks()
    test.options.tab = 'Lab'
    await test.render()
    test.view().selectResult(null)
    await someTasks()
    expect(test.view().result?.id).toBe('picked')
    test.view().selectResult(result)
    await someTasks()
    test.view().pickRun(null)
    await someTasks()
    expect(test.view().result?.id).toBe('lab')
  })

  it('refreshes only the list, preserves its identity, and stops off the board or while hidden', async () => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    vi.useFakeTimers()
    const fakeTimeout = globalThis.setTimeout
    vi.spyOn(globalThis, 'setTimeout').mockImplementation(((callback: () => void, ms?: number) =>
      fakeTimeout(callback, ms === 10_000 ? 60 : ms)) as typeof setTimeout)
    const documentState = { ...page, hidden: true }
    vi.stubGlobal('document', documentState)
    const test = fixture()
    const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    const render = () => act(async () => {
      const rendering = test.render()
      await vi.advanceTimersByTimeAsync(40)
      await rendering
    })
    await render()
    expect(test.labResults).toHaveBeenCalledTimes(1)
    await advance(150)
    expect(test.labResults).toHaveBeenCalledTimes(1)
    documentState.hidden = false
    await advance(100)
    const before = test.view().runs
    await advance(100)
    expect(test.view().runs).toBe(before)
    test.labResults.mockResolvedValue([{ ...picked, id: 'new', fields: 'ready' }])
    await advance(100)
    expect(test.view().runs.map(run => run.id)).toEqual(['new'])
    expect(test.view().result).toBeNull()
    test.options.tab = 'Lab'
    await render()
    const calls = test.labResults.mock.calls.length
    await advance(150)
    expect(test.labResults).toHaveBeenCalledTimes(calls)
  })
})

it('asks for the impedance of the fields on display while others are calculated, also after a reload', async () => {
  const earlier = { data_id: 'data 1', options: { detail: 'standard' }, summary: testSummary, limit_s: 600 } as const
  const api = {
    labFields: async () => answerOf('calculating', { options: { detail: 'fine' }, earlier }), labFieldsData: () => new Promise(() => {}),
    labImpedance: vi.fn(async () => impedance), labImpedanceRun: vi.fn(async () => impedance),
  }
  const view = (await open(api)).at(-1)!
  expect(view).toMatchObject({ state: 'calculating', options: { detail: 'fine' }, shown: { id: 'data 1', options: { detail: 'standard' }, isEarlier: true } })
  expect(view.clock.get().value).toBeCloseTo(0.55e-6, 12)
  await view.impedance('V5')
  expect(api.labImpedance).toHaveBeenCalledExactlyOnceWith('board', 'one', 'V5', 'data 1')
  await view.impedanceRun('V5')
  expect(api.labImpedanceRun).toHaveBeenCalledExactlyOnceWith('board', 'one', 'V5', 'data 1')
})

it('keeps an impedance to the fields it was asked for when others arrive meanwhile', async () => {
  const stackOf = (temperature_c: number) => ({ ...testSummary, stack: { ...testSummary.stack, temperature_c } })
  const segment = { net: 'V5', layer: 'F.Cu', from_mm: [0, 0], to_mm: [1, 0], width_mm: 0.3, ohm: 50, source: 'kisi', uncertainty_pct: 2 } as const
  const [before, after] = [answerOf('ready', { data_id: 'data 1', summary: stackOf(20) }), answerOf('ready', { data_id: 'data 2', summary: stackOf(85) })]
  const answers: ((answer: ImpedanceAnswer) => void)[] = []
  const labImpedance = vi.fn((..._: unknown[]) => new Promise<ImpedanceAnswer>(done => { answers.push(done) }))
  const views = await open({ labFields: async () => before, labFieldsData: async () => file.slice(0), labFieldsRun: async () => after, labImpedance })
  const drawnBefore = views.at(-1)!
  const asked = [drawnBefore.impedance('V5')]
  drawnBefore.calculate({ detail: 'fine' })
  await vi.waitFor(() => expect(views.at(-1)!.shown?.id).toBe('data 2'), 5000)
  asked.push(drawnBefore.impedance('V5'), views.at(-1)!.impedance('V5'))
  expect(labImpedance.mock.calls.map(call => call[3])).toEqual(['data 1', 'data 1', 'data 2'])
  const precise = (ohm: number) => ({ ...impedance, precise: true, segments: [{ ...segment, ohm }] }) as unknown as ImpedanceAnswer
  answers[2](precise(60))
  await someTasks()
  answers[0](precise(50))
  answers[1](precise(50))
  await Promise.all(asked)
  await someTasks()
  expect(views.at(-1)!.kisiNets).toEqual({ V5: 'precise' })
  expect(views.at(-1)!.shown!.data!.header.impedance.filter(piece => piece.net === 'V5').map(piece => piece.ohm)).toEqual([60])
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

it.each<[string, (field: FieldView) => unknown]>([
  ['the waveform behind the time', useFirstChannel], ['the value at the point', field => useRecordHere(field, 'b:1,2,0.5')],
])('never draws %s from the fields before, also when the new ones have none there', async (_, use) => {
  const [before, after] = ['data 1', 'data 2'].map(id => testShown({ id, data: { axis: Float64Array.of(0, 1) } as FieldData }))
  const wave = { x: Float64Array.of(0, 1), values: Float32Array.of(1, 2), imaginary: null }
  const trace = vi.fn().mockResolvedValueOnce(wave).mockRejectedValue(new Error('No value here.'))
  const channels: FieldView['channels'] = [{ number: 1, trace: 'b:1,2,0.5', label: 'B', unit: 'T', shown: true }]
  const drawn: [string | null, unknown][] = []
  const Reader = ({ shown }: { shown: typeof before }) => { drawn.push([shown.id, use({ ...testView(), channels, trace, shown })]); return null }
  root.render(createElement(Reader, { shown: before }))
  await someTasks()
  expect(drawn.at(-1)).toMatchObject(['data 1', { values: wave.values }])
  root.render(createElement(Reader, { shown: after }))
  await someTasks()
  expect(trace).toHaveBeenCalledTimes(2)
  expect(drawn.filter(([id, shown]) => id === 'data 2' && shown)).toEqual([])
})

describe('the picture of new fields', () => {
  const drop: ShownPicture = { quantity: 'voltage-drop', place: null, sliceMm: 0.5, scale: 'auto', peak: false, selectedNet: 'V5' }
  const requestOf = ({ quantity, sliceMm, scale, selectedNet }: ShownPicture) => ({ quantity, net: selectedNet || null, heightMm: sliceMm, scale })

  it('is ready with its peak before the fields are shown', async () => {
    const ready = (id: string) => answerOf('ready', { data_id: id })
    const views = await open({ labFields: async () => ready('data 1'), labFieldsData: async () => file.slice(0), labFieldsRun: async () => ready('data 2') })
    views.at(-1)!.setPeak(true)
    await someTasks()
    let isReady: boolean | undefined
    const { calculate } = views.at(-1)!
    calculate({ detail: 'fine' })
    await vi.waitFor(() => {
      const { shown } = views.at(-1)!
      expect(shown?.id).toBe('data 2')
      isReady = isPeakReady(fieldPicture(shown!.data!, requestOf({ ...drop, selectedNet: '' })))
    }, 5000)
    expect(isReady).toBe(true)
  })

  it('is prepared again when the person turns to another one meanwhile', async () => {
    const data = readUnranked()
    const other: ShownPicture = { ...drop, quantity: 'magnetic-field', peak: true }
    expect(needsPreparation(data, requestOf(drop))).toBe(true)
    const looks = [drop, other]
    await prepareShown(data, () => looks.length > 1 ? looks.shift()! : looks[0])
    expect(needsPreparation(data, requestOf(drop))).toBe(false)
    expect(isPeakReady(fieldPicture(data, requestOf(other)))).toBe(true)
  })

  it('is not taken for prepared because the one of the fields before was', async () => {
    const [before, after] = [readUnranked(), readUnranked()]
    const drawn: FieldData[] = [], firstPictures: unknown[] = []
    let seen: FieldData | undefined
    const Reader = ({ data }: { data: FieldData }) => {
      const picture = useFieldPicture({ ...drop, shown: { data } }, 'V5')
      if (seen !== data) firstPictures.push(picture)
      seen = data
      if (picture && drawn.at(-1) !== data) drawn.push(data)
      return null
    }
    for (const data of [before, after]) {
      expect(needsPreparation(data, requestOf(drop))).toBe(true)
      const wasDrawn = drawn.length
      root.render(createElement(Reader, { data }))
      await vi.waitFor(() => expect(drawn.length).toBeGreaterThan(wasDrawn), 5000)
    }
    expect(drawn).toEqual([before, after])
    expect(firstPictures).toEqual([null, null])
  })
})
