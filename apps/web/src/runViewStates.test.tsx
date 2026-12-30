import { useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { NetworkError, type createApi } from './api'
import type { FirmwareCapabilities, FirmwareLiveAnswer, FirmwareRun } from './firmwareLive'
import { LabRunView } from './LabRunView.tsx'
import { createTestPage, FakeNode } from './reactTestPage'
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
  Object.defineProperty(FakeNode.prototype, 'options', { configurable: true, get() { return this.childNodes } })
  for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
  const document = globals.document as { createElement(name: string): FakeNode; createElementNS(namespace: string, name: string): FakeNode }
  const styled = (node: FakeNode) => { Object.assign(node.style, { setProperty: () => {} }); return node }
  vi.spyOn(document, 'createElement').mockImplementation(name => styled(new FakeNode(1, name.toUpperCase())))
  vi.spyOn(document, 'createElementNS').mockImplementation((_namespace, name) => styled(new FakeNode(1, name)))
  vi.stubGlobal('document', { ...document, removeEventListener: () => {} })
  root = createRoot(place as unknown as Element)
})
afterEach(async () => { root.unmount(); await someTasks(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

const section = (id: string) => place.all().find(node => node.handlers?.id as unknown === id)!
const textOf = (id: string) => section(id).text
const isBusy = (id: string) => section(id).all().some(node => node.handlers?.['aria-busy'] as unknown === true)

/** Shows a run, and lets a test answer the first question about it. */
async function show(api: Partial<ReturnType<typeof createApi>>, start: 'found' | 'switched on' | 'ended', options: { caps?: FirmwareCapabilities; namesDevice?: boolean } = {}) {
  const Page = () => {
    const live = useLiveSession({ api: api as ReturnType<typeof createApi>, name: 'p', onUnauthorized: () => {} })
    useEffect(() => {
      if (start === 'found') live.resume(run)
      if (start === 'switched on') void live.powerOn('U1', 'v')
    }, [])
    const listed = start === 'ended' ? { ...run, kind: 'start' as const, status: 'unknown' } : run
    return <LabRunView api={api as ReturnType<typeof createApi>} name="p" revision="v" history={['v']} now={new Date()} current canWrite runId="r" listed={listed} capabilities={options.caps ?? capabilities} labels={{}} namesDevice={options.namesDevice} live={live}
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
    expect(place.text.match(/Loading…/g)).toHaveLength(1)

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
  it('wires live analog controls and the selected pin window without an initial injection', async () => {
    const { api, answer } = waitingApi()
    const inject = vi.fn(async () => ({ queued: true as const }))
    const analog = { ref: 'R1', label: 'Sensor', kind: 'analog', mcu: 'U1', gpio: 32, active: null, released: null, traced: true, reason: null } as FirmwareCapabilities['human_io'] extends (infer T)[] | undefined ? T : never
    await show({ ...api, firmwareInject: inject }, 'found', { caps: { ...capabilities, human_io: [analog] }, namesDevice: false })
    await answer({ injectable_analog: [32], events: [{ at_ns: 1, kind: 'analog', pin: 32, mv: 1200 }], next: 1 })
    expect(inject).not.toHaveBeenCalled()
    const windowSelect = section('lab-pin-span')
    expect(windowSelect.handlers.value).toBe(10 * S)
    windowSelect.handlers.onChange({ target: { value: String(60 * S) } })
    await someTasks()
    expect(section('lab-pin-span').handlers.value).toBe(60 * S)
    section('lab-io-analog-R1').handlers.onChange({ target: { value: '1500' } })
    await someTasks()
    expect(inject).toHaveBeenCalledWith('p', { expected: 'v', run_id: 'r', gpio: 32, mv: 1500 })
    expect(textOf('firmware-gpio-lanes')).toContain('1500 mV')
    expect(place.all().some(node => node.handlers?.className as unknown === 'lab-pin-optimistic')).toBe(true)
    expect(place.all().some(node => node.handlers?.id as unknown === 'firmware-run-summary')).toBe(false)
  })
  it('reverts optimistic analog feedback when injection fails', async () => {
    const { api, answer } = waitingApi()
    const inject = vi.fn(async () => { throw new NetworkError('offline') })
    const analog = { ref: 'R1', label: 'Sensor', kind: 'analog', mcu: 'U1', gpio: 32, active: null, released: null, traced: true, reason: null } as FirmwareCapabilities['human_io'] extends (infer T)[] | undefined ? T : never
    await show({ ...api, firmwareInject: inject }, 'found', { caps: { ...capabilities, human_io: [analog] } })
    await answer({ injectable_analog: [32], events: [{ at_ns: 1, kind: 'analog', pin: 32, mv: 1200 }], next: 1 })
    section('lab-io-analog-R1').handlers.onChange({ target: { value: '2200' } })
    await someTasks()
    expect(textOf('firmware-gpio-lanes')).toContain('1200 mV')
    expect(textOf('firmware-gpio-lanes')).not.toContain('2200 mV')
    expect(place.all().some(node => node.handlers?.className as unknown === 'lab-pin-optimistic')).toBe(false)
  })
  it('updates the pin optimistically while a button is held', async () => {
    const { api, answer } = waitingApi()
    const inject = vi.fn(async () => ({ queued: true as const }))
    await show({ ...api, firmwareInject: inject }, 'found')
    await answer({ injectable: [0], events: [{ at_ns: 1, kind: 'input', gpio: 0, level: 1 }], next: 1 })
    const button = place.all().find(node => node.handlers?.['aria-label'] as unknown === 'Press S1')!
    button.handlers.onKeyDown({ key: ' ', repeat: false, preventDefault: () => {} })
    await someTasks()
    expect(inject).toHaveBeenCalledWith('p', { expected: 'v', run_id: 'r', gpio: 0, level: 0 })
    expect(place.all().some(node => node.handlers?.className as unknown === 'lab-pin-optimistic')).toBe(true)
    button.handlers.onKeyUp({ key: ' ', preventDefault: () => {} })
  })
  it('highlights serial from live tail only for a whole GPIO token', async () => {
    const { api, answer } = waitingApi()
    await show(api, 'found')
    await answer({ events: [{ at_ns: 1, kind: 'gpio', gpio: 5, level: 1 }], next: 1, serial: { data: btoa('GPIO5 ready'), next: 11, bytes: 11, truncated: false } })
    const lane = place.all().find(node => node.handlers?.['data-io-ref'] as unknown === 'D1')!
    lane.handlers.onMouseEnter()
    await someTasks()
    expect(section('firmware-serial').handlers['data-linked']).toBe('true')
    lane.handlers.onMouseLeave()
    await someTasks()
    expect(section('firmware-serial').handlers['data-linked']).toBeUndefined()
  })
  it.each(['GPIO 0 low', 'SW2 pressed', 'BOOT active', 'BAT_SNS read'])('highlights serial for %s', async line => {
    const { api, answer } = waitingApi()
    const caps: FirmwareCapabilities = {
      ...capabilities,
      human_io: [{ ref: 'SW2', label: 'BOOT', kind: 'button', mcu: 'U1', gpio: 0, net: 'BAT_SNS', active: 0, released: 1, pull: true, via: null, strap: true, traced: true, reason: null }],
    }
    await show(api, 'found', { caps })
    await answer({ events: [{ at_ns: 1, kind: 'input', gpio: 0, level: 1 }], next: 1, serial: { data: btoa(line), next: line.length, bytes: line.length, truncated: false } })
    place.all().find(node => node.handlers?.['data-io-ref'] as unknown === 'SW2')!.handlers.onMouseEnter()
    await someTasks()
    expect(section('firmware-serial').handlers['data-linked']).toBe('true')
  })
  it('does not highlight serial for a longer GPIO number', async () => {
    const { api, answer } = waitingApi()
    await show(api, 'found')
    await answer({ events: [{ at_ns: 1, kind: 'gpio', gpio: 5, level: 1 }], next: 1, serial: { data: btoa('GPIO51 ready'), next: 12, bytes: 12, truncated: false } })
    place.all().find(node => node.handlers?.['data-io-ref'] as unknown === 'D1')!.handlers.onMouseEnter()
    await someTasks()
    expect(section('firmware-serial').handlers['data-linked']).toBeUndefined()
  })
  it('expires optimistic edges when no input arrives', async () => {
    const { api, answer } = waitingApi()
    await show({ ...api, firmwareInject: vi.fn(async () => ({ queued: true as const })) }, 'found')
    await answer({ injectable: [0], events: [{ at_ns: 1, kind: 'input', gpio: 0, level: 1 }], next: 1 })
    const realTimeout = globalThis.setTimeout
    let expire: (() => void) | undefined
    let expirationTimer: ReturnType<typeof setTimeout> | undefined
    vi.spyOn(globalThis, 'setTimeout').mockImplementation(((callback: () => void, delay?: number) => {
      const timer = realTimeout(callback, delay)
      if (delay === 3000) { expire = callback; expirationTimer = timer }
      return timer
    }) as typeof setTimeout)
    const button = place.all().find(node => node.handlers?.['aria-label'] as unknown === 'Press S1')!
    button.handlers.onKeyDown({ key: ' ', repeat: false, preventDefault: () => {} })
    await someTasks()
    expect(place.all().some(node => node.handlers?.className as unknown === 'lab-pin-optimistic')).toBe(true)
    expect(expire).toBeDefined()
    clearTimeout(expirationTimer)
    expire!()
    await someTasks()
    expect(place.all().some(node => node.handlers?.className as unknown === 'lab-pin-optimistic')).toBe(false)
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
