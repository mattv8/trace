import { renderToStaticMarkup } from 'react-dom/server'
import { createRoot } from 'react-dom/client'
import { act } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { BoardCandidates, BoardCandidatesLoader } from './BoardCandidates'
import { createApi } from './api'
import { createTestPage } from './reactTestPage'

describe('BoardCandidates', () => {
  it('hides the disclosure when there are no proposals', () => {
    expect(renderToStaticMarkup(<BoardCandidates candidates={[]} />)).toBe('')
  })

  it('shows proposed changes and their findings separately', () => {
    const html = renderToStaticMarkup(<BoardCandidates candidates={[{
      id: 'candidate-1', revision: 'rev-1', status: 'partial',
      findings: [{ severity: 'error', code: 'clearance', message: 'Too close' }],
      changes: { moved: ['U1'], nets: ['GND'], added: ['via'], removed: [] },
    }]} />)
    expect(html).toContain('Proposed changes')
    expect(html).toContain('U1')
    expect(html).toContain('GND')
    expect(html).toContain('Too close')
    expect(html).toContain('partial')
  })

  it('requests the encoded revision using authenticated API transport', async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ candidates: [] })))
    vi.stubGlobal('fetch', fetch)
    await createApi('secret').boardCandidates('board/name', 'rev 1')
    expect(fetch.mock.calls[0][0]).toBe('/api/projects/board%2Fname/board-candidates?revision=rev%201')
    expect(fetch.mock.calls[0][1].headers.Authorization).toBe('Bearer secret')
    vi.unstubAllGlobals()
  })

  it('renders added and removed object details', () => {
    const html = renderToStaticMarkup(<BoardCandidates candidates={[{
      id: 'one', revision: 'rev', status: 'ready', findings: [],
      changes: { moved: [], nets: [], added: [{ ref: 'R1' }], removed: [{ ref: 'C1' }] },
    }]} />)
    expect(html).toContain('R1')
    expect(html).toContain('C1')
  })
})

