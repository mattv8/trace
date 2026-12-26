import { useEffect, useState } from 'react'
import type { createApi } from './api'
import { fromBase64 } from './labSerial'
import type { SerialPages } from './LabSerial.tsx'
import { partRange, partText } from './serialTail'

type Options = { api: ReturnType<typeof createApi>; name: string; runId: string; count: number }
type Loaded = { runId: string; count: number; part: number; text: string }
type Request = { runId: string; part: number; attempt: number }

/** The number always names the text that is shown. Another part takes its place once it is loaded. */
export function shownPart({ loaded, wanted, runId, count }: { loaded: Loaded | null; wanted: number; runId: string; count: number }): { part: number; text: string; wanted: number | null } {
  const shown = loaded?.runId === runId && loaded.count === count ? loaded : null
  return { part: shown?.part ?? wanted, text: shown?.text ?? '', wanted: shown?.part === wanted ? null : wanted }
}

/** The part of a long text to read, the last one until another is chosen. Nothing is loaded for a text of one part. */
export function useSerialPart({ api, name, runId, count }: Options): { text: string; pages: SerialPages } {
  const [request, setRequest] = useState<Request>({ runId, part: 0, attempt: 0 })
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [failed, setFailed] = useState<Request | null>(null)
  const wanted = request.runId === runId && request.part ? Math.min(request.part, count) : count

  useEffect(() => {
    if (count <= 1) return
    const abort = new AbortController()
    api.firmwareSerialPage(name, runId, partRange(wanted), abort.signal)
      .then(page => { if (!abort.signal.aborted) setLoaded({ runId, count, part: wanted, text: partText(wanted, fromBase64(page.data)) }) })
      .catch(() => { if (!abort.signal.aborted) setFailed(request) })
    return () => abort.abort()
  }, [api, name, runId, wanted, count, request])

  const { text, ...shown } = shownPart({ loaded, wanted, runId, count })
  return { text, pages: { ...shown, count, hasProblem: failed === request, onPart: part => setRequest(({ attempt }) => ({ runId, part, attempt: attempt + 1 })) } }
}
