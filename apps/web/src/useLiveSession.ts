import { useEffect, useRef, useState } from 'react'
import { abortableWait } from './abortableWait'
import { ApiError } from './api'
import type { createApi } from './api'
import type { FirmwareRun } from './firmwareLive'
import { follow, goneSession, newSession } from './liveSession'
import type { LiveSession } from './liveSession'

type Options = { api: ReturnType<typeof createApi>; name: string; onUnauthorized(error: unknown): void }
type Busy = '' | 'on' | 'off' | 'restart'

export function useLiveSession({ api, name, onUnauthorized }: Options): {
  session: LiveSession | null
  busy: Busy
  problem: unknown
  powerOn(ref: string, revision: string): Promise<FirmwareRun | null>
  powerOff(): Promise<void>
  restart(): Promise<FirmwareRun | null>
  resume(run: { id: string; ref: string; revision: string }): void
} {
  const [session, setSession] = useState<LiveSession | null>(null)
  const [busy, setBusy] = useState<Busy>('')
  const [problem, setProblem] = useState<unknown>(null)
  const current = useRef<LiveSession | null>(null)
  const controller = useRef<AbortController | null>(null)
  const action = useRef<Busy>('')
  const generation = useRef(0)
  const mounted = useRef(false)
  const context = useRef({ api, name, onUnauthorized })
  context.current = { api, name, onUnauthorized }
  const listeners = useRef(new Set<() => void>())

  function notify() { listeners.current.forEach(listener => listener()) }
  function valid(version: number) {
    return mounted.current && generation.current === version && context.current.api === api && context.current.name === name
  }
  function cancel() {
    generation.current++
    controller.current?.abort()
    controller.current = null
    notify()
  }
  function publish(value: LiveSession) {
    current.current = value
    setSession(value)
    notify()
  }
  function startFollowing(run: { id: string; ref: string; revision: string }) {
    cancel()
    const version = generation.current
    const abort = new AbortController()
    controller.current = abort
    const start = newSession(run)
    publish(start)
    void follow({
      session: start, signal: abort.signal,
      poll: (cursor, signal) => api.firmwareLivePoll(name, run.id, cursor, signal),
      marks: (fromNs, signal) => api.firmwareMarks(name, run.id, { fromNs, toNs: Number.MAX_SAFE_INTEGER }, signal),
      onChange: value => { if (valid(version)) publish(value) },
      wait: abortableWait, now: Date.now,
    }).then(result => {
      if (valid(version)) {
        if (result === 'gone' && current.current) publish(goneSession(current.current))
        controller.current = null
        notify()
      }
    }).catch(error => {
      if (valid(version)) {
        controller.current = null
        notify()
        if (error instanceof ApiError && error.status === 401) context.current.onUnauthorized(error)
      }
    })
  }
  function report(error: unknown, version: number) {
    if (!valid(version)) return
    if (error instanceof ApiError && error.status === 401) context.current.onUnauthorized(error)
    else setProblem(error)
  }
  function begin(next: Busy): number | null {
    if (!mounted.current || action.current) return null
    action.current = next
    setBusy(next)
    setProblem(null)
    return generation.current
  }
  function finish(version: number) {
    if (valid(version)) { action.current = ''; setBusy('') }
  }
  async function powerOn(ref: string, revision: string): Promise<FirmwareRun | null> {
    let version = begin('on')
    if (version === null) return null
    try {
      const run = await api.firmwareLive(name, { expected: revision, ref })
      if (!valid(version)) return null
      startFollowing(run)
      version = generation.current
      return run
    } catch (error) {
      report(error, version)
      return null
    } finally {
      finish(version)
    }
  }
  async function powerOff(): Promise<void> {
    const version = begin('off')
    if (version === null) return
    try {
      if (current.current && current.current.phase !== 'off') await api.firmwareStop(name, current.current.runId)
    } catch (error) { report(error, version) } finally { finish(version) }
  }
  function waitForOff(version: number): Promise<void> {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => finishWait(new Error('Timed out waiting for the session to stop.')), 10000)
      function finishWait(error?: Error) {
        clearTimeout(timer)
        listeners.current.delete(check)
        if (error) reject(error); else resolve()
      }
      function check() {
        if (!valid(version)) finishWait(new DOMException('Aborted', 'AbortError'))
        else if (current.current?.phase === 'off') finishWait()
        else if (!controller.current) finishWait(new Error('Session polling stopped before the session ended.'))
      }
      listeners.current.add(check)
      check()
    })
  }
  async function restart(): Promise<FirmwareRun | null> {
    let version = begin('restart')
    if (version === null) return null
    const previous = current.current
    try {
      if (!previous) return null
      if (previous.phase !== 'off') {
        await api.firmwareStop(name, previous.runId)
        if (!valid(version)) return null
        await waitForOff(version)
      }
      if (!valid(version)) return null
      const run = await api.firmwareLive(name, { expected: previous.revision, ref: previous.ref })
      if (!valid(version)) return null
      startFollowing(run)
      version = generation.current
      return run
    } catch (error) {
      report(error, version)
      return null
    } finally {
      finish(version)
    }
  }
  function resume(run: { id: string; ref: string; revision: string }) {
    if (!mounted.current || action.current || (controller.current && current.current?.runId === run.id)) return
    startFollowing(run)
  }
  useEffect(() => {
    mounted.current = true
    current.current = null
    action.current = ''
    setSession(null); setBusy(''); setProblem(null)
    return () => { mounted.current = false; cancel() }
  }, [api, name])

  return { session, busy, problem, powerOn, powerOff, restart, resume }
}
