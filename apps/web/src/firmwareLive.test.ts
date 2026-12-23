import { describe, expect, it, vi } from 'vitest'
import { createApi } from './api'
import * as live from './firmwareLive'

describe('firmware API', () => {
  it('sends a revision-bound qualification request', async () => {
    const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}'))
    await createApi('').firmwareQualification('a/b', 'rev')
    expect(fetcher.mock.calls[0][0]).toBe('/api/projects/a%2Fb/firmware/qualification?revision=rev')
    fetcher.mockRestore()
  })
})

describe('firmware live state', () => {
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

  it('never displays a run for a different selection', () => {
    expect(live.isSelectedRun('run-a', { id: 'run-a' })).toBe(true)
    expect(live.isSelectedRun('', { id: 'run-a' })).toBe(false)
    expect(live.isSelectedRun('run-b', { id: 'run-a' })).toBe(false)
  })

  it('explains an unavailable server only when the server says so', () => {
    expect(live.firmwareUnavailableReason({ available: false })).toBe('Firmware runs are not available on this server.')
    expect(live.firmwareUnavailableReason({ available: true })).toBe('')
    expect(live.firmwareUnavailableReason({})).toBe('')
    expect(live.firmwareUnavailableReason(null)).toBe('')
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
    expect(path).toBe('M 100 4 H 200 V 12 H 300 V 20')
  })
})
