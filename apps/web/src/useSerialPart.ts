import { useEffect, useState } from 'react'
import type { createApi } from './api'
import { fromBase64 } from './labSerial'
import { partStart, partText, SERIAL_PART_BYTES } from './serialTail'

type Options = { api: ReturnType<typeof createApi>; name: string; runId: string; count: number }
type State = { key: string; text: string; problem: boolean }

/** The part of a long text to read, the last one until another is chosen. Nothing is loaded for a text of one part. */
export function useSerialPart({ api, name, runId, count }: Options): { part: number; text: string; isLoading: boolean; hasProblem: boolean; onPart(part: number): void } {
  const [chosen, setChosen] = useState({ runId, part: 0, attempt: 0 })
  const part = chosen.runId === runId && chosen.part ? Math.min(chosen.part, count) : count
  const key = JSON.stringify([runId, part, count, chosen.attempt])
  const [state, setState] = useState<State>({ key: '', text: '', problem: false })

  useEffect(() => {
    if (count <= 1) return
    const abort = new AbortController()
    api.firmwareSerialPage(name, runId, { after: partStart(part), limit: SERIAL_PART_BYTES }, abort.signal)
      .then(page => { if (!abort.signal.aborted) setState({ key, text: partText(part, fromBase64(page.data)), problem: false }) })
      .catch(() => { if (!abort.signal.aborted) setState(previous => ({ ...previous, key, problem: true })) })
    return () => abort.abort()
  }, [api, name, key])

  const isLoading = count > 1 && state.key !== key
  return { part, text: state.text, isLoading, hasProblem: !isLoading && state.problem, onPart: next => setChosen(previous => ({ runId, part: next, attempt: previous.attempt + 1 })) }
}
