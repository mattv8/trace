import { useEffect, useRef, useState } from 'react'
import { abortableWait } from './abortableWait'
import { ApiError } from './api'
import type { createApi } from './api'
import type { RecordSource } from './pinRecord'
import { loadRun } from './runData'
import type { RunData } from './runData'

type Options = {
  api: ReturnType<typeof createApi>; name: string; runId: string; canReadSerial: boolean
  visible(): boolean; onUnauthorized(error: unknown): void
}
type State = { api: Options['api']; name: string; key: string; data: RunData | null; loading: boolean; problem: unknown }
type CacheEntry = { api: Options['api']; name: string; key: string; data: RunData }

export function recordSource(api: Options['api'], name: string, runId: string): RecordSource {
  return {
    after: cursor => api.firmwareTrace(name, runId, cursor),
    from: (ns, signal) => api.firmwareTraceFrom(name, runId, ns, signal),
    marks: (range, signal) => api.firmwareMarks(name, runId, range, signal),
  }
}

export function useFirmwareRun({ api, name, runId, canReadSerial, visible, onUnauthorized }: Options): {
  data: RunData | null; loading: boolean; problem: unknown; retry(): void
} {
  const cache = useRef<CacheEntry[]>([])
  const key = JSON.stringify([runId, canReadSerial])
  const [attempt, setAttempt] = useState(0)
  const [state, setState] = useState<State>({ api, name, key: '', data: null, loading: false, problem: null })
  const latest = useRef({ api, name, key, visible, onUnauthorized })
  latest.current = { api, name, key, visible, onUnauthorized }
  const active = useRef<AbortController | null>(null)
  const version = useRef(0)

  function retry() {
    active.current?.abort()
    version.current++
    cache.current = cache.current.filter(entry => entry.api !== api || entry.name !== name || entry.key !== key)
    setState({ api, name, key, data: null, loading: !!runId, problem: null })
    setAttempt(value => value + 1)
  }

  useEffect(() => {
    const abort = new AbortController()
    active.current = abort
    const currentVersion = ++version.current
    const valid = () => !abort.signal.aborted && version.current === currentVersion &&
      latest.current.api === api && latest.current.name === name && latest.current.key === key
    const cached = cache.current.find(entry => entry.api === api && entry.name === name && entry.key === key)?.data
    if (!runId || cached) {
      setState({ api, name, key, data: cached ?? null, loading: false, problem: null })
      return () => { abort.abort() }
    }
    setState({ api, name, key, data: null, loading: true, problem: null })
    void loadRun({
      id: runId, canReadSerial, signal: abort.signal,
      status: id => api.firmwareRunStatus(name, id),
      source: recordSource(api, name, runId),
      serial: { stored: id => api.firmwareSerial(name, id), page: (id, range, signal) => api.firmwareSerialPage(name, id, range, signal) },
      visible: () => latest.current.visible(),
      onChange: data => {
        if (!valid()) return
        if (data.complete) {
          cache.current = cache.current.filter(entry => entry.api !== api || entry.name !== name || entry.key !== key)
          cache.current.push({ api, name, key, data })
          if (cache.current.length > 10) cache.current.shift()
        }
        setState({ api, name, key, data, loading: false, problem: null })
      },
      onProblem: error => { if (valid()) setState(previous => ({ ...previous, problem: error })) },
      wait: abortableWait,
    }).catch(error => {
      if (!valid()) return
      setState(previous => ({ api, name, key, data: previous.api === api && previous.name === name && previous.key === key ? previous.data : null, loading: false, problem: error }))
      if (error instanceof ApiError && error.status === 401) latest.current.onUnauthorized(error)
    })
    return () => { abort.abort() }
  }, [api, name, runId, canReadSerial, key, attempt])

  const cached = runId ? cache.current.find(entry => entry.api === api && entry.name === name && entry.key === key)?.data : undefined
  const matching = state.key === key && state.api === api && state.name === name
  return {
    data: cached ?? (matching ? state.data : null),
    loading: cached ? false : matching ? state.loading : !!runId,
    problem: cached ? null : matching ? state.problem : null,
    retry,
  }
}
