import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'
import type { createApi } from './api'
import type { FirmwareCapabilities } from './firmwareLive'
import { LabFirmwarePart } from './LabFirmwarePart'
import { createLabRunSession } from './labRunSession'
import { FakeNode, installTestPage } from './reactTestPage'
import type { Project } from './types'

const classic = 'esp32-pico-d4'
const c6 = 'esp32-c6-mini-1-n4'
const scenario = { id: 'mirror', end_ns: 9_000_000_000, inputs: [], feedback: [], pulls: {} }
const project = { name: 'p', revision: 'r', history: ['r'], jobs: [] } as unknown as Project
const noop = () => {}

it.each([false, true])('chooses idle advice across STM32 and live devices (mixed: %s)', async mixed => {
  const stm32 = 'stm32f411ceu6'
  const capabilities: FirmwareCapabilities = {
    revision: 'r', origin: 'hosted', available: true, runs: [], targets: [stm32, ...(mixed ? [classic] : [])],
    profiles: { [stm32]: { available: true, live: false, upload: { mode: 'single', family: 'STM32F4', roles: ['elf', 'raw'], accept: '.elf,.bin', max_flash_bytes: 524288, max_transfer_bytes: 4194304 } }, [classic]: { available: true, live: true } },
    mcus: [{ ref: 'U1', target: stm32, pins: {}, issues: [] }, ...(mixed ? [{ ref: 'U2', target: classic, pins: {}, issues: [] }] : [])],
    flash: { [stm32]: 524288, [classic]: 4194304 }, assignments: {}, scenarios: {},
  }
  const api = {
    firmwareCapabilities: async () => capabilities,
    firmwareHistory: async () => ({ revision: 'r', older: [], times: {}, reusable: {} }),
  } as unknown as ReturnType<typeof createApi>
  const session = createLabRunSession({ api, project: 'p', storageKey: 'lab-test', onError: noop, onShown: noop })
  const page = installTestPage()
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('HTMLElement', FakeNode)
  vi.stubGlobal('localStorage', { getItem: () => null, setItem: noop })
  Object.defineProperty(FakeNode.prototype, 'closest', { value: () => null, configurable: true })
  const root = createRoot(page.place as unknown as HTMLElement)
  try {
    await act(async () => root.render(<LabFirmwarePart project={project} api={api} onError={noop} revision="r"
      canWrite current firmware={null} onRetryFirmware={noop} openTrace={null} openCount={0}
      onShowTrace={noop} onCloseTrace={noop} storageKey="lab-test" onCount={noop}
      session={session} runs={session.get()} isOpenPart={false} />))
    const idle = page.place.all().find(node => node.getAttribute('id') === 'lab-firmware-idle')
    expect(idle?.text).toContain(mixed ? 'Power on U2 for a live session' : 'Run a scripted scenario.')
    expect(page.place.text).toContain('No live mode. Use a scripted scenario.')
    expect(page.place.text).toContain('Upload one .elf file or raw .bin flash image.')
  } finally {
    await act(async () => root.unmount())
    Reflect.deleteProperty(FakeNode.prototype, 'closest')
    vi.unstubAllGlobals()
  }
})

it.each([
  { origin: 'hosted', classicReady: false, c6Ready: true, classicRuns: false, c6Runs: true },
  { origin: 'hosted', classicReady: true, c6Ready: false, classicRuns: true, c6Runs: false },
  { origin: 'local', classicReady: false, c6Ready: false, classicRuns: true, c6Runs: true },
] as const)('gates Run and Record on the device profile while leaving uploads open: %j', async ({
  origin, classicReady, c6Ready, classicRuns, c6Runs,
}) => {
  const capabilities: FirmwareCapabilities = {
    revision: 'r', origin, available: classicReady, runs: [], targets: [classic, c6],
    profiles: { [classic]: { available: classicReady, live: true }, [c6]: { available: c6Ready, live: false } },
    mcus: [{ ref: 'U1', target: classic, pins: {}, issues: [] }, { ref: 'U2', target: c6, pins: {}, issues: [] }],
    flash: { [classic]: 4194304, [c6]: 4194304 },
    assignments: { U1: { target: classic, image: 'a' }, U2: { target: c6, image: 'b' } },
    scenarios: { U1: { mirror: { digest: 'a', scenario } }, U2: { mirror: { digest: 'b', scenario } } },
  }
  const api = {
    firmwareCapabilities: async () => capabilities,
    firmwareHistory: async () => ({ revision: 'r', older: [], times: {}, reusable: {} }),
  } as unknown as ReturnType<typeof createApi>
  const session = createLabRunSession({ api, project: 'p', storageKey: 'lab-test', onError: noop, onShown: noop })
  const page = installTestPage()
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('HTMLElement', FakeNode)
  vi.stubGlobal('localStorage', { getItem: () => null, setItem: noop })
  Object.defineProperty(FakeNode.prototype, 'closest', { value: () => null, configurable: true })
  const root = createRoot(page.place as unknown as HTMLElement)
  try {
    await act(async () => root.render(<LabFirmwarePart project={project} api={api} onError={noop} revision="r"
      canWrite current firmware={null} onRetryFirmware={noop} openTrace={null} openCount={0}
      onShowTrace={noop} onCloseTrace={noop} storageKey="lab-test" onCount={noop}
      session={session} runs={session.get()} isOpenPart={false} />))
    for (const [ref, canRun] of [['U1', classicRuns], ['U2', c6Runs]] as const) {
      const card = page.place.all().find(node => node.handlers?.['data-mcu-ref'] as unknown === ref)!
      const buttons = card.all().filter(node => node.nodeName === 'BUTTON')
      const action = (label: string) => buttons.find(button => button.text === label)
      expect(action('Upload firmware')?.hasAttribute('disabled')).toBe(false)
      expect(action('Record')?.handlers['aria-disabled']).toBe(!canRun)
      expect(action('Run')?.handlers['aria-disabled']).toBe(!canRun)
      if (ref === 'U2') expect(action('Power on')).toBeUndefined()
      else expect(action('Power on')?.handlers['aria-disabled']).toBe(!canRun)
    }
  } finally {
    await act(async () => root.unmount())
    Reflect.deleteProperty(FakeNode.prototype, 'closest')
    vi.unstubAllGlobals()
  }
})
