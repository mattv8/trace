import { describe, expect, it } from 'vitest'
import { ApiError } from './api'
import type { FirmwareLiveAnswer, SessionPhase } from './firmwareLive'
import { liveStretch } from './liveRecord'
import { blockText, LEAD_BYTES, SERIAL_PART_BYTES } from './serialTail'
import { applyAnswer, elapsedNow, follow, goneSession, newSession, pauseAfter, type LiveSession } from './liveSession'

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
  it('tracks analog injection permissions and the answer receipt time', () => {
    expect(initial()).toMatchObject({ injectableAnalog: [], receivedAt: 0 })
    const updated = applyAnswer(initial(), answer({ injectable_analog: [32, 39] }), 1234)
    expect(updated).toMatchObject({ injectableAnalog: [32, 39], receivedAt: 1234 })
    expect(applyAnswer(updated, answer(), 1500)).toMatchObject({ injectableAnalog: [], receivedAt: 1500 })
  })
  it('marks a disappeared session off without discarding its data', () => {
    const before = { ...initial(), phase: 'on' as const, lost: true }
    const after = goneSession(before)
    expect(after).toEqual({ ...before, phase: 'off', status: 'gone' })
    expect(after.record).toBe(before.record)
    expect(after.serial).toBe(before.serial)
  })
  it('appends events and bytes while preserving existing objects and unchanged lists', () => {
    const one = applyAnswer(initial(), answer({ events: [event], next: 1, serial: { data: 'aA==', next: 1, bytes: 1, truncated: false } }), 100)
    const same = applyAnswer(one, answer({ next: 1, session: null, serial: null }), 200)
    expect(same.record.chunks).toBe(one.record.chunks)
    expect(same.serial).toBe(one.serial)
    expect(same.elapsedMs).toBe(500)
    const two = applyAnswer(same, answer({ next: 2, events: [event], serial: { data: 'aQ==', next: 2, bytes: 2, truncated: true } }), 300)
    expect(liveStretch(two.record).events).toEqual([event, event])
    expect(two.serial.blocks.map(blockText)).toEqual(['hi'])
    expect(two.serialBytes).toBe(2)
  })

  it('knows how far the chip has come only when it has every event', () => {
    const reached = { ...answer().session!, reached_ns: 50 }
    expect(applyAnswer(initial(), answer({ session: reached, events: [event], next: 1 }), 0).record.reachedNs).toBe(50)
    expect(applyAnswer(initial(), answer({ session: reached, events: [event], next: 1, more: true }), 0).record.reachedNs).toBe(1)
  })

  it('jumps to the newest text when more is missing than the page holds', () => {
    const far = applyAnswer(initial(), answer({ serial: { data: 'aA==', next: 1, bytes: 1_000_000, truncated: false } }), 0)
    expect(far.serial).toEqual({ blocks: [], next: 1_000_000 - SERIAL_PART_BYTES - LEAD_BYTES })
  })

  it('does not append serial bytes when access is denied', () => {
    const before = initial()
    const after = applyAnswer(before, answer({ serial_allowed: false, serial: { data: 'c2VjcmV0', next: 6, bytes: 6, truncated: false } }), 0)
    expect(after.serial).toBe(before.serial)
    expect(after).not.toHaveProperty('serialAllowed')
  })

  it('rejects wrong runs and backwards cursors', () => {
    expect(() => applyAnswer(initial(), answer({ run: { ...answer().run, id: 'wrong' } }), 0)).toThrow('Answer for a different session.')
    const previous = { ...initial(), eventsNext: 2, serial: { blocks: [], next: 2 } }
    expect(() => applyAnswer(previous, answer({ next: 1 }), 0)).toThrow('Invalid session cursor.')
    expect(() => applyAnswer(previous, answer({ next: 2, serial: { data: '', next: 1, bytes: 2, truncated: false } }), 0)).toThrow('Invalid session cursor.')
  })

  it('interpolates only while on and caps at the limit', () => {
    expect(elapsedNow(initial(), 1000)).toBeNull()
    for (const phase of ['off', 'waiting', 'starting', 'stopping'] as SessionPhase[]) {
      expect(elapsedNow({ ...initial(), limitMs: 60000, phase, elapsedMs: 500, measuredAt: 100 }, 1000)).toBe(500)
    }
    expect(elapsedNow({ ...initial(), limitMs: 60000, phase: 'on', elapsedMs: 500, measuredAt: 100 }, 1000)).toBe(1400)
    expect(elapsedNow({ ...initial(), phase: 'on', elapsedMs: 59900, limitMs: 60000, measuredAt: 100 }, 1000)).toBe(60000)
  })

  it('chooses the appropriate polling pause', () => {
    const before = initial()
    const unchanged = answer({ phase: 'waiting' })
    const after = applyAnswer(before, unchanged, 0)
    expect(pauseAfter(before, after, { ...unchanged, more: true }, 10)).toBe(990)
    expect(pauseAfter(before, { ...after, eventsNext: 1 }, { ...unchanged, more: true, next: 1 }, 10)).toBe(0)
    expect(pauseAfter(before, { ...after, serial: { blocks: [], next: 1 } }, { ...unchanged, more: true }, 10)).toBe(0)
    expect(pauseAfter(before, { ...after, phase: 'on' }, unchanged, 10)).toBe(250)
    expect(pauseAfter(before, { ...after, eventsNext: 1 }, { ...unchanged, events: [event], next: 1 }, 10)).toBe(250)
    expect(pauseAfter(before, { ...after, serial: { blocks: [], next: 1 } }, unchanged, 10)).toBe(250)
    expect(pauseAfter(before, after, unchanged, 100)).toBe(900)
    expect(pauseAfter(before, after, unchanged, 900)).toBe(250)
    expect(pauseAfter(before, after, unchanged, 1100)).toBe(250)
  })
})

