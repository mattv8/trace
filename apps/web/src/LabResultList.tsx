import type { ReactNode } from 'react'
import type { LabResultSummary } from './lab'
import type { HintFocusHandlers } from './boardHint'
import { fieldWords, groupResults, resultBadges, resultTitle } from './labResults'
import { relativeTime } from './labRuns'
import { MetaRow } from './MetaRow'
import { RevisionText, type RevisionMeta } from './RevisionSelect'

type Props = {
  revisionMeta?: RevisionMeta
  results: LabResultSummary[]
  revision: string
  selected: string
  fresh: Set<string>
  loading: boolean
  error: string
  unsupported: boolean
  /** Only general circuits have fields. */
  showsFields?: boolean
  onSelect: (id: string) => void
  /** Marks on the board what a result is about, while the pointer or the focus is on its row. */
  rowHintProps?: (result: LabResultSummary) => HintFocusHandlers | undefined
  onRetry: () => void
  /** There are simulations that are not a result yet. */
  hasRuns?: boolean
  /** The simulations that are not a result yet, above the results. */
  children?: ReactNode
}

const SOURCE_SHORT = { page: 'Page', agent: 'Agent', cli: 'Command line' }

export function LabResultList({ results, revision, revisionMeta, selected, fresh, loading, error, unsupported, showsFields = false, onSelect, rowHintProps, onRetry, hasRuns = false, children }: Props) {
  if (unsupported && !results.length && !loading && !error) return null
  const groups = groupResults(results, revision)
  const now = new Date()
  const row = (result: LabResultSummary, older: boolean) => <button type="button" className="record lab-result-row" data-lab-result={result.id} data-result-purpose={result.purpose ?? 'release'} key={result.id} aria-current={selected === result.id} onClick={() => onSelect(result.id)} {...rowHintProps?.(result)}>
    <span className="lab-result-title">
      <span>{resultTitle(result)}</span>
      {fresh.has(result.id) && <span className="badge" data-status="info" data-variant="tag">New</span>}
    </span>
    <span className="lab-result-meta">
      <span className="lab-result-badges">
        {resultBadges(result).map(badge => <span key={badge.word} className="badge" data-status={badge.tone} data-variant={badge.variant}>{badge.word}</span>)}
        {showsFields && <span className="muted">{fieldWords(result)}</span>}
        {older && <span className="muted"><RevisionText meta={revisionMeta} revision={result.revision} /></span>}
      </span>
      <span className="muted lab-result-origin"><MetaRow items={[<span className="lab-result-source">{SOURCE_SHORT[result.source]}</span>, relativeTime(result.created, now)]} /></span>
    </span>
  </button>
  return <nav id="lab-result-list" className="panel lab-result-panel" aria-label="Simulation results">
    <div className="pane-header"><h3 id="lab-result-list-title" tabIndex={-1}>Simulation results</h3><span className="badge" data-status="neutral" data-variant="count">{results.length}</span></div>
    <div className="lab-result-scroll">
    {children}
    <h3 className="section-title">This revision</h3>
    {error && <div role="alert">{error} <button type="button" className="btn" data-variant="link" onClick={onRetry}>Retry</button></div>}
    {loading && !results.length ? <div className="empty-state" data-inline>Loading circuit results…</div> : !results.length && !error ? <div className="empty-state" data-inline>{hasRuns ? 'No results yet.' : 'No simulations yet. Run one here, or ask an agent.'}</div> : groups.current.length > 0 && <div id="lab-current-results" className="record-list lab-result-cards">{groups.current.map(item => row(item, false))}</div>}
    {!!groups.older.length && <details id="lab-older-results" open={groups.older.some(item => item.id === selected)}><summary>Older revisions ({groups.older.length})</summary><div className="record-list lab-result-cards">{groups.older.map(item => row(item, true))}</div></details>}
    </div>
  </nav>
}
