import { describe, expect, it } from 'vitest'
import { ApiError } from './api'
import type { FirmwareLiveAnswer, SessionPhase } from './firmwareLive'
import { applyAnswer, elapsedNow, follow, goneSession, newSession, pauseAfter } from './liveSession'

const run = { id: 'run', ref: 'U1', revision: 'rev' }
const initial = () => newSession(run)
function answer(overrides: Partial<FirmwareLiveAnswer> = {}): FirmwareLiveAnswer {
  return {
    run: { ...run, kind: 'live', status: 'running', checks: [] },
    phase: 'on', session: { began: null, elapsed_ms: 500, limit_ms: 60000, stopping: false, ended: null, reason: null },
    events: [], next: 0, more: false, serial: null, serial_allowed: true, injectable: [], ...overrides,
  }
}
const event = { at_ns: 1, kind: 'pin' }

describe('session state', () => {
  it('marks a disappeared session off without discarding its data', () => {
    const before = { ...initial(), phase: 'on' as const, lost: true }
    const after = goneSession(before)
    expect(after).toEqual({ ...before, phase: 'off', status: 'gone' })
    expect(after.events).toBe(before.events)
    expect(after.pieces).toBe(before.pieces)
  })
  it('appends events and bytes while preserving existing objects and unchanged lists', () => {
    const one = applyAnswer(initial(), answer({ events: [event], next: 1, serial: { data: 'aA==', next: 1, bytes: 1, truncated: false } }), 100)
    const same = applyAnswer(one, answer({ next: 1, session: null, serial: null }), 200)
    expect(same.events).toBe(one.events)
    expect(same.pieces).toBe(one.pieces)
    expect(same.elapsedMs).toBe(500)
    const two = applyAnswer(same, answer({ next: 2, events: [event], serial: { data: 'aQ==', next: 2, bytes: 2, truncated: true } }), 300)
    expect(two.events).toHaveLength(2)
    expect(two.pieces[0]).toBe(one.pieces[0])
    expect(Array.from(two.pieces[1])).toEqual([105])
    expect(two.serialBytes).toBe(2)
    expect(two.serialTruncated).toBe(true)
  })

  it('does not append serial bytes when access is denied', () => {
    const before = initial()
    const after = applyAnswer(before, answer({ serial_allowed: false, serial: { data: 'c2VjcmV0', next: 6, bytes: 6, truncated: false } }), 0)
    expect(after.pieces).toBe(before.pieces)
    expect(after.pieces).toEqual([])
    expect(after).not.toHaveProperty('serialAllowed')
  })

  it('rejects wrong runs and backwards cursors, and keeps only the newest events', () => {
    expect(() => applyAnswer(initial(), answer({ run: { ...answer().run, id: 'wrong' } }), 0)).toThrow('Answer for a different session.')
    const previous = { ...initial(), eventsNext: 2, serialNext: 2 }
    expect(() => applyAnswer(previous, answer({ next: 1 }), 0)).toThrow('Invalid session cursor.')
    expect(() => applyAnswer(previous, answer({ next: 2, serial: { data: '', next: 1, bytes: 2, truncated: false } }), 0)).toThrow('Invalid session cursor.')
    const events = Array.from({ length: 10001 }, (_, at_ns) => ({ at_ns, kind: 'pin' }))
    const result = applyAnswer(initial(), answer({ events, next: 10001 }), 0)
    expect(result.events).toHaveLength(10000)
    expect(result.events[0].at_ns).toBe(1)
  })

  it('interpolates only while on and caps at the limit', () => {
    expect(elapsedNow(initial(), 1000)).toBeNull()
    for (const phase of ['off', 'waiting', 'starting', 'stopping'] as SessionPhase[]) {
      expect(elapsedNow({ ...initial(), phase, elapsedMs: 500, measuredAt: 100 }, 1000)).toBe(500)
    }
    expect(elapsedNow({ ...initial(), phase: 'on', elapsedMs: 500, measuredAt: 100 }, 1000)).toBe(1400)
    expect(elapsedNow({ ...initial(), phase: 'on', elapsedMs: 59900, measuredAt: 100 }, 1000)).toBe(60000)
  })

  it('chooses the appropriate polling pause', () => {
    const before = initial()
    const unchanged = answer({ phase: 'waiting' })
    const after = applyAnswer(before, unchanged, 0)
    expect(pauseAfter(before, after, { ...unchanged, more: true }, 10)).toBe(990)
    expect(pauseAfter(before, { ...after, eventsNext: 1 }, { ...unchanged, more: true, next: 1 }, 10)).toBe(0)
    expect(pauseAfter(before, { ...after, serialNext: 1 }, { ...unchanged, more: true }, 10)).toBe(0)
    expect(pauseAfter(before, { ...after, phase: 'on' }, unchanged, 10)).toBe(250)
    expect(pauseAfter(before, { ...after, eventsNext: 1 }, { ...unchanged, events: [event], next: 1 }, 10)).toBe(250)
    expect(pauseAfter(before, { ...after, serialNext: 1 }, unchanged, 10)).toBe(250)
    expect(pauseAfter(before, after, unchanged, 100)).toBe(900)
    expect(pauseAfter(before, after, unchanged, 900)).toBe(250)
    expect(pauseAfter(before, after, unchanged, 1100)).toBe(250)
  })
})

