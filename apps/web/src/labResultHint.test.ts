import { createElement, type FocusEvent, type PointerEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { hintForPin, type BoardHint } from './boardHint'
import type { FieldAnswer, FieldChannel, FieldRunState, FieldTrace, FieldTraceList } from './fieldApi'
import { testPlace, testShown, testSummary, testView } from './fieldTestView'
import type { LabBench, LabResultSummary } from './lab'
import { writeLabState } from './labPart'
import { createLabResultHintController, useLabResultHints, type LabResultHintController, type LabResultHintOptions } from './labResultHint'
import { createTestPage } from './reactTestPage'
import type { FieldResult } from './useFieldView'

const DELAY_MS = 120
const CLEAR_MS = 80

const row = (id: string, more: Partial<LabResultSummary> = {}): LabResultSummary => ({
  id, revision: 'v1', source: 'page', created: '2026-01-01T00:00:00Z', status: 'simulated', engine: 'engine', axis: 's',
  settings: { bench: 'step' }, checks: { pass: 1, fail: 0, unknown: 0 }, check_status: {}, traces: [], points: 0, waveform_sha256: null, fields: 'ready', ...more,
})
const trace = (id: string, order: FieldTrace['default']): FieldTrace => ({ id, label: id, unit: 'V', net: 'V5', ref: 'J2', pad: '1', report_name: null, default: order, points: 1, complex: false })
const channel = (number: FieldChannel['number'], id: string): FieldChannel => ({ number, trace: id, label: id, unit: 'V', shown: true })
const bench: LabBench = { id: 'step', corners: [], probes: [{ id: 'out', kind: 'voltage', net: 'VOUT' }, { id: 'ground', kind: 'voltage', net: 'RETURN' }] }
const diagnosticBench: LabBench = { id: '7', corners: [], probes: [{ id: 'aux', kind: 'voltage', net: 'VAUX' }] }
const shownResult: FieldResult = { id: 'shown', label: 'shown', revision: 'v1', bench: 'step', axis: null }
const readyAnswer = (dataId: string | null = 'data-b'): FieldAnswer => ({
  state: 'ready', code: null, reason: null, ended_by: null, needs_seconds: null, elapsed_s: 1, progress: 1, limit_s: 600, project_limit_s: 600, ahead: null,
  options: {}, summary: testSummary, data_id: dataId,
})
const traceList: FieldTraceList = { traces: [trace('v:J1.1', 1), trace('v:J2.1', null)], moments: [] }

function setup(more: Partial<LabResultHintOptions> = {}) {
  const api = {
    labFields: vi.fn<LabResultHintOptions['api']['labFields']>(async () => readyAnswer()),
    labTraces: vi.fn<LabResultHintOptions['api']['labTraces']>(async () => traceList),
    labFieldsRun: vi.fn(),
  }
  const field = testView({ result: shownResult })
  let options: LabResultHintOptions = {
    enabled: true, projectName: 'p', revision: 'v1', groundNet: 'RETURN', info: { benches: [bench], diagnostic_suite: { digest: null, benches: [diagnosticBench], requirements: {} } },
    field, api, storageKey: 'key', ...more,
  }
  const controller = createLabResultHintController(() => options)
  const { hint } = options.field
  return {
    api, controller, hint,
    update: (next: Partial<LabResultHintOptions>) => { options = { ...options, ...next }; controller.update(options) },
    /** The view of another moment, with the same store of hints. */
    view: (change: Parameters<typeof testView>[0]) => testView({ result: shownResult, hint, ...change }),
    resultHint: () => resultOf(hint.get()),
  }
}

function resultOf(hint: BoardHint | null) {
  if (hint?.kind !== 'result') throw new Error(`Expected the hint of a result, not ${hint?.kind ?? 'nothing'}.`)
  return hint
}

/** The button of one row, as the pointer and the keyboard meet it. */
function rowButton(controller: LabResultHintController, result: LabResultSummary, isFocusVisible = true) {
  const currentTarget = { matches: () => isFocusVisible }
  const pointer = (pointerType: string) => ({ currentTarget, pointerType }) as unknown as PointerEvent<HTMLElement>
  const focus = { currentTarget } as unknown as FocusEvent<HTMLElement>
  const handlers = (now = result) => controller.rowHintProps(now)
  return {
    enter: (now?: LabResultSummary, pointerType = 'mouse') => handlers(now).onPointerEnter(pointer(pointerType)),
    leave: (pointerType = 'mouse') => handlers().onPointerLeave(pointer(pointerType)),
    cancel: () => handlers().onPointerCancel(pointer('mouse')),
    focus: () => handlers().onFocus(focus),
    blur: () => handlers().onBlur(focus),
  }
}

/** A request that the test answers itself, whatever becomes of its signal. */
function heldRequest<Answer>() {
  let answer!: (value: Answer) => void
  const promise = new Promise<Answer>(resolve => { answer = resolve })
  return { promise, answer }
}

const afterDelay = () => vi.advanceTimersByTimeAsync(DELAY_MS)
const declaredNets = (hint: BoardHint | null) => resultOf(hint).declared.map(({ name }) => name)

beforeEach(() => {
  vi.useFakeTimers()
  const items = new Map<string, string>()
  vi.stubGlobal('localStorage', { getItem: (key: string) => items.get(key) ?? null, setItem: (key: string, value: string) => { items.set(key, value) } })
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

describe('the selected row', () => {
  it('marks the channels and the place of the view at once', () => {
    const places = [testPlace(), testPlace({ id: 'chosen', net: 'V3' })]
    const { api, controller, resultHint } = setup({ field: testView({ result: shownResult, summary: { ...testSummary, places }, channels: [channel(2, 'v:J2.1')], place: 'chosen' }) })
    rowButton(controller, row('shown')).enter()
    expect(resultHint()).toMatchObject({ resultId: 'shown', scope: [{ key: 'pad:J2.1', channels: [2] }], place: { id: 'chosen' } })
    expect(resultHint().connections.map(({ id }) => id)).toEqual(['source:supply', 'load:device'])
    expect(api.labFields).not.toHaveBeenCalled()
    expect(api.labTraces).not.toHaveBeenCalled()
  })
  it('takes the header of the data before the summary', () => {
    const header = { connections: [], places: [testPlace({ id: 'of-data' })] }
    const shown = testShown({ data: { header } as unknown as NonNullable<ReturnType<typeof testShown>['data']> })
    const { controller, resultHint } = setup({ field: testView({ result: shownResult, shown, place: 'of-data' }) })
    rowButton(controller, row('shown')).enter()
    expect(resultHint()).toMatchObject({ connections: [], place: { id: 'of-data' } })
  })
  it('marks what its bench names while it has no fields', () => {
    const { api, controller, hint } = setup({ field: testView({ result: shownResult, shown: null }) })
    rowButton(controller, row('shown')).enter()
    expect(declaredNets(hint.get())).toEqual(['VOUT'])
    expect(api.labFields).not.toHaveBeenCalled()
  })
})

describe('another row with fields', () => {
  it('waits, reads the fields and remembers them', async () => {
    const { api, controller, hint, resultHint } = setup()
    const button = rowButton(controller, row('b'))
    button.enter()
    expect(hint.get()).toBeNull()
    await vi.advanceTimersByTimeAsync(DELAY_MS - 1)
    expect(api.labFields).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(api.labFields).toHaveBeenCalledExactlyOnceWith('p', 'b', expect.any(AbortSignal))
    expect(api.labTraces).toHaveBeenCalledExactlyOnceWith('p', 'b', 'data-b', expect.any(AbortSignal))
    expect(resultHint()).toMatchObject({ resultId: 'b', scope: [{ key: 'pad:J1.1', channels: [1] }], place: { id: 'drop-1' } })
    button.leave()
    await vi.advanceTimersByTimeAsync(CLEAR_MS)
    expect(hint.get()).toBeNull()
    button.enter()
    expect(resultHint().resultId).toBe('b')
    await afterDelay()
    expect(api.labFields).toHaveBeenCalledTimes(1)
    expect(api.labTraces).toHaveBeenCalledTimes(1)
    expect(api.labFieldsRun).not.toHaveBeenCalled()
  })
  it('uses the saved channels of its bench as they are now', async () => {
    writeLabState('key', { channels: { step: [channel(3, 'v:J2.1')], other: [channel(4, 'v:J1.1')] } })
    const { controller, resultHint } = setup()
    const button = rowButton(controller, row('b'))
    button.enter()
    await afterDelay()
    expect(resultHint().scope).toMatchObject([{ key: 'pad:J2.1', channels: [3] }])
    writeLabState('key', { channels: { step: [channel(2, 'v:J1.1')] } })
    button.enter()
    expect(resultHint().scope).toMatchObject([{ key: 'pad:J1.1', channels: [2] }])
  })
  it('takes the hint of an earlier row away while it loads', () => {
    const { controller, hint } = setup()
    rowButton(controller, row('a', { fields: 'none' })).focus()
    expect(hint.get()).not.toBeNull()
    rowButton(controller, row('b')).enter()
    expect(hint.get()).toBeNull()
  })
  it('keeps the hint of another part of the page while it loads', async () => {
    const { api, controller, hint, resultHint } = setup()
    const late = heldRequest<FieldTraceList>()
    api.labTraces.mockReturnValueOnce(late.promise)
    const other = hintForPin(['U1', '1'])
    hint.set(other)
    rowButton(controller, row('b')).enter()
    expect(hint.get()).toBe(other)
    await afterDelay()
    expect(api.labTraces).toHaveBeenCalledTimes(1)
    expect(hint.get()).toBe(other)
    late.answer(traceList)
    await vi.advanceTimersByTimeAsync(0)
    expect(resultHint().resultId).toBe('b')
  })
  it('loads nothing for a row that is left within the delay', async () => {
    const { api, controller, hint } = setup()
    const button = rowButton(controller, row('b'))
    button.enter()
    button.leave()
    await afterDelay()
    expect(api.labFields).not.toHaveBeenCalled()
    expect(hint.get()).toBeNull()
  })
  it('loads only the last one of two rows entered quickly', async () => {
    const { api, controller, resultHint } = setup()
    rowButton(controller, row('a')).enter()
    rowButton(controller, row('b')).enter()
    await afterDelay()
    expect(api.labFields.mock.calls.map(([, id]) => id)).toEqual(['b'])
    expect(resultHint().resultId).toBe('b')
  })
  it('aborts the request of an earlier row and never shows its late answer', async () => {
    const { api, controller, resultHint } = setup()
    const late = heldRequest<FieldTraceList>()
    api.labTraces.mockReturnValueOnce(late.promise)
    rowButton(controller, row('a')).enter()
    await afterDelay()
    const signal = api.labFields.mock.calls[0][2]!
    expect(signal.aborted).toBe(false)
    rowButton(controller, row('b')).enter()
    expect(signal.aborted).toBe(true)
    await afterDelay()
    late.answer(traceList)
    await vi.advanceTimersByTimeAsync(0)
    expect(resultHint().resultId).toBe('b')
  })
  it('asks for no traces once the row was left', async () => {
    const { api, controller, hint } = setup()
    const late = heldRequest<FieldAnswer>()
    api.labFields.mockReturnValueOnce(late.promise)
    const button = rowButton(controller, row('b'))
    button.enter()
    await afterDelay()
    button.leave()
    late.answer(readyAnswer())
    await vi.advanceTimersByTimeAsync(CLEAR_MS)
    expect(api.labTraces).not.toHaveBeenCalled()
    expect(hint.get()).toBeNull()
  })
  it('shows nothing if a board of another revision came while it loaded', async () => {
    const { api, controller, hint, update, view } = setup()
    const late = heldRequest<FieldTraceList>()
    api.labTraces.mockReturnValueOnce(late.promise)
    rowButton(controller, row('b')).enter()
    await afterDelay()
    update({ field: view({ result: { ...shownResult, revision: 'v0' } }) })
    late.answer(traceList)
    await vi.advanceTimersByTimeAsync(0)
    expect(hint.get()).toBeNull()
  })

  async function loadedRow() {
    const parts = setup()
    const button = rowButton(parts.controller, row('b'))
    button.enter()
    await afterDelay()
    button.leave()
    await vi.advanceTimersByTimeAsync(CLEAR_MS)
    expect(parts.api.labFields).toHaveBeenCalledTimes(1)
    return { ...parts, button }
  }
  it('reads the fields again after they were calculated again, also if nobody hovered meanwhile', async () => {
    const { api, button, hint, update } = await loadedRow()
    update({ results: [row('b', { fields: 'calculating' })] })
    update({ results: [row('b')] })
    button.enter()
    expect(hint.get()).toBeNull()
    await afterDelay()
    expect(api.labFields).toHaveBeenCalledTimes(2)
  })
  it('reads the fields again once the view has shown other data of the result', async () => {
    const { api, button, update, view } = await loadedRow()
    const showing = (id: string) => view({ result: { ...shownResult, id: 'b' }, shown: testShown({ id }) })
    update({ field: showing('data-b'), results: [row('b')] })
    update({ field: view({}) })
    button.enter()
    await afterDelay()
    expect(api.labFields).toHaveBeenCalledTimes(1)
    update({ field: showing('data-new') })
    update({ field: view({}) })
    button.enter()
    await afterDelay()
    expect(api.labFields).toHaveBeenCalledTimes(2)
  })

  it.each<[string, () => Promise<FieldAnswer>]>([
    ['fails', async () => { throw new Error('404') }],
    ['names no data', async () => readyAnswer(null)],
    ['has no summary', async () => ({ ...readyAnswer(), summary: null })],
    ['is not ready any more', async () => ({ ...readyAnswer(), state: 'calculating' })],
  ])('marks what the bench names if the answer %s', async (_case, answer) => {
    const { api, controller, hint } = setup()
    api.labFields.mockImplementation(answer)
    rowButton(controller, row('b')).enter()
    await afterDelay()
    expect(declaredNets(hint.get())).toEqual(['VOUT'])
    expect(api.labTraces).not.toHaveBeenCalled()
  })
  it('marks what the bench names if the traces fail, and tries again the next time', async () => {
    const { api, controller, hint, resultHint } = setup()
    api.labTraces.mockRejectedValueOnce(new Error('409'))
    const button = rowButton(controller, row('b'))
    button.enter()
    await afterDelay()
    expect(declaredNets(hint.get())).toEqual(['VOUT'])
    button.enter()
    await afterDelay()
    expect(resultHint().scope).toHaveLength(1)
  })
})

describe('a row without fields', () => {
  it.each<FieldRunState | undefined>(['none', 'waiting', 'failed', undefined])('marks what the bench names without a request (%s)', async fields => {
    const { api, controller, hint } = setup()
    rowButton(controller, row('b', { fields })).enter()
    expect(declaredNets(hint.get())).toEqual(['VOUT'])
    await afterDelay()
    expect(api.labFields).not.toHaveBeenCalled()
  })
  it('finds a diagnostic bench, also by a number', () => {
    const { controller, hint } = setup()
    rowButton(controller, row('b', { fields: 'none', settings: { bench: 7 } })).enter()
    expect(declaredNets(hint.get())).toEqual(['VAUX'])
  })
  it('replaces an earlier hint by nothing if the bench is unknown', () => {
    const { controller, hint } = setup({ info: null })
    hint.set(hintForPin(['U1', '1']))
    rowButton(controller, row('b', { fields: 'none', settings: null })).enter()
    expect(hint.get()).toBeNull()
  })
})

describe('rows that have no hint', () => {
  it.each<[string, Partial<LabResultSummary>, Partial<LabResultHintOptions>]>([
    ['an older revision', { revision: 'v0' }, {}],
    ['a run that is unavailable', { status: 'unavailable' }, {}],
    ['a run that is not stored yet', { id: '' }, {}],
    ['a board of an older revision', {}, { field: testView({ result: { ...shownResult, revision: 'v0' } }) }],
    ['a built-in circuit', {}, { enabled: false }],
  ])('has none for %s', async (_case, more, options) => {
    for (const fields of ['ready', 'none'] as const) {
      const { api, controller, hint } = setup(options)
      const other = hintForPin(['U1', '1'])
      hint.set(other)
      const button = rowButton(controller, row('b', { ...more, fields }))
      button.enter()
      button.focus()
      await afterDelay()
      expect(hint.get()).toBe(other)
      expect(api.labFields).not.toHaveBeenCalled()
    }
  })
  it('takes the hint of an earlier row away', () => {
    const { controller, hint } = setup()
    rowButton(controller, row('a', { fields: 'none' })).focus()
    expect(hint.get()).not.toBeNull()
    rowButton(controller, row('b', { status: 'unavailable' })).enter()
    expect(hint.get()).toBeNull()
  })
  it('ignores a finger', async () => {
    const { api, controller, hint } = setup()
    for (const fields of ['ready', 'none'] as const) rowButton(controller, row('b', { fields })).enter(undefined, 'touch')
    await afterDelay()
    expect(hint.get()).toBeNull()
    expect(api.labFields).not.toHaveBeenCalled()
  })
  it('works without a shown result', () => {
    const { controller, hint } = setup({ field: testView({ result: null, shown: null }) })
    rowButton(controller, row('b', { fields: 'none' })).enter()
    expect(hint.get()).not.toBeNull()
  })
})

describe('pointer and focus', () => {
  const uncalculated = (id: string) => row(id, { fields: 'none' })

  it('follows only a visible focus', () => {
    const { controller, hint, resultHint } = setup()
    rowButton(controller, uncalculated('a'), false).focus()
    expect(hint.get()).toBeNull()
    rowButton(controller, uncalculated('a')).focus()
    expect(resultHint().resultId).toBe('a')
  })
  it('keeps the hint for a moment after leave and blur', async () => {
    const { controller, hint } = setup()
    const button = rowButton(controller, uncalculated('a'))
    for (const [begin, end] of [[() => button.enter(), () => button.leave()], [button.focus, button.blur]]) {
      begin()
      end()
      await vi.advanceTimersByTimeAsync(CLEAR_MS - 1)
      expect(hint.get()).not.toBeNull()
      await vi.advanceTimersByTimeAsync(1)
      expect(hint.get()).toBeNull()
    }
  })
  it('clears at once when the pointer is cancelled', () => {
    const { controller, hint } = setup()
    const button = rowButton(controller, uncalculated('a'))
    button.enter()
    button.cancel()
    expect(hint.get()).toBeNull()
  })
  it('stops loading when the pointer is cancelled', async () => {
    const { api, controller } = setup()
    const button = rowButton(controller, row('b'))
    button.enter()
    button.cancel()
    await afterDelay()
    expect(api.labFields).not.toHaveBeenCalled()
  })
  it('keeps the hint of a hovered row when another one loses the focus', async () => {
    const { controller, resultHint } = setup()
    const focused = rowButton(controller, uncalculated('a'))
    focused.focus()
    rowButton(controller, uncalculated('b')).enter()
    focused.blur()
    await vi.advanceTimersByTimeAsync(CLEAR_MS)
    expect(resultHint().resultId).toBe('b')
  })
  it('goes on loading a hovered row when another one loses the focus', async () => {
    const { controller, resultHint } = setup()
    const focused = rowButton(controller, uncalculated('a'))
    focused.focus()
    rowButton(controller, row('b')).enter()
    focused.blur()
    await afterDelay()
    expect(resultHint().resultId).toBe('b')
  })
  it('still clears a row that was left when another one then loses the focus', async () => {
    const { controller, hint } = setup()
    const focused = rowButton(controller, uncalculated('a')), hovered = rowButton(controller, uncalculated('b'))
    focused.focus()
    hovered.enter()
    hovered.leave()
    focused.blur()
    await vi.advanceTimersByTimeAsync(CLEAR_MS)
    expect(hint.get()).toBeNull()
  })
})

describe('choosing a result', () => {
  it('clears the hint before another result is shown', () => {
    const { controller, hint } = setup()
    rowButton(controller, row('b', { fields: 'none' })).enter()
    controller.cancelForSelection('b')
    expect(hint.get()).toBeNull()
  })
  it('stops the delay and the request', async () => {
    const { api, controller, hint } = setup()
    const button = rowButton(controller, row('b'))
    button.enter()
    controller.cancelForSelection('b')
    await afterDelay()
    expect(api.labFields).not.toHaveBeenCalled()
    api.labTraces.mockReturnValueOnce(new Promise(() => {}))
    button.enter()
    await afterDelay()
    controller.cancelForSelection('b')
    expect(api.labFields.mock.calls[0][2]!.aborted).toBe(true)
    expect(hint.get()).toBeNull()
  })
  it('keeps the hint when the shown result is chosen again', () => {
    const { controller, resultHint } = setup()
    rowButton(controller, row('shown')).enter()
    controller.cancelForSelection('shown')
    expect(resultHint().resultId).toBe('shown')
  })
})

describe('a changed list', () => {
  it('stops the delay of a row that is gone', async () => {
    const { api, controller, update } = setup({ results: [row('a'), row('b')] })
    rowButton(controller, row('b')).enter()
    update({ results: [row('a')] })
    await afterDelay()
    expect(api.labFields).not.toHaveBeenCalled()
  })
  it('aborts the request of a row that is gone and never shows its late answer', async () => {
    const { api, controller, hint, update } = setup({ results: [row('a'), row('b')] })
    const late = heldRequest<FieldTraceList>()
    api.labTraces.mockReturnValueOnce(late.promise)
    rowButton(controller, row('b')).enter()
    await afterDelay()
    update({ results: [row('a')] })
    expect(api.labFields.mock.calls[0][2]!.aborted).toBe(true)
    late.answer(traceList)
    await vi.advanceTimersByTimeAsync(0)
    expect(hint.get()).toBeNull()
  })
  it('clears the hint of a row once it is gone, but not one of another part of the page', () => {
    const [a, b] = [row('a', { fields: 'none' }), row('b', { fields: 'none' })]
    const { controller, hint, resultHint, update } = setup({ results: [a, b] })
    const button = rowButton(controller, b)
    button.enter()
    update({ results: [b] })
    expect(resultHint().resultId).toBe('b')
    update({ results: [a] })
    expect(hint.get()).toBeNull()
    update({ results: [a, b] })
    button.enter()
    const other = hintForPin(['U1', '1'])
    hint.set(other)
    update({ results: [a] })
    expect(hint.get()).toBe(other)
  })
  it('forgets the fields of a row that is gone', async () => {
    const { api, controller, update } = setup({ results: [row('b')] })
    const button = rowButton(controller, row('b'))
    button.enter()
    await afterDelay()
    update({ results: [] })
    update({ results: [row('b')] })
    button.enter()
    await afterDelay()
    expect(api.labFields).toHaveBeenCalledTimes(2)
  })
})

it('reads the options of the latest render when an event comes before their update', () => {
  const field = testView({ result: null, shown: null })
  let latest: LabResultHintOptions = { enabled: false, projectName: 'p', revision: 'v1', info: { benches: [bench] }, field, api: { labFields: vi.fn(), labTraces: vi.fn() }, storageKey: 'key' }
  const controller = createLabResultHintController(() => latest)
  latest = { ...latest, enabled: true }
  rowButton(controller, row('b', { fields: 'none' })).enter()
  expect(resultOf(field.hint.get()).resultId).toBe('b')
})

describe('dispose', () => {
  it('stops the delay and the request', async () => {
    const { api, controller, hint } = setup()
    const button = rowButton(controller, row('b'))
    button.enter()
    controller.dispose()
    await afterDelay()
    expect(api.labFields).not.toHaveBeenCalled()
    const late = heldRequest<FieldTraceList>()
    api.labTraces.mockReturnValueOnce(late.promise)
    button.enter()
    await afterDelay()
    controller.dispose()
    expect(api.labFields.mock.calls[0][2]!.aborted).toBe(true)
    late.answer(traceList)
    await vi.advanceTimersByTimeAsync(0)
    expect(hint.get()).toBeNull()
  })
  it('clears its own hint, but not one of another part of the page', () => {
    const { controller, hint } = setup()
    rowButton(controller, row('b', { fields: 'none' })).enter()
    controller.dispose()
    expect(hint.get()).toBeNull()
    rowButton(controller, row('b', { fields: 'none' })).enter()
    const other = hintForPin(['U1', '1'])
    hint.set(other)
    controller.dispose()
    expect(hint.get()).toBe(other)
  })
})

describe('useLabResultHints', () => {
  async function hoverPastDelay(button: ReturnType<typeof rowButton>) {
    vi.useFakeTimers()
    button.enter()
    await afterDelay()
    vi.useRealTimers()
  }
  it('keeps one controller, forgets what belongs to another revision and stops when it goes', async () => {
    vi.useRealTimers()
    const { globals, place, someTasks } = createTestPage()
    for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
    const field = testView({ result: null, shown: null })
    const labFields = vi.fn(async () => readyAnswer())
    const options: LabResultHintOptions = { enabled: true, projectName: 'p', revision: 'v1', info: { benches: [bench] }, field, api: { labFields, labTraces: async () => traceList }, storageKey: 'key', results: [row('b')] }
    const drawn: LabResultHintController[] = []
    const Reader = ({ now }: { now: LabResultHintOptions }) => { drawn.push(useLabResultHints(now)); return null }
    const root = createRoot(place as unknown as Element)
    const show = async (now: LabResultHintOptions) => { root.render(createElement(Reader, { now })); await someTasks() }
    await show({ ...options, enabled: false })
    await show(options)
    expect(new Set(drawn).size).toBe(1)
    const button = rowButton(drawn[0], row('b'))
    await hoverPastDelay(button)
    expect(resultOf(field.hint.get()).resultId).toBe('b')
    await show({ ...options, revision: 'v2' })
    expect(field.hint.get()).toBeNull()
    await show(options)
    await hoverPastDelay(button)
    expect(labFields).toHaveBeenCalledTimes(2)
    await show({ ...options, results: [] })
    expect(field.hint.get()).toBeNull()
    await show(options)
    await hoverPastDelay(button)
    expect(field.hint.get()).not.toBeNull()
    root.unmount()
    await someTasks()
    expect(field.hint.get()).toBeNull()
  })
})
