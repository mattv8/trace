import type { HumanIoPart } from './firmwareLive'
import { ApiError, isUnreachable } from './api'

export const MIN_HOLD_MS = 250
export type Presser = { press(part: HumanIoPart): void; release(ref: string): void; releaseAll(): void; dispose(): void }
type Press = { gpio: number; active: 0 | 1; released: 0 | 1; answered?: number; failed?: boolean }

export function createPresser(options: {
  send(gpio: number, level: 0 | 1): Promise<unknown>
  onChange(pressed: ReadonlySet<string>): void
  onError(error: unknown): void
  wait?(ms: number): Promise<void>
  now?(): number
}): Presser {
  const held = new Map<string, Press>()
  const wait = options.wait ?? (ms => new Promise<void>(resolve => setTimeout(resolve, ms)))
  const now = options.now ?? Date.now
  let disposed = false
  let queue = Promise.resolve()
  const notify = () => { if (!disposed) options.onChange(new Set(held.keys())) }
  const enqueue = (action: () => Promise<void>) => { queue = queue.then(action) }
  const releaseHeld = (ref: string) => {
    const entry = held.get(ref)
    if (!entry) return
    held.delete(ref)
    notify()
    enqueue(async () => {
      if (entry.failed || entry.answered === undefined) return
      const remaining = MIN_HOLD_MS - (now() - entry.answered)
      if (remaining > 0) await wait(remaining)
      try {
        await options.send(entry.gpio, entry.released)
      } catch {
        await wait(MIN_HOLD_MS)
        try { await options.send(entry.gpio, entry.released) } catch (error) { if (!disposed) options.onError(error) }
      }
    })
  }
  return {
    press(part) {
      if (disposed || held.has(part.ref) || part.gpio == null || part.active == null || part.released == null) return
      const entry: Press = { gpio: part.gpio, active: part.active, released: part.released }
      held.set(part.ref, entry)
      notify()
      enqueue(async () => {
        if (disposed) return
        try {
          await options.send(entry.gpio, entry.active)
          entry.answered = now()
        } catch (error) {
          entry.failed = error instanceof ApiError && !isUnreachable(error)
          entry.answered = now()
          if (!entry.failed && held.get(part.ref) === entry) releaseHeld(part.ref)
          if (!disposed) {
            if (held.get(part.ref) === entry) { held.delete(part.ref); notify() }
            options.onError(error)
          }
        }
      })
    },
    release(ref) { if (!disposed) releaseHeld(ref) },
    releaseAll() { if (!disposed) for (const ref of [...held.keys()]) releaseHeld(ref) },
    dispose() {
      if (disposed) return
      disposed = true
      for (const ref of [...held.keys()]) releaseHeld(ref)
    },
  }
}
