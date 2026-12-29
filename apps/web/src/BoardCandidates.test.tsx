import { renderToStaticMarkup } from 'react-dom/server'
import { createRoot } from 'react-dom/client'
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
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

  it('ignores an older project response and refreshes pending proposals', async () => {
    for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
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
})
