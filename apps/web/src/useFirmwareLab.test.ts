import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { describe, expect, it, vi } from 'vitest'
import type { createApi } from './api'
import { installTestPage } from './reactTestPage'
import { pressed, problemAt, useFirmwareLab, type DeviceNote } from './useFirmwareLab'

const note = (problems: DeviceNote['problems']): DeviceNote => ({ busy: '', problems, notice: 'Copied.', uploadProblem: 'Too large.', uploadOpen: false })

it('registers a variable-size single image without padding', async () => {
  const register = vi.fn(async () => ({ target: 'stm32f411ceu6', image: 'image' }))
  const api = {
    firmwareRegister: register,
    firmwareBuild: vi.fn(),
    firmwareCapabilities: async () => ({ revision: 'r', runs: [] }),
    firmwareHistory: async () => ({ revision: 'r', older: [], times: {}, reusable: {} }),
  } as unknown as ReturnType<typeof createApi>
  const page = installTestPage()
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const root = createRoot(page.place as unknown as HTMLElement)
  let upload: ReturnType<typeof useFirmwareLab>['upload']
  function Harness() {
    upload = useFirmwareLab({ api, name: 'p', revision: 'r', visible: () => true, onUnauthorized: () => {} }).upload
    return null
  }
  try {
    await act(async () => root.render(createElement(Harness)))
    const flash = new Uint8Array([1, 2, 3])
    await act(async () => { await upload('U1', { flash }) })
    expect(register).toHaveBeenCalledWith('p', { expected: 'r', ref: 'U1', flash })
    expect(api.firmwareBuild).not.toHaveBeenCalled()
  } finally {
    await act(async () => root.unmount())
    vi.unstubAllGlobals()
  }
})

describe('a refusal', () => {
  it('stands only at the button that was pressed', () => {
    const refused = note({ 'again one': 'Refused.' })
    expect(problemAt(refused, 'again one')).toBe('Refused.')
    for (const other of ['device', 'record', 'again two', 'experiment one'] as const) expect(problemAt(refused, other)).toBe('')
  })
  it('stays until its own button is pressed again, whatever else the device is asked for', () => {
    const refused = note({ record: 'Too many runs.', device: 'No firmware.' })
    for (const other of [{ action: 'run' }, { action: 'upload' }, { action: 'reuse' }, { action: 'run', place: 'again one' }] as const) expect(problemAt(pressed(refused, other), 'record')).toBe('Too many runs.')
    const again = pressed(refused, { action: 'run', place: 'record' })
    expect(problemAt(again, 'record')).toBe('')
    expect(problemAt(again, 'device')).toBe('No firmware.')
  })
  it('of an upload goes only with the next upload', () => {
    expect(pressed(note({}), { action: 'run' })).toMatchObject({ busy: 'run', notice: '', uploadProblem: 'Too large.' })
    expect(pressed(note({}), { action: 'upload' })).toMatchObject({ busy: 'upload', uploadProblem: '' })
  })
})
