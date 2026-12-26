import { useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { NetworkError, type createApi } from './api'
import type { FirmwareCapabilities, FirmwareLiveAnswer, FirmwareRun } from './firmwareLive'
import { LabRunView } from './LabRunView.tsx'
import { createTestPage } from './reactTestPage'
import { useLiveSession } from './useLiveSession'

vi.mock('@xterm/xterm', () => { throw new Error('No terminal here, so the plain text is shown.') })

const S = 1_000_000_000
const run: FirmwareRun = {
  id: 'r', revision: 'v', ref: 'U1', target: 't', image: 'image', kind: 'live', origin: 'local', status: 'running', checks: [],
  scenario: { id: 'live', end_ns: 60 * S, inputs: [], feedback: [], pulls: {} },
}
const capabilities: FirmwareCapabilities = {
  revision: 'v', origin: 'local', mcus: [], runs: [run],
  human_io: [{ ref: 'D1', name: 'Lamp', kind: 'led', mcu: 'U1', gpio: 5, active: 1, released: 0, traced: true, reason: null },
    { ref: 'S1', name: 'Boot', kind: 'button', mcu: 'U1', gpio: 0, active: 0, released: 1, traced: true, reason: null }] as unknown as FirmwareCapabilities['human_io'],
}
const answerOf = (change: Partial<FirmwareLiveAnswer>): FirmwareLiveAnswer => ({
  run, phase: 'on', session: { began: null, elapsed_ms: 500, limit_ms: 60_000, reached_ns: S, stopping: false, ended: null, reason: null },
  events: [], next: 0, more: false, serial: { data: '', next: 0, bytes: 0, truncated: false }, serial_allowed: true, injectable: [], ...change,
})
const LOADING = 'Loading the record…'

const { globals, place, someTasks } = createTestPage()
let root: Root
beforeEach(() => {
  for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
  vi.stubGlobal('document', { ...globals.document, removeEventListener: () => {} })
  root = createRoot(place as unknown as Element)
})
afterEach(async () => { root.unmount(); await someTasks(); vi.unstubAllGlobals() })

const section = (id: string) => place.all().find(node => node.handlers?.id as unknown === id)!
const textOf = (id: string) => section(id).text
const isBusy = (id: string) => section(id).all().some(node => node.handlers?.['aria-busy'] as unknown === true)

/** Shows a run, and lets a test answer the first question about it. */
async function show(api: Partial<ReturnType<typeof createApi>>, start: 'found' | 'switched on' | 'ended') {
  const Page = () => {
    const live = useLiveSession({ api: api as ReturnType<typeof createApi>, name: 'p', onUnauthorized: () => {} })
    useEffect(() => {
      if (start === 'found') live.resume(run)
      if (start === 'switched on') void live.powerOn('U1', 'v')
    }, [])
    const listed = start === 'ended' ? { ...run, kind: 'start' as const, status: 'unknown' } : run
    return <LabRunView api={api as ReturnType<typeof createApi>} name="p" revision="v" history={['v']} now={new Date()} current canWrite runId="r" listed={listed} capabilities={capabilities} labels={{}} live={live}
      board={null} visible={() => true} onCreated={() => {}} onUnauthorized={() => {}} open={null} onRepeat={async () => {}} repeatProblem=""
      ending={{ limitS: 600, canRun: true, isCurrentRevision: true, isStarting: false, onAgain: () => {} } as never} />
  }
  root.render(<Page />)
  await someTasks()
}

describe('a live view', () => {
  function waitingApi() {
    let answer!: (value: FirmwareLiveAnswer) => void
    const answered = new Promise<FirmwareLiveAnswer>(resolve => { answer = resolve })
    let polls = 0
    const api = { firmwareLive: async () => run, firmwareLivePoll: () => polls++ ? new Promise<FirmwareLiveAnswer>(() => {}) : answered }
    return { api, answer: async (change: Partial<FirmwareLiveAnswer>) => { answer(answerOf(change)); await someTasks() } }
  }

  it('that is found again loads until its first answer, and then shows what it is', async () => {
    const { api, answer } = waitingApi()
    await show(api, 'found')
    expect(textOf('firmware-gpio-lanes')).toBe(`Pins${LOADING}`)
    expect(isBusy('firmware-gpio-lanes')).toBe(true)
    expect(textOf('firmware-serial')).toContain(LOADING)
    expect(textOf('firmware-serial')).not.toMatch(/Complete text|As the firmware prints it|Nothing printed/)
    expect(isBusy('firmware-serial')).toBe(true)
    expect(place.text).not.toContain('Unknown')
    expect(place.text.match(/Loading…/g)).toHaveLength(2)

    await answer({ events: [{ at_ns: 1, kind: 'gpio', gpio: 5, level: 1 }], next: 1, serial: { data: btoa('ready'), next: 5, bytes: 5, truncated: false } })
    expect(textOf('firmware-gpio-lanes')).toContain('High')
    expect(textOf('firmware-serial')).toContain('ready')
    expect(textOf('firmware-serial')).toContain('As the firmware prints it')
    expect(place.text).not.toContain('Loading')
    expect(isBusy('firmware-serial') || isBusy('firmware-gpio-lanes')).toBe(false)
  })

  it('that is found again may turn out to be empty', async () => {
    const { api, answer } = waitingApi()
    await show(api, 'found')
    await answer({ phase: 'starting', session: null })
    expect(textOf('firmware-gpio-lanes')).toContain('Nothing is recorded yet.')
    expect(textOf('firmware-serial')).toContain('Nothing printed yet.')
    expect(place.text).toContain('Unknown')
    expect(place.text).not.toContain('Loading')
  })

  it('that was just switched on is known to be empty', async () => {
    await show(waitingApi().api, 'switched on')
    expect(textOf('firmware-gpio-lanes')).toContain('Nothing is recorded yet.')
    expect(textOf('firmware-serial')).toContain('Nothing printed yet.')
    expect(place.text).not.toContain('Loading')
  })
})

describe('a record', () => {
  it('claims nothing about its text before the first answer', async () => {
    await show({ firmwareRunStatus: () => new Promise<FirmwareRun>(() => {}) }, 'ended')
    expect(textOf('firmware-serial')).toContain(LOADING)
    expect(textOf('firmware-serial')).not.toContain('Complete text')
    expect(isBusy('firmware-serial')).toBe(true)
    expect(textOf('firmware-gpio-lanes')).toContain(LOADING)
  })

  it('claims nothing about its text if there was no answer', async () => {
    await show({ firmwareRunStatus: async () => { throw new NetworkError('lost') } }, 'ended')
    expect(textOf('firmware-serial')).toContain('The record could not be loaded.')
    expect(textOf('firmware-serial')).not.toMatch(/Complete text|No serial output/)
    expect(isBusy('firmware-serial')).toBe(false)
    expect(place.all().filter(node => node.nodeName === 'BUTTON' && node.text === 'Retry')).toHaveLength(1)
    expect(place.text.match(/Unknown/g)).toHaveLength(2)
    expect(place.text).not.toMatch(/Loading…|Not used/)
  })
})