describe('follow', () => {
  it('follows cursors sequentially, with no pause when more is set', async () => {
    const cursors: unknown[] = []
    const pauses: number[] = []
    let active = 0
    let maxActive = 0
    const answers = [
      answer({ phase: 'starting', events: [event], next: 1, more: true, serial: { data: 'aA==', next: 1, bytes: 1, truncated: false } }),
      answer({ phase: 'on', next: 1 }),
      answer({ phase: 'off', next: 1 }),
    ]
    const changes: string[] = []
    const end = await follow({ session: initial(), signal: new AbortController().signal,
      poll: async cursor => { active++; maxActive = Math.max(maxActive, active); cursors.push(cursor); await Promise.resolve(); active--; return answers.shift()! },
      onChange: state => changes.push(state.phase), wait: async ms => { pauses.push(ms) }, now: () => 0 })
    expect(end).toBe('ended')
    expect(changes).toEqual(['starting', 'on', 'off'])
    expect(cursors).toEqual([{ eventsAfter: 0, serialAfter: 0, phase: '' }, { eventsAfter: 1, serialAfter: 1, phase: 'starting' }, { eventsAfter: 1, serialAfter: 1, phase: 'on' }])
    expect(pauses).toEqual([250])
    expect(maxActive).toBe(1)
  })

  it('backs off failures and clears lost after success', async () => {
    const pauses: number[] = []
    const changes: boolean[] = []
    let calls = 0
    const end = await follow({ session: initial(), signal: new AbortController().signal,
      poll: async () => { if (++calls <= 2) throw new Error('offline'); return answer({ phase: 'off' }) },
      onChange: state => changes.push(state.lost), wait: async ms => { pauses.push(ms) }, now: () => 0 })
    expect(end).toBe('ended')
    expect(pauses).toEqual([1000, 2000])
    expect(changes).toEqual([true, false])
  })

  it('returns gone for 404 and throws 401', async () => {
    const options = { session: initial(), signal: new AbortController().signal, onChange: () => {}, wait: async () => {}, now: () => 0 }
    expect(await follow({ ...options, poll: async () => { throw new ApiError(404, 'missing') } })).toBe('gone')
    await expect(follow({ ...options, poll: async () => { throw new ApiError(401, 'auth') } })).rejects.toMatchObject({ status: 401 })
  })

  it('ignores an answer arriving after abort', async () => {
    const controller = new AbortController()
    let resolve!: (value: FirmwareLiveAnswer) => void
    const changes: unknown[] = []
    const result = follow({ session: initial(), signal: controller.signal, poll: () => new Promise(done => { resolve = done }), onChange: state => changes.push(state), wait: async () => {}, now: () => 0 })
    controller.abort()
    resolve(answer({ phase: 'off' }))
    expect(await result).toBe('aborted')
    expect(changes).toEqual([])
  })

  it('stops on AbortError during a request or pause', async () => {
    const abortError = Object.assign(new Error('aborted'), { name: 'AbortError' })
    const options = { session: initial(), signal: new AbortController().signal, onChange: () => {}, now: () => 0 }
    expect(await follow({ ...options, poll: async () => { throw abortError }, wait: async () => {} })).toBe('aborted')
    expect(await follow({ ...options, poll: async () => answer(), wait: async () => { throw abortError } })).toBe('aborted')
  })

  it('stops after the signal is aborted during a pause', async () => {
    const controller = new AbortController()
    let calls = 0
    const end = await follow({
      session: initial(), signal: controller.signal,
      poll: async () => { calls++; return answer() },
      onChange: () => {}, wait: async () => { controller.abort() }, now: () => 0,
    })
    expect(end).toBe('aborted')
    expect(calls).toBe(1)
  })
})
