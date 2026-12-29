import { useEffect, useState } from 'react'

export interface BoardCandidate {
  id: string
  revision: string
  status: 'queued' | 'running' | 'ready' | 'partial' | 'failed'
  findings: { severity: string; code: string; message: string }[]
  changes: { moved: string[]; nets: string[]; added: unknown[]; removed: unknown[]; artwork?: string[]; enclosure?: boolean }
}

export function BoardCandidates({ candidates }: { candidates: BoardCandidate[] }) {
  if (!candidates.length) return null
  const shown = candidates.slice(0, 8)
  return <details id="board-candidates" className="details-panel">
    <summary>Proposed changes ({shown.length})</summary>
    <div className="details-panel-body">
      <p className="muted">These proposals are separate from the saved board and its findings.</p>
      {shown.map(candidate => <section key={candidate.id} data-board-candidate={candidate.id} className="board-candidate">
        <h3 className="mono" title={candidate.id}>{candidate.id.slice(0, 12)}</h3>
        <p className="board-candidate-line">Status: {candidate.status}</p>
        {(candidate.status === 'queued' || candidate.status === 'running') && <p className="board-candidate-line">Checks are pending.</p>}
        {candidate.status === 'failed' && <p className="board-candidate-line">Proposal checks failed.</p>}
        <p className="board-candidate-line">Moved: {candidate.changes.moved.join(', ') || 'None'}</p>
        <p className="board-candidate-line">Nets: {candidate.changes.nets.join(', ') || 'None'}</p>
        {!!candidate.changes.artwork?.length && <p className="board-candidate-line">Silkscreen: {candidate.changes.artwork.join(', ')}</p>}
        {candidate.changes.enclosure && <p className="board-candidate-line">Enclosure changed</p>}
        <p className="board-candidate-line">Added: {describe(candidate.changes.added)}</p>
        <p className="board-candidate-line">Removed: {describe(candidate.changes.removed)}</p>
        {candidate.findings.length > 0 && <ul data-candidate-findings={candidate.id}>
          {uniqueFindings(candidate.findings).map(([key, finding]) =>
            <li key={key} data-severity={finding.severity}>{finding.severity}: {finding.code} — {finding.message}</li>)}
        </ul>}
      </section>)}
    </div>
  </details>
}

function uniqueFindings(findings: BoardCandidate['findings']) {
  return Array.from(new Map(findings.map(item => [JSON.stringify([item.code, item.severity, item.message]), item])))
}

function changeText(value: unknown): string {
  if (Array.isArray(value)) {
    const [net, x, y, x2, y2, layer] = value
    if (value.length === 3) return `${net} via at (${x}, ${y}) mm`
    if (value.length === 6) return `${net} on ${layer} from (${x}, ${y}) to (${x2}, ${y2}) mm`
  }
  return typeof value === 'string' ? value : JSON.stringify(value) ?? String(value)
}

function describe(changes: unknown[]): string {
  const shown = changes.slice(0, 12).map(changeText).join('; ')
  return changes.length > 12 ? `${shown}; ${changes.length - 12} more` : shown || 'None'
}

const POLL_MS = 3000
const IDLE_POLL_MS = 15000
type LoaderProps = { project: string; revision: string; load: (project: string, revision: string) => Promise<BoardCandidate[]> }

export function BoardCandidatesLoader(props: LoaderProps) {
  return <CandidateResults key={`${props.project}\0${props.revision}`} {...props} />
}

function CandidateResults({ project, revision, load }: LoaderProps) {
  const [candidates, setCandidates] = useState<BoardCandidate[]>([])
  const [error, setError] = useState(false)
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let active = true
    let pending = false
    let generation = 0
    let timer: ReturnType<typeof setTimeout> | undefined
    async function refresh() {
      if (!active || document.hidden) return
      const request = ++generation
      try {
        const result = await load(project, revision)
        if (!active || request !== generation) return
        const current = result.filter(candidate => candidate.revision === revision).slice(0, 8)
        setCandidates(current)
        setError(false)
        pending = current.some(candidate => candidate.status === 'queued' || candidate.status === 'running')
      } catch {
        if (!active || request !== generation) return
        setError(true)
      }
      if (active && !document.hidden) timer = setTimeout(refresh, pending ? POLL_MS : IDLE_POLL_MS)
    }
    function visibilityChanged() {
      clearTimeout(timer)
      generation++
      if (!document.hidden) void refresh()
    }
    document.addEventListener('visibilitychange', visibilityChanged)
    void refresh()
    return () => { active = false; generation++; clearTimeout(timer); document.removeEventListener('visibilitychange', visibilityChanged) }
  }, [project, revision, load, retry])
  return <>
    <BoardCandidates candidates={candidates} />
    {error && <div id="board-candidates-error" className="banner" data-tone="error" role="alert">
      Could not refresh proposed changes. <button className="btn" data-variant="link" type="button" onClick={() => setRetry(value => value + 1)}>Retry</button>
    </div>}
  </>
}
