import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApi } from './api'
import * as live from './firmwareLive'

afterEach(() => vi.restoreAllMocks())

describe('firmware API', () => {
  it('sends a revision-bound qualification request', async () => {
    const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}'))
    await createApi('').firmwareQualification('a/b', 'rev')
    expect(fetcher.mock.calls[0][0]).toBe('/api/projects/a%2Fb/firmware/qualification?revision=rev')
    fetcher.mockRestore()
  })
})

describe('firmware live state', () => {
  it('uses explicit profile capabilities for any target', () => {
    const profiles = { stm32f411ceu6: { available: false, live: false, interactive: false }, future: { available: true, live: true, interactive: true }, incomplete: { available: true, live: false } }
    expect(live.firmwareSupportsLive({ profiles }, 'stm32f411ceu6')).toBe(false)
    expect(live.firmwareSupportsInteractive({ profiles }, 'stm32f411ceu6')).toBe(false)
    expect(live.firmwareSupportsInteractive({ profiles }, 'incomplete')).toBe(false)
    expect(live.firmwareSupportsLive({ profiles }, 'future')).toBe(true)
    expect(live.firmwareSupportsInteractive({ profiles }, 'future')).toBe(true)
    expect(live.firmwareUnavailableReason({ origin: 'hosted', profiles }, 'stm32f411ceu6')).toBe(live.FIRMWARE_UNAVAILABLE)
    expect(live.firmwareUnavailableReason({ origin: 'local', profiles }, 'stm32f411ceu6')).toBe('')
  })
  it('enables writes only when loaded and requested revisions are latest', () => {
    expect(live.isCurrentLabRevision('new', 'new', ['new', 'old'])).toBe(true)
    expect(live.isCurrentLabRevision('old', 'old', ['new', 'old'])).toBe(false)
    expect(live.isCurrentLabRevision('new', 'old', ['new', 'old'])).toBe(false)
    expect(live.isCurrentLabRevision('new', 'new', [])).toBe(false)
  })

  it('groups events in stable timestamp order and respects replay time', () => {
    const events: live.FirmwareEvent[] = [
      { at_ns: 20, kind: 'gpio', gpio: 4, level: 1 },
      { at_ns: 10, kind: 'gpio', gpio: 4, level: 'Z' },
      { at_ns: 10, kind: 'gpio', gpio: 4, level: 'X' },
      { at_ns: 10, kind: 'feedback', gpio: 4, level: 0 },
      { at_ns: 15, kind: 'uart', detail: 'hello' },
    ]
    const grouped = live.groupVisibleEvents(events, 15)
    expect(grouped.channels.flatMap(channel => channel.events.map(event => event.level))).toEqual(['Z', 'X', 0])
    expect(grouped.messages.map(event => event.detail)).toEqual(['hello'])
  })

  it('explains an unavailable server only when the server says so', () => {
    expect(live.firmwareUnavailableReason({ available: false })).toBe('Firmware runs are not available on this server.')
    expect(live.firmwareUnavailableReason({ available: true })).toBe('')
    expect(live.firmwareUnavailableReason({})).toBe('')
    expect(live.firmwareUnavailableReason(null)).toBe('')
  })

  it.each([
    { classic: false, c6: true },
    { classic: true, c6: false },
  ])('uses the selected hosted target when readiness differs', ({ classic, c6 }) => {
    const capabilities = { origin: 'hosted' as const, available: classic, profiles: {
      classic: { available: classic, live: true }, c6: { available: c6, live: false },
    } }
    expect(live.firmwareUnavailableReason(capabilities, 'classic')).toBe(classic ? '' : live.FIRMWARE_UNAVAILABLE)
    expect(live.firmwareUnavailableReason(capabilities, 'c6')).toBe(c6 ? '' : live.FIRMWARE_UNAVAILABLE)
  })

  it('allows local queueing while the selected worker is offline', () => {
    const capabilities = { origin: 'local' as const, available: false, profiles: { c6: { available: false, live: false } } }
    expect(live.firmwareUnavailableReason(capabilities, 'c6')).toBe('')
  })

  it('does not use classic readiness for a C6 target absent from the profile list', () => {
    const capabilities = { available: true }
    expect(live.firmwareUnavailableReason(capabilities, 'esp32-pico-d4')).toBe('')
    expect(live.firmwareUnavailableReason(capabilities, 'esp32-c6-mini-1-n4')).toBe(live.FIRMWARE_UNAVAILABLE)
  })

  it('uses only the server-provided injectable pins', () => {
    expect(live.injectablePins({ kind: 'experiment', injectable: [4, 5] })).toEqual([4, 5])
    expect(live.injectablePins({ kind: 'experiment' })).toEqual([])
    expect(live.injectablePins({ kind: 'qualification', injectable: [4] })).toEqual([])
  })

  it('draws steps only between observations, retaining high impedance and unknown levels', () => {
    const path = live.waveformPath([
      { at_ns: 10, kind: 'gpio', level: 1 },
      { at_ns: 20, kind: 'gpio', level: 'Z' },
      { at_ns: 30, kind: 'gpio', level: 'X' },
    ], 100)
    expect(path).toBe('M 100 4 H 200 V 16 H 300 V 16')
  })
})
