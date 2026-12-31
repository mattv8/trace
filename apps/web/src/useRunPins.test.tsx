import { createRoot, type Root } from 'react-dom/client'
import { someTasks as waitForTasks } from './reactTestPage'
import { flushSync } from 'react-dom'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApi } from './api'
import type { FirmwareRun } from './firmwareLive'
import { LabPins } from './LabPins.tsx'
import { newSession, type LiveSession } from './liveSession'
import { loadOverview, type RecordSource } from './pinRecord'
import { busyRecord, recordServer } from './recordTestServer'
import type { RunRecord } from './runData'
import { useRunPins, type RunPins } from './useRunPins'

const S = 1_000_000_000
const events = [{ at_ns: 0, kind: 'gpio', gpio: 5, level: 0 }, { at_ns: 6 * S, kind: 'gpio', gpio: 5, level: 1 }]
const api = createApi('')

describe('live axis', () => {
  const page = { nodeType: 9, hidden: false, addEventListener: () => {}, removeEventListener: () => {}, activeElement: null }
  const place = { nodeType: 1, addEventListener: () => {}, ownerDocument: page, tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml' }
  let root: Root
  let frame: FrameRequestCallback | undefined
  let pins: RunPins

  beforeEach(() => {
    vi.stubGlobal('document', page)
    vi.stubGlobal('window', { document: page, HTMLIFrameElement: class {}, matchMedia: () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }) })
    vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { frame = callback; return 1 })
    vi.stubGlobal('cancelAnimationFrame', () => { frame = undefined })
    vi.spyOn(Date, 'now').mockReturnValue(1000)
    root = createRoot(place as unknown as Element)
  })
  afterEach(() => { flushSync(() => root.unmount()); vi.restoreAllMocks(); vi.unstubAllGlobals(); frame = undefined })

  function show(liveWindowNs?: number) {
    const session = { ...newSession({ id: 'r', ref: 'U1', revision: 'v' }), phase: 'on' as const, receivedAt: 1000, record: { ...newSession({ id: 'r', ref: 'U1', revision: 'v' }).record, reachedNs: 70 * S } }
    const Reader = () => { pins = useRunPins({ api, name: 'p', run: { ...runOf('running', 100 * S), kind: 'live' }, record: null, hasFailed: false, session, position: null, partNs: 0, liveWindowNs }); return null }
    flushSync(() => root.render(<Reader />))
  }

  it('uses the chosen live window for the record range', () => {
    show(10 * S)
    expect(pins.range).toEqual({ fromNs: 60 * S, toNs: 70 * S })
  })

  it('keeps the axis at the last poll and forwards live clock metadata', () => {
    show(10 * S)
    expect(frame).toBeUndefined()
    expect(pins.axisNs).toBe(70 * S)
    expect(pins.reachedNs).toBe(70 * S)
    expect(pins.liveReceivedAt).toBe(1000)
    expect(pins.isLiveOn).toBe(true)
    expect(pins.range).toEqual({ fromNs: 60 * S, toNs: 70 * S })
  })

  it('does not schedule frames when the page is hidden or reduced motion is preferred', () => {
    page.hidden = true
    show()
    expect(frame).toBeUndefined()
    flushSync(() => root.unmount())
    page.hidden = false
    vi.stubGlobal('window', { document: page, HTMLIFrameElement: class {}, matchMedia: () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }) })
    root = createRoot(place as unknown as Element)
    show()
    expect(frame).toBeUndefined()
    expect(pins.axisNs).toBe(70 * S)
  })
})

function runOf(status: string, end_ns: number): FirmwareRun {
  return { id: 'r', revision: 'v', ref: 'U1', target: 't', image: 'i', scenario: { id: 'power-on', end_ns, inputs: [], feedback: [], pulls: {} }, kind: 'start', origin: 'hosted', status, checks: [] }
}

function Pins({ status, reachedNs }: { status: string; reachedNs: number }) {
  const { placeNs: _place, ...pins } = useRunPins({ api, name: 'p', run: runOf(status, 10 * S), record: { reachedNs, events }, hasFailed: false, session: null, position: 2 * S, partNs: 0 })
  return <LabPins {...pins} position={2 * S} onPosition={() => {}} partNs={0} onPart={() => {}} labels={{}} />
}

it('draws an open run up to the chip time it reached, wherever the place is', () => {
  const html = renderToStaticMarkup(<Pins status="running" reachedNs={8 * S} />)
  expect(html).toContain('2.00 s of 8.00 s so far')
  expect(html).toContain('d="M 0 28 H 600 V 4 H 800 V 4"')
})

it('draws an ended run up to the place, as ever', () => {
  expect(renderToStaticMarkup(<Pins status="unknown" reachedNs={10 * S} />)).toContain('d="M 0 28 H 200 V 28"')
})

