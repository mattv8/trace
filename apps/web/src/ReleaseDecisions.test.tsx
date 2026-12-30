import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import { createRoot, type Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { ReleaseDecisions, useReleaseDecisions } from './ReleaseDecisions'
import type { ReleaseDecisionsState } from './ReleaseDecisions'
import type { createApi } from './api'
import type { Project, ReleaseDecisionsView } from './types'
import { createTestPage, FakeNode } from './reactTestPage'

test('connects active visuals to decision buttons but not history', () => {
  const state = {
    data: { revision: 'r1', fingerprint: 'fp', items: [
      { id: 'sim', kind: 'simulation', title: 'Warning', detail: 'Detail', decision: null },
      { id: 'other', kind: 'simulation', title: 'Other', detail: 'Detail', decision: null },
    ], history: [{ id: 'd1', item_id: 'sim', kind: 'risk', reason: 'Known', author: { kind: 'person' }, created: '2026-01-01', revision: 'r1' }],
    visuals: { sim: { type: 'parameter_range', ref: 'U1', part_label: 'Part', parameter: 'voltage', unit: 'V', basis: 'fact', low: 0, high: 1, typical: null, points: [] } } },
    error: '', loading: false, saving: false, reload: vi.fn(), record: vi.fn(), withdraw: vi.fn(),
  } as ReleaseDecisionsState
  const result = renderToStaticMarkup(<ReleaseDecisions state={state} readOnly={false} onChanged={() => {}} />)
  expect(result.match(/data-has-visual="true"/g)).toHaveLength(1)
  expect(result).toMatch(/aria-describedby="[^"]+ [^"]+-visual"/)
  expect(result.slice(result.indexOf('id="release-decision-history"'))).not.toContain('data-risk-visual')
  expect(result).not.toContain('·')
})

test('shows original finding and withdrawn history without edit actions for viewers', () => {
  const state = {
    data: {
      revision: 'r1', fingerprint: 'fp',
      items: [{ id: 'fw', kind: 'firmware', title: 'Failed scenario', detail: 'Failure detail', decision: null }],
      history: [{ id: 'd1', item_id: 'fw', kind: 'risk', reason: 'Known risk', author: { kind: 'agent', client: 'Trace agent' }, created: '2026-01-01', revision: 'r1', withdrawn: true }],
    },
    error: '', loading: false, reload: vi.fn(), record: vi.fn(), withdraw: vi.fn(), saving: false,
  } as ReleaseDecisionsState
  const html = renderToStaticMarkup(<ReleaseDecisions state={state} readOnly onChanged={() => {}} />)
  expect(html).toContain('Failed scenario')
  expect(html).toContain('Failure detail')
  expect(html).toContain('Known risk')
  expect(html).toContain('Trace agent')
  expect(html).toContain('Withdrawn')
  expect(html).not.toContain('Override…')
})

test('offers recording only for undecided findings and withdrawal only for active decisions', () => {
  const decision = { id: 'd1', item_id: 'fw', kind: 'risk' as const, reason: 'Known', author: { kind: 'person' as const }, created: '2026-01-01', revision: 'r1' }
  const state = {
    data: { revision: 'r1', fingerprint: 'fp', items: [
      { id: 'fw', kind: 'firmware', title: 'Failure', detail: 'Details', decision },
      { id: 'sim', kind: 'simulation', title: 'Warning', detail: 'Details', decision: null },
    ], history: [decision] },
    error: '', loading: false, reload: vi.fn(), record: vi.fn(), withdraw: vi.fn(), saving: false,
  } as ReleaseDecisionsState
  const html = renderToStaticMarkup(<ReleaseDecisions state={state} readOnly={false} onChanged={() => {}} />)
  expect(html.match(/Decide…/g)).toHaveLength(1)
  expect(html.match(/Withdraw decision/g)).toHaveLength(1)
  expect(html).toContain('Failed firmware qualification')
  expect(html).toContain('Simulation warning')
})

test('shows active attribution and history withdrawal details from the record', () => {
  const decision = {
    id: 'd1', item_id: 'sim', kind: 'risk' as const, reason: 'Observed limitation', author: { kind: 'agent' as const, name: 'Ada', client: 'OpenCode' },
    created: '2026-01-01T00:00:00Z', revision: 'r1', title: 'Previous finding', detail: 'Earlier detail',
    withdrawn: true, withdrawn_by: { kind: 'person' as const, name: 'Lee' }, withdrawn_at: '2026-01-02T00:00:00Z',
  }
  const state = {
    data: { revision: 'r1', fingerprint: 'fp', items: [{ id: 'sim', kind: 'simulation', title: 'Current finding', detail: 'Current detail', decision }], history: [decision] },
    error: '', loading: false, saving: false, reload: vi.fn(), record: vi.fn(), withdraw: vi.fn(),
  } as ReleaseDecisionsState
  const html = renderToStaticMarkup(<ReleaseDecisions state={state} readOnly onChanged={() => {}} />)
  const active = html.slice(html.indexOf('data-release-item='), html.indexOf('id="release-decision-history"'))
  for (const text of ['Ada', 'OpenCode', 'Agent', 'Observed limitation', '2026-01-01T00:00:00Z']) expect(active).toContain(text)
  for (const text of ['Previous finding', 'Earlier detail', 'Lee', '2026-01-02T00:00:00Z']) expect(html).toContain(text)
  expect(html).not.toContain('Withdraw bypass')
})

test('marks only the first unanswered finding primary and identifies package bypasses', () => {
  const bypass = { id: 'd1', item_id: 'sim', kind: 'bypass' as const, reason: 'Known', author: { kind: 'person' as const }, created: '2026-01-01', revision: 'r1', job_id: 'job' }
  const items = [{ id: 'sim', kind: 'simulation' as const, title: 'Warning', detail: 'Details', decision: null }, { id: 'fw', kind: 'firmware' as const, title: 'Failure', detail: 'Details', decision: null }]
  const state = { data: { revision: 'r1', fingerprint: 'fp', items, history: [bypass] }, error: '', loading: false, reload: vi.fn(), record: vi.fn(), withdraw: vi.fn(), saving: false } as ReleaseDecisionsState
  const packageSnapshot = { ...state.data!, items: [{ ...items[0], decision: bypass }, items[1]] }
  const html = renderToStaticMarkup(<ReleaseDecisions state={state} readOnly={false} primary packageSnapshot={packageSnapshot} onChanged={() => {}} />)
  expect(html).toContain('Bypassed for this package')
  expect(html).toContain('Withdraw bypass')
  expect(html.match(/data-variant="primary"/g)).toHaveLength(1)
  expect(html).toContain('aria-describedby=')
  const empty = { ...state, data: { revision: 'r1', fingerprint: 'fp', items: [], history: [] } }
  expect(renderToStaticMarkup(<ReleaseDecisions state={empty} readOnly={false} onChanged={() => {}} />)).toBe('')
})

describe('release decision interactions', () => {
  let page: ReturnType<typeof createTestPage>
  let root: Root
  beforeEach(() => {
    page = createTestPage()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    root = createRoot(page.place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await page.someTasks(); vi.unstubAllGlobals() })

  test('limits decision choices by finding and withdraws a consumed bypass by its id', async () => {
    const withdraw = vi.fn().mockResolvedValue(true)
    const state = {
      data: { revision: 'r1', fingerprint: 'fp', items: [
        { id: 'sim', kind: 'simulation', title: 'Warning', detail: 'Detail', decision: null },
        { id: 'fw', kind: 'firmware', title: 'Failure', detail: 'Detail', decision: null },
      ], history: [{ id: 'consumed', item_id: 'sim', kind: 'bypass', reason: 'Reason', author: { kind: 'agent', name: 'Ada', client: 'Agent client' }, created: '2026-01-01', revision: 'r1', job_id: 'job1' }] },
      error: '', loading: false, saving: false, reload: vi.fn(), record: vi.fn(), withdraw,
    } as ReleaseDecisionsState
    root.render(<ReleaseDecisions state={state} readOnly={false} onChanged={() => {}} />)
    await page.someTasks()
    page.press('Decide…')
    await page.someTasks()
    const radios = page.place.all().filter(node => node.nodeName === 'INPUT' && (node.handlers.type as unknown) === 'radio')
    expect(radios.map(node => node.handlers.value)).toEqual(['bypass', 'risk', 'false_positive'])
    page.press('Cancel')
    await page.someTasks()
    page.press('Override…')
    await page.someTasks()
    expect(page.place.all().filter(node => node.nodeName === 'INPUT' && (node.handlers.type as unknown) === 'radio')).toHaveLength(0)
    const form = page.place.all().find(node => node.nodeName === 'FORM')!
    const textarea = page.place.all().find(node => node.nodeName === 'TEXTAREA')!
    textarea.handlers.onChange({ target: { value: 'firmware reason' } })
    await page.someTasks()
    form.handlers.onSubmit({ preventDefault() {} })
    await page.someTasks()
    expect(state.record).toHaveBeenCalledWith('fw', 'override', 'firmware reason')
    page.press('Cancel')
    await page.someTasks()
    page.press('Withdraw bypass')
    await page.someTasks()
    const cancel = page.place.all().find(node => node.nodeName === 'BUTTON' && node.text === 'Cancel')!
    expect(cancel.handlers.autoFocus).toBe(true)
    const confirmation = page.place.all().find(node => (node.handlers?.['data-withdraw-decision'] as unknown) === 'consumed')!
    const stopPropagation = vi.fn()
    confirmation.handlers.onKeyDown({ key: 'Escape', preventDefault() {}, stopPropagation })
    await page.someTasks()
    expect(stopPropagation).toHaveBeenCalled()
    expect(withdraw).not.toHaveBeenCalled()
    page.press('Withdraw bypass')
    await page.someTasks()
    page.press('Confirm withdrawal')
    await page.someTasks()
    expect(withdraw).toHaveBeenCalledWith('consumed')
  })

  test('retains the visible finding and draft during a refresh and ignores older replies', async () => {
    let resolveOld!: (data: ReleaseDecisionsView) => void
    let resolveNew!: (data: ReleaseDecisionsView) => void
    const initial: ReleaseDecisionsView = { revision: 'r1', fingerprint: 'fp', items: [{ id: 'sim', kind: 'simulation', title: 'Original', detail: 'Detail', decision: null }], history: [] }
    const api = { releaseDecisions: vi.fn().mockResolvedValueOnce(initial)
      .mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
      .mockImplementationOnce(() => new Promise(resolve => { resolveNew = resolve })) } as unknown as ReturnType<typeof createApi>
    const project = { name: 'board', revision: 'r1' } as Project
    let state!: ReleaseDecisionsState
    function View() { state = useReleaseDecisions(project, api); return <ReleaseDecisions state={state} readOnly={false} onChanged={() => {}} /> }
    root.render(<View />)
    await page.someTasks()
    page.press('Decide…')
    await page.someTasks()
    page.place.all().find(node => node.nodeName === 'TEXTAREA')!.handlers.onChange({ target: { value: 'draft' } })
    await page.someTasks()
    state.reload()
    await page.someTasks()
    expect(page.place.text).toContain('Original')
    expect(page.place.all().find(node => node.nodeName === 'TEXTAREA')?.handlers.value).toBe('draft')
    state.reload()
    resolveNew({ ...initial, items: [{ ...initial.items[0], title: 'Latest' }] })
    await page.someTasks()
    resolveOld({ ...initial, items: [{ ...initial.items[0], title: 'Stale' }] })
    await page.someTasks()
    expect(page.place.text).toContain('Latest')
    expect(page.place.text).not.toContain('Stale')
    expect(page.place.all().find(node => node.nodeName === 'TEXTAREA')?.handlers.value).toBe('draft')
  })

  test('defers refresh while a decision is being saved', async () => {
    let finish!: (data: ReleaseDecisionsView) => void
    const initial: ReleaseDecisionsView = { revision: 'r1', fingerprint: 'fp', items: [], history: [] }
    const api = {
      releaseDecisions: vi.fn().mockResolvedValue(initial),
      recordReleaseDecision: vi.fn().mockImplementation(() => new Promise(resolve => { finish = resolve })),
    } as unknown as ReturnType<typeof createApi>
    let state!: ReleaseDecisionsState
    function View() { state = useReleaseDecisions({ name: 'board', revision: 'r1' } as Project, api); return null }
    root.render(<View />)
    await page.someTasks()
    const saved = state.record('item', 'risk', 'reason')
    await page.someTasks()
    state.reload()
    await page.someTasks()
    expect(api.releaseDecisions).toHaveBeenCalledTimes(1)
    finish(initial)
    expect(await saved).toBe(true)
    await page.someTasks()
    expect(api.releaseDecisions).toHaveBeenCalledTimes(2)
  })

  test('keeps a draft after a refused write and disables saving until refreshed', async () => {
    const initial: ReleaseDecisionsView = { revision: 'r1', fingerprint: 'fp', items: [{ id: 'sim', kind: 'simulation', title: 'Warning', detail: 'Detail', decision: null }], history: [] }
    const api = { releaseDecisions: vi.fn().mockResolvedValue(initial), recordReleaseDecision: vi.fn().mockRejectedValue(new Error('Conflict')) } as unknown as ReturnType<typeof createApi>
    function View() { const state = useReleaseDecisions({ name: 'board', revision: 'r1' } as Project, api); return <ReleaseDecisions state={state} readOnly={false} onChanged={() => {}} /> }
    root.render(<View />)
    await page.someTasks()
    page.press('Decide…')
    await page.someTasks()
    const textarea = page.place.all().find(node => node.nodeName === 'TEXTAREA')!
    expect(textarea.handlers.autoFocus).toBe(true)
    textarea.handlers.onChange({ target: { value: 'my draft' } })
    await page.someTasks()
    page.place.all().find(node => node.nodeName === 'FORM')!.handlers.onSubmit({ preventDefault() {} })
    await page.someTasks()
    expect(page.place.text).toContain('Conflict')
    expect(page.place.all().find(node => node.nodeName === 'TEXTAREA')?.handlers.value).toBe('my draft')
    expect(page.place.all().find(node => node.nodeName === 'BUTTON' && node.text === 'Save decision')?.handlers.disabled).toBe(true)
    page.press('Retry')
    await page.someTasks()
    expect(page.place.all().find(node => node.nodeName === 'TEXTAREA')?.handlers.value).toBe('my draft')
  })

  test('retains a draft when the fingerprint changes and requires explicit review', async () => {
    const initial: ReleaseDecisionsView = { revision: 'r1', fingerprint: 'old', items: [{ id: 'sim', kind: 'simulation', title: 'Warning', detail: 'Detail', decision: null }], history: [] }
    const api = { releaseDecisions: vi.fn().mockResolvedValueOnce(initial).mockResolvedValue({ ...initial, fingerprint: 'new' }), recordReleaseDecision: vi.fn().mockResolvedValue({ ...initial, fingerprint: 'new' }) } as unknown as ReturnType<typeof createApi>
    let state!: ReleaseDecisionsState
    function View() { state = useReleaseDecisions({ name: 'board', revision: 'r1' } as Project, api); return <ReleaseDecisions state={state} readOnly={false} onChanged={() => {}} /> }
    root.render(<View />)
    await page.someTasks()
    page.press('Decide…')
    await page.someTasks()
    page.place.all().find(node => node.nodeName === 'TEXTAREA')!.handlers.onChange({ target: { value: 'draft' } })
    await page.someTasks()
    state.reload()
    await page.someTasks()
    expect(page.place.all().find(node => node.nodeName === 'TEXTAREA')?.handlers.value).toBe('draft')
    const form = page.place.all().find(node => node.nodeName === 'FORM')!
    form.handlers.onSubmit({ preventDefault() {} })
    await page.someTasks()
    expect(api.recordReleaseDecision).not.toHaveBeenCalled()
    page.press('Use current finding')
    await page.someTasks()
    form.handlers.onSubmit({ preventDefault() {} })
    await page.someTasks()
    expect(api.recordReleaseDecision).toHaveBeenCalledWith('board', expect.objectContaining({ fingerprint: 'new', reason: 'draft' }))
  })

  test('returns focus to the action when cancelling a draft', async () => {
    const focus = vi.spyOn(FakeNode.prototype, 'focus')
    const state = { data: { revision: 'r1', fingerprint: 'fp', items: [{ id: 'sim', kind: 'simulation', title: 'Warning', detail: 'Detail', decision: null }], history: [] }, error: '', loading: false, saving: false, reload: vi.fn(), record: vi.fn(), withdraw: vi.fn() } as ReleaseDecisionsState
    root.render(<ReleaseDecisions state={state} readOnly={false} onChanged={() => {}} />)
    await page.someTasks()
    page.press('Decide…')
    await page.someTasks()
    page.press('Cancel')
    await page.someTasks()
    const action = page.place.all().find(node => node.nodeName === 'BUTTON' && node.text === 'Decide…')!
    expect(focus.mock.instances).toContain(action)
    focus.mockRestore()
  })

  test('refreshes external decisions while the page remains open', async () => {
    const initial: ReleaseDecisionsView = { revision: 'r1', fingerprint: 'fp', items: [], history: [] }
    const releaseDecisions = vi.fn().mockResolvedValue(initial)
    const interval = vi.spyOn(globalThis, 'setInterval')
    const api = { releaseDecisions } as unknown as ReturnType<typeof createApi>
    function View() { useReleaseDecisions({ name: 'board', revision: 'r1' } as Project, api); return null }
    root.render(<View />)
    await page.someTasks()
    const tick = interval.mock.calls.find(call => call[1] === 5000)?.[0] as (() => void) | undefined
    expect(tick).toBeDefined()
    tick!()
    await page.someTasks()
    expect(releaseDecisions).toHaveBeenCalledTimes(2)
    interval.mockRestore()
  })

  test('does not restart a slow refresh on every timer tick', async () => {
    let finish!: (data: ReleaseDecisionsView) => void
    const snapshot: ReleaseDecisionsView = { revision: 'r1', fingerprint: 'fp', items: [], history: [] }
    const releaseDecisions = vi.fn().mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const interval = vi.spyOn(globalThis, 'setInterval')
    const api = { releaseDecisions } as unknown as ReturnType<typeof createApi>
    let state!: ReleaseDecisionsState
    function View() { state = useReleaseDecisions({ name: 'board', revision: 'r1' } as Project, api); return null }
    root.render(<View />)
    await page.someTasks()
    const tick = interval.mock.calls.find(call => call[1] === 5000)![0] as () => void
    tick()
    tick()
    expect(releaseDecisions).toHaveBeenCalledTimes(1)
    finish(snapshot)
    await page.someTasks()
    expect(state.data).toEqual(snapshot)
    interval.mockRestore()
  })
})