const marks = async () => ({ marks: [], events: 0 })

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
    const end = await follow({ session: initial(), signal: new AbortController().signal, marks,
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
    const end = await follow({ session: initial(), signal: new AbortController().signal, marks,
      poll: async () => { if (++calls <= 2) throw new Error('offline'); return answer({ phase: 'off' }) },
      onChange: state => changes.push(state.lost), wait: async ms => { pauses.push(ms) }, now: () => 0 })
    expect(end).toBe('ended')
    expect(pauses).toEqual([1000, 2000])
    expect(changes).toEqual([true, false])
  })

  it('returns gone for 404 and throws 401', async () => {
    const options = { session: initial(), signal: new AbortController().signal, marks, onChange: () => {}, wait: async () => {}, now: () => 0 }
    expect(await follow({ ...options, poll: async () => { throw new ApiError(404, 'missing') } })).toBe('gone')
    await expect(follow({ ...options, poll: async () => { throw new ApiError(401, 'auth') } })).rejects.toMatchObject({ status: 401 })
  })

  it('ignores an answer arriving after abort', async () => {
    const controller = new AbortController()
    let resolve!: (value: FirmwareLiveAnswer) => void
    const changes: unknown[] = []
    const result = follow({ session: initial(), signal: controller.signal, marks, poll: () => new Promise(done => { resolve = done }), onChange: state => changes.push(state), wait: async () => {}, now: () => 0 })
    controller.abort()
    resolve(answer({ phase: 'off' }))
    expect(await result).toBe('aborted')
    expect(changes).toEqual([])
  })

  it('stops on AbortError during a request or pause', async () => {
    const abortError = Object.assign(new Error('aborted'), { name: 'AbortError' })
    const options = { session: initial(), signal: new AbortController().signal, marks, onChange: () => {}, now: () => 0 }
    expect(await follow({ ...options, poll: async () => { throw abortError }, wait: async () => {} })).toBe('aborted')
    expect(await follow({ ...options, poll: async () => answer(), wait: async () => { throw abortError } })).toBe('aborted')
  })

  it('stops after the signal is aborted during a pause', async () => {
    const controller = new AbortController()
    let calls = 0
    const end = await follow({
      session: initial(), signal: controller.signal, marks,
      poll: async () => { calls++; return answer() },
      onChange: () => {}, wait: async () => { controller.abort() }, now: () => 0,
    })
    expect(end).toBe('aborted')
    expect(calls).toBe(1)
  })

  it('goes on from the last mark when it is far behind, and does not draw every answer', async () => {
    const cursors: number[] = []
    const changes: number[] = []
    let calls = 0
    await follow({
      session: { ...initial(), phase: 'on' }, signal: new AbortController().signal, now: () => 0, wait: async () => {},
      marks: async fromNs => ({ marks: [{ seq: 9000, at_ns: 9000, state: [] }], events: 9000 - fromNs }),
      poll: async cursor => {
        cursors.push(cursor.eventsAfter)
        const at_ns = cursor.eventsAfter + 1
        return ++calls <= 8 ? answer({ events: [{ at_ns, kind: 'pin' }], next: at_ns, more: true }) : answer({ phase: 'off', next: 9000 })
      },
      onChange: state => changes.push(state.eventsNext),
    })
    expect(cursors).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 9000])
    expect(changes).toEqual([1, 9000])
  })

  it('reads the rest of the events and of the text after the device is off', async () => {
    const text = (next: number) => ({ data: 'aA==', next, bytes: 3, truncated: false })
    const answers = [
      answer({ phase: 'off', events: [event], next: 1, more: true, serial: text(1) }),
      answer({ phase: 'off', events: [event], next: 2, serial: text(2) }),
      answer({ phase: 'off', next: 2, serial: text(3) }),
    ]
    const changes: LiveSession[] = []
    const pauses: number[] = []
    const end = await follow({ session: initial(), signal: new AbortController().signal, marks, now: () => 0,
      poll: async () => answers.shift()!, onChange: state => changes.push(state), wait: async ms => { pauses.push(ms) } })
    expect(end).toBe('ended')
    expect(answers).toEqual([])
    expect(changes.at(-1)).toMatchObject({ phase: 'off', eventsNext: 2, serial: { next: 3 } })
    expect(pauses).toEqual([])
  })

  it('ends after the device is off if nothing more comes, although there should be more', async () => {
    const changes: LiveSession[] = []
    let calls = 0
    const end = await follow({ session: initial(), signal: new AbortController().signal, marks, now: () => 0, wait: async () => {},
      poll: async () => {
        if (++calls > 5) throw new ApiError(404, 'asked too often')
        return answer({ phase: 'off', events: calls < 3 ? [event] : [], next: Math.min(calls, 2), more: true, serial: { data: '', next: 0, bytes: 9, truncated: false } })
      },
      onChange: state => changes.push(state) })
    expect(end).toBe('ended')
    expect(calls).toBe(3)
    expect(changes.at(-1)).toMatchObject({ phase: 'off', eventsNext: 2 })
  })

  it('reads on in sequence if the server has no marks', async () => {
    const cursors: number[] = []
    const lost: boolean[] = []
    const end = await follow({
      session: { ...initial(), phase: 'on' }, signal: new AbortController().signal, now: () => 0, wait: async () => {},
      marks: async () => { throw new ApiError(404, 'no such route') },
      poll: async cursor => {
        cursors.push(cursor.eventsAfter)
        const next = cursor.eventsAfter + 1
        return answer({ phase: next < 12 ? 'on' : 'off', events: [event], next, more: next < 12 })
      },
      onChange: state => lost.push(state.lost),
    })
    expect(end).toBe('ended')
    expect(cursors).toEqual(Array.from({ length: 12 }, (_, index) => index))
    expect(lost).not.toContain(true)
  })

  it('says that nobody is signed in if the marks say so', async () => {
    await expect(follow({
      session: { ...initial(), phase: 'on' }, signal: new AbortController().signal, now: () => 0, wait: async () => {}, onChange: () => {},
      marks: async () => { throw new ApiError(401, 'auth') },
      poll: async cursor => answer({ events: [event], next: cursor.eventsAfter + 1, more: cursor.eventsAfter < 20, phase: cursor.eventsAfter < 20 ? 'on' : 'off' }),
    })).rejects.toMatchObject({ status: 401 })
  })
})