describe('proposal loading', () => {
  const { globals, place, someTasks } = createTestPage()
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

  it('ignores an older project response and refreshes pending proposals', async () => {
    for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
    vi.stubGlobal('document', { ...globals.document, removeEventListener: () => {} })
    const timers: (() => void)[] = []
    const originalSetTimeout = globalThis.setTimeout
    vi.spyOn(globalThis, 'setTimeout').mockImplementation(((callback: () => void, delay?: number) => {
      if (delay !== 3000) return originalSetTimeout(callback, delay)
      timers.push(callback)
      return 1
    }) as typeof setTimeout)
    let resolveOld!: (value: never[]) => void
    const old = new Promise<never[]>(resolve => { resolveOld = resolve })
    const pending = { id: 'new', revision: 'r2', status: 'running' as const, findings: [], changes: { moved: [], nets: [], added: [], removed: [] } }
    const load = vi.fn().mockReturnValueOnce(old).mockResolvedValueOnce([pending]).mockResolvedValueOnce([{ ...pending, status: 'ready' }])
    const root = createRoot(place as unknown as Element)
    root.render(<BoardCandidatesLoader project="old" revision="r1" load={load} />)
    await someTasks()
    root.render(<BoardCandidatesLoader project="new" revision="r2" load={load} />)
    await someTasks()
    resolveOld([])
    await someTasks()
    expect(place.text).toContain('running')
    expect(timers).toHaveLength(1)
    timers[0]()
    await someTasks()
    expect(place.text).toContain('ready')
    root.unmount()
    await someTasks()
  })

  it('retains proposals and reports a failed refresh, then retries', async () => {
    for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
    vi.stubGlobal('document', { ...globals.document, removeEventListener: () => {} })
    const timers: (() => void)[] = []
    const originalSetTimeout = globalThis.setTimeout
    vi.spyOn(globalThis, 'setTimeout').mockImplementation(((callback: () => void, delay?: number) => {
      if (delay !== 3000) return originalSetTimeout(callback, delay)
      timers.push(callback)
      return 1
    }) as typeof setTimeout)
    const pending = { id: 'proposal', revision: 'rev', status: 'queued' as const, findings: [], changes: { moved: [], nets: [], added: [], removed: [] } }
    const load = vi.fn().mockResolvedValueOnce([pending]).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce([{ ...pending, status: 'failed' }])
    const root = createRoot(place as unknown as Element)
    root.render(<BoardCandidatesLoader project="board" revision="rev" load={load} />)
    await someTasks()
    timers.shift()!()
    await someTasks()
    expect(place.text).toContain('proposal')
    expect(place.text).toContain('Could not refresh')
    place.all().find(node => node.nodeName === 'BUTTON' && node.text === 'Retry')!.handlers.onClick()
    await someTasks()
    expect(place.text).toContain('Proposal checks failed')
    expect(place.text).not.toContain('Could not refresh')
    root.unmount()
    await someTasks()
  })

  it('polls idle and active results and resumes after hiding', async () => {
    for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
    const listeners = new Set<() => void>()
    const doc = { ...globals.document, hidden: false,
      addEventListener: (name: string, listener: () => void) => { if (name === 'visibilitychange') listeners.add(listener) },
      removeEventListener: (name: string, listener: () => void) => { if (name === 'visibilitychange') listeners.delete(listener) },
    }
    vi.stubGlobal('document', doc)
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    vi.useFakeTimers()
    const proposal = { id: 'arrived', revision: 'rev', status: 'running' as const, findings: [], changes: { moved: [], nets: [], added: [], removed: [] } }
    const load = vi.fn().mockResolvedValueOnce([]).mockResolvedValueOnce([proposal]).mockResolvedValue([{ ...proposal, status: 'ready' }])
    const root = createRoot(place as unknown as Element)
    await act(async () => { root.render(<BoardCandidatesLoader project="board" revision="rev" load={load} />) })
    await act(async () => { await vi.advanceTimersByTimeAsync(14999) })
    expect(load).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(place.text).toContain('arrived')
    await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
    expect(place.text).toContain('ready')
    await act(async () => { await vi.advanceTimersByTimeAsync(15000) })
    expect(load).toHaveBeenCalledTimes(4)
    doc.hidden = true
    await act(async () => { listeners.forEach(listener => listener()); await vi.advanceTimersByTimeAsync(30000) })
    expect(load).toHaveBeenCalledTimes(4)
    doc.hidden = false
    await act(async () => { listeners.forEach(listener => listener()) })
    expect(load).toHaveBeenCalledTimes(5)
    await act(async () => { root.unmount(); await vi.advanceTimersByTimeAsync(30000) })
    expect(load).toHaveBeenCalledTimes(5)
    expect(listeners.size).toBe(0)
    vi.useRealTimers()
  })

  it('ignores hidden and unmounted answers after returning or remounting', async () => {
    for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
    const listeners = new Set<() => void>()
    const doc = { ...globals.document, hidden: false,
      addEventListener: (name: string, listener: () => void) => { if (name === 'visibilitychange') listeners.add(listener) },
      removeEventListener: (name: string, listener: () => void) => { if (name === 'visibilitychange') listeners.delete(listener) },
    }
    vi.stubGlobal('document', doc)
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    vi.useFakeTimers()
    const proposal = { id: 'fresh', revision: 'rev', status: 'ready' as const, findings: [], changes: { moved: [], nets: [], added: [], removed: [] } }
    let answerOld!: (value: typeof proposal[]) => void
    let answerHidden!: (value: typeof proposal[]) => void
    const load = vi.fn()
      .mockReturnValueOnce(new Promise(resolve => { answerOld = resolve }))
      .mockReturnValueOnce(new Promise(resolve => { answerHidden = resolve }))
      .mockResolvedValue([proposal])
    let root = createRoot(place as unknown as Element)
    await act(async () => { root.render(<BoardCandidatesLoader project="board" revision="rev" load={load} />) })
    await act(async () => { root.unmount() })
    root = createRoot(place as unknown as Element)
    await act(async () => { root.render(<BoardCandidatesLoader project="board" revision="rev" load={load} />) })
    doc.hidden = true
    await act(async () => { listeners.forEach(listener => listener()) })
    doc.hidden = false
    await act(async () => { listeners.forEach(listener => listener()) })
    expect(place.text).toContain('fresh')
    await act(async () => { answerOld([]); answerHidden([]) })
    expect(place.text).toContain('fresh')
    await act(async () => { root.unmount(); await vi.advanceTimersByTimeAsync(30000) })
    expect(load).toHaveBeenCalledTimes(3)
    vi.useRealTimers()
  })
})
