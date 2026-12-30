import { useRef, useState, type ReactNode } from 'react'
import type { FirmwareEndings, FirmwareRun, FirmwareTimes } from './firmwareLive'
import { endedBadge, relativeTime, runTitle } from './labRuns'
import { MetaRow } from './MetaRow'
import { RevisionText, type RevisionMeta } from './RevisionSelect'
import './LabRuns.css'

type Props = {
  revisionMeta?: RevisionMeta
  /** Ended ones. */
  runs: FirmwareRun[]; older: FirmwareRun[]
  times: Record<string, FirmwareTimes>; endings: FirmwareEndings; selected: string; fresh: ReadonlySet<string>; now: Date; onSelect(id: string): void
  limit: ReactNode
  hasOpenRuns: boolean
  namesDevice?: boolean
  hideEnded?: boolean
  /** The runs in progress. They stand above the ended ones, also while these are folded. */
  children: ReactNode
}

export function LabRuns({ runs, older, times, endings, selected, fresh, now, onSelect, limit, hasOpenRuns, children, revisionMeta, namesDevice = true, hideEnded = false }: Props) {
  const [expanded, setExpanded] = useState(false)
  const toggle = useRef<HTMLButtonElement>(null)
  const count = runs.length + older.length
  // Beside a run in progress it would be wrong to say that there are none.
  const showsEnded = count > 0 || !hasOpenRuns
  const showsCurrent = runs.length > 0 || !hasOpenRuns
  const selectedRun = [...runs, ...older].find(run => run.id === selected)
  // Closing the folded list hides the row that has the focus; `offsetParent` is null while the button itself is hidden.
  function choose(id: string) {
    setExpanded(false)
    if (toggle.current?.offsetParent) toggle.current.focus()
    onSelect(id)
  }
  function heading(run: FirmwareRun) {
    const badge = endedBadge(run, endings[run.id])
    return <span className="lab-run-row-heading">
      <span className={run.kind === 'qualification' ? 'mono' : undefined}>{runTitle(run)}</span>
      <span className="badge" data-status={badge.tone}>{badge.word}</span>
      {fresh.has(run.id) && <span className="badge" data-status="info" data-variant="tag">New</span>}
    </span>
  }
  function row(run: FirmwareRun, isOlder: boolean) {
    const time = times[run.id]
    const age = relativeTime(time?.finished ?? time?.started ?? time?.submitted, now)
    return <button key={run.id} type="button" className="list-row lab-run-row" data-firmware-run={run.id} aria-current={selected === run.id ? 'true' : undefined} onClick={() => choose(run.id)}>
      {heading(run)}
      <MetaRow items={[...(namesDevice ? [<span className="mono">{run.ref}</span>] : []), ...(isOlder ? [<span><RevisionText meta={revisionMeta} revision={run.revision} /></span>] : []), ...(age ? [age] : [])]} />
    </button>
  }
  return <section id="firmware-run-list" className="panel" aria-label="Firmware runs">
    <div className="pane-header lab-runs-header"><h3>Runs</h3>{!hideEnded && showsEnded && <span className="badge" data-status="neutral" data-variant="count">{count}</span>}</div>
    {limit}
    <div className="lab-run-scroll">
    {children}
    {!hideEnded && showsEnded && <>
    <div className="lab-run-list-toggle" data-run-list-toggle>
      {selectedRun ? heading(selectedRun) : !count ? <span>No runs yet.</span> : <span />}
      <button ref={toggle} type="button" className="btn" data-variant="secondary" aria-expanded={expanded} aria-controls="firmware-run-list-items" onClick={() => setExpanded(!expanded)}>Runs ({count})</button>
    </div>
    <div id="firmware-run-list-items" className="lab-run-list-items" data-expanded={expanded}>
    {showsCurrent && <h3 className="section-title">This revision</h3>}
    {runs.length ? runs.map(run => row(run, false)) : showsCurrent && <p className="empty-state" data-inline>No runs yet.</p>}
    {!!older.length && <details id="firmware-older-runs" open={older.some(run => run.id === selected) || undefined}>
      <summary>Older revisions ({older.length})</summary>
      {older.map(run => row(run, true))}
    </details>}
    </div>
    </>}
    </div>
  </section>
}