describe('a record of which nothing is loaded', () => {
  function shown({ status = 'unknown', hasFailed = false, session = null, events: loaded }: { status?: string; hasFailed?: boolean; session?: LiveSession | null; events?: typeof events }) {
    const result = { html: '', around: false, isLoading: false }
    const Opened = () => {
      const { placeNs: _place, ...pins } = useRunPins({ api, name: 'p', run: runOf(status, 10 * S), record: loaded ? { reachedNs: loaded.length ? 10 * S : 0, events: loaded } : null, hasFailed, session, position: null, partNs: 0 })
      Object.assign(result, { around: !!pins.around, isLoading: pins.isLoading })
      return <LabPins {...pins} position={null} onPosition={() => {}} partNs={0} onPart={() => {}} labels={{}} />
    }
    result.html = renderToStaticMarkup(<Opened />)
    return result
  }

  it.each(['running', 'unknown', 'pass'])('says that it loads the record of a run that is %s, and nothing about its pins', status => {
    const { html, around, isLoading } = shown({ status })
    expect(html).toContain('Loading the record…')
    expect(html).toContain('aria-busy="true"')
    expect(html).not.toContain('No pin changes')
    expect(html).not.toContain('<button')
    expect({ around, isLoading }).toEqual({ around: false, isLoading: true })
  })

  it('says that there are no changes once that is known', () => {
    const { html, around, isLoading } = shown({ events: [] })
    expect(html).toContain('No pin changes recorded.')
    expect(html).not.toContain('aria-busy')
    expect({ around, isLoading }).toEqual({ around: true, isLoading: false })
    expect(shown({ status: 'running', events: [] }).html).toContain('Nothing is recorded yet.')
    expect(shown({ status: 'queued' }).html).toContain('Nothing is recorded yet.')
    expect(shown({ status: 'running', session: newSession({ id: 'r', ref: 'U1', revision: 'v' }) }).html).toContain('Nothing is recorded yet.')
  })

  it('does not go on loading once that failed, and claims nothing about the pins', () => {
    const { html, around, isLoading } = shown({ hasFailed: true })
    expect(html).toContain('The record could not be loaded.')
    expect(html).not.toContain('aria-busy')
    expect(html).not.toContain('No pin changes')
    expect({ around, isLoading }).toEqual({ around: true, isLoading: false })
  })
})

describe('a part of a long record', () => {
  /** Nothing is put into the page, so React needs no more of it than this. */
  const page = { nodeType: 9, addEventListener: () => {}, activeElement: null }
  const place = { nodeType: 1, addEventListener: () => {}, ownerDocument: page, tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml' }
  const END = 1200 * S
  const PART = 100 * S
  const all = busyRecord(12_000, END)
  const someTasks = () => waitForTasks(30)
  type Shown = { reachedNs: number; status?: string; position?: number; partNs?: number }
  let root: Root

  beforeEach(() => {
    vi.stubGlobal('window', { document: page, HTMLIFrameElement: class {} })
    vi.stubGlobal('document', page)
    root = createRoot(place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await someTasks(); vi.unstubAllGlobals() })

  /** Shows a run that grows, read from a server whose answers a test may break. */
  function setup(broken: (server: RecordSource) => Partial<RecordSource>) {
    const events: typeof all = []
    const server = recordServer(events)
    let isDown = false
    const sourceNow = () => isDown ? { ...server, ...broken(server) } : server
    const { signal } = new AbortController()
    const growing = {
      firmwareTrace: (_name: string, _id: string, after: number) => sourceNow().after(after, signal),
      firmwareTraceFrom: (_name: string, _id: string, ns: number) => sourceNow().from(ns, signal),
      firmwareMarks: (_name: string, _id: string, range: { fromNs: number; toNs: number }) => sourceNow().marks(range, signal),
    } as unknown as ReturnType<typeof createApi>
    let pins!: RunPins
    let position = 0
    let partNs = 0
    const Reader = ({ run, record }: { run: FirmwareRun; record: RunRecord }) => { pins = useRunPins({ api: growing, name: 'p', run, record, hasFailed: false, session: null, position, partNs }); return null }
    const html = () => renderToStaticMarkup(<LabPins {...pins} position={position} onPosition={() => {}} partNs={partNs} onPart={() => {}} labels={{}} />)

    async function show({ reachedNs, status = 'running', ...chosen }: Shown): Promise<string> {
      position = chosen.position ?? 105 * S
      partNs = chosen.partNs ?? PART
      events.push(...all.filter(event => event.at_ns <= reachedNs).slice(events.length))
      const overview = await loadOverview(server, { fromNs: 0, toNs: reachedNs }, signal)
      root.render(<Reader run={runOf(status, END)} record={{ reachedNs, overview, count: events.length }} />)
      await someTasks()
      return html()
    }
    return { show, html, server, isPlayStopped: () => pins.hasProblem, setDown: (value: boolean) => { isDown = value }, retry: async () => { pins.onRetry(); await someTasks(); return html() } }
  }

  const down = () => Promise.reject(new Error('down'))
  const CUT = 'This part of the record could not be loaded any further.'

  it('keeps what it has and offers Retry if it cannot be loaded further while the run goes on', async () => {
    const { show, setDown, retry, isPlayStopped } = setup(() => ({ after: down }))
    const loaded = await show({ reachedNs: 130 * S })
    expect(loaded).toContain('H 300')
    expect(loaded).toContain('The run goes on. Empty: not reached yet.')
    setDown(true)
    const cut = await show({ reachedNs: 150 * S })
    expect(cut).toContain(CUT)
    expect(cut).toContain('>Retry</button>')
    expect(cut).toContain('H 300')
    expect(cut).not.toContain('H 500')
    expect(cut).toContain('The run goes on. Empty after 130.00 s: not loaded.')
    expect(cut).not.toContain('not reached yet')
    expect(cut).not.toContain('Loading…')
    expect(isPlayStopped()).toBe(false)
    setDown(false)
    const whole = await retry()
    expect(whole).toContain('H 500')
    expect(whole).not.toContain('role="alert"')
    expect(whole).toContain('The run goes on. Empty: not reached yet.')
  })

  it('goes on by itself when the server answers again while the run goes on', async () => {
    const { show, setDown } = setup(() => ({ after: down }))
    await show({ reachedNs: 130 * S })
    setDown(true)
    expect(await show({ reachedNs: 150 * S })).toContain(CUT)
    setDown(false)
    const later = await show({ reachedNs: 160 * S })
    expect(later).toContain('H 600')
    expect(later).not.toContain('role="alert"')
  })

  it('keeps what it has and offers Retry if the run ended when it could not be loaded further', async () => {
    const { show, html, server, setDown, retry } = setup(() => ({ after: down }))
    await show({ reachedNs: 130 * S })
    setDown(true)
    const cut = await show({ reachedNs: END, status: 'unknown' })
    expect(cut).toContain(CUT)
    expect(cut).toContain('H 300')
    expect(cut).toContain('Empty after 130.00 s: not loaded.')
    expect(cut).not.toContain('The run goes on.')
    setDown(false)
    const asked = server.requests.length
    await someTasks()
    expect(server.requests).toHaveLength(asked)
    expect(html()).toContain(CUT)
    const whole = await retry()
    expect(whole).toContain('H 1000')
    expect(whole).not.toContain('role="alert"')
    expect(whole).not.toContain('not loaded')
  })

  it('says nothing of a place fetched ahead that fails, nor of another part', async () => {
    const { show, setDown } = setup(() => ({ from: down, after: down }))
    await show({ reachedNs: 600 * S, position: 300 * S, partNs: 0 })
    await show({ reachedNs: 600 * S, position: 50 * S })
    await show({ reachedNs: 600 * S, position: 599 * S })
    setDown(true)
    expect(await show({ reachedNs: 600 * S, position: 340 * S, partNs: 0 })).not.toContain('role="alert"')
    expect(await show({ reachedNs: 610 * S, position: 599 * S })).toContain(CUT)
    expect(await show({ reachedNs: 610 * S, position: 50 * S })).not.toContain('role="alert"')
  })

  it.each<[string, Partial<RecordSource>, number]>([
    ['a part', { marks: down }, PART],
    ['a place', { from: down }, 0],
  ])('says that %s could not be loaded at all', async (_, broken, partNs) => {
    const { show, setDown, isPlayStopped } = setup(() => broken)
    await show({ reachedNs: 600 * S, position: 350 * S, partNs: 0 })
    setDown(true)
    const missing = await show({ reachedNs: 600 * S, position: partNs ? 350 * S : 150 * S, partNs })
    expect(missing).toContain('This part of the record could not be loaded.')
    expect(missing).toContain('class="lab-pin-busy"')
    expect(missing).toContain('Empty: not reached yet.')
    expect(isPlayStopped()).toBe(true)
  })

  it('needs no place of its own where the part knows it', async () => {
    const { show, setDown } = setup(server => ({ from: (ns, signal) => ns === 350 * S ? down() : server.from(ns, signal) }))
    setDown(true)
    expect(await show({ reachedNs: 600 * S, position: 350 * S, partNs: 0 })).toContain('role="alert"')
    expect(await show({ reachedNs: 600 * S, position: 350 * S })).not.toContain('role="alert"')
  })
})
