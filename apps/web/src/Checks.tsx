import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { CopyButton } from './CopyButton'
import { ReviewHandoff, ReviewPanel, ReviewSummary } from './EngineeringReview.tsx'
import { MetaRow } from './MetaRow'
import { ResizeHandle } from './ResizeHandle'
import { designNotesBounds } from './panelSizes'
import { useResizablePane } from './useResizablePane'
import type { PackageView } from './package'
import type { EngineeringReviewState } from './useEngineeringReview'
import type { Finding } from './types'
import { BoardCandidatesLoader, type BoardCandidate } from './BoardCandidates'
import './Checks.css'

type Severity = 'all' | Finding['severity']
type ChecksMode = 'review' | 'findings'
const filters = [
  ['all', 'All'], ['error', 'Errors'], ['warning', 'Warnings'], ['info', 'Info'],
] as const
const modes = [['review', 'Review'], ['findings', 'Findings']] as const

interface ChecksProps {
  groups: { finding: Finding; count: number }[]
  notes?: string[]
  revision?: string
  candidateSource?: { project: string; load: (project: string, revision: string) => Promise<BoardCandidate[]> }
  pkg: PackageView | null
  review: EngineeringReviewState
  busy: boolean
  running: boolean
  readOnly?: boolean
  initialMode?: ChecksMode
  onRun: () => void
  onPackage: () => void
  onSelect: (ref: string) => void
}

const severityOrder: Record<Finding['severity'], number> = { error: 0, warning: 1, info: 2 }

export function summarizeRules(items: { finding: Finding; count: number }[]): { code: string; severity: Finding['severity']; uniqueCount: number }[] {
  const summaries = new Map<string, { code: string; severity: Finding['severity']; uniqueCount: number }>()
  for (const { finding } of items) {
    const summary = summaries.get(finding.code)
    if (summary) {
      summary.uniqueCount++
      if (severityOrder[finding.severity] < severityOrder[summary.severity]) summary.severity = finding.severity
    } else {
      summaries.set(finding.code, { code: finding.code, severity: finding.severity, uniqueCount: 1 })
    }
  }
  return [...summaries.values()].sort((a, b) => severityOrder[a.severity] - severityOrder[b.severity] || b.uniqueCount - a.uniqueCount || a.code.localeCompare(b.code))
}

export function Checks({ groups, notes, revision, candidateSource, pkg, review, busy, running, readOnly = false, initialMode = 'review', onRun, onPackage, onSelect }: ChecksProps) {
  const [mode, setMode] = useState<ChecksMode>(initialMode)
  const [query, setQuery] = useState('')
  const [severity, setSeverity] = useState<Severity>('all')
  const [selectedRule, setSelectedRule] = useState('')
  const [rulesExpanded, setRulesExpanded] = useState(false)
  const [notesOpen, setNotesOpen] = useState(false)
  const [handoffOpen, setHandoffOpen] = useState(false)
  const panelRef = useRef<HTMLElement>(null)
  const toolbarRef = useRef<HTMLDivElement>(null)
  const notesSummaryRef = useRef<HTMLElement>(null)
  const handoffRef = useRef<HTMLPreElement>(null)
  const findingsSwitch = useRef<HTMLButtonElement>(null)
  /** Heights of the panels above the notes that keep their height. */
  const keptHeights = () => [panelRef.current?.querySelector<HTMLElement>('#checks-summary'), toolbarRef.current, panelRef.current?.querySelector<HTMLElement>('#board-candidates'), panelRef.current?.querySelector<HTMLElement>('#board-candidates-error'), panelRef.current?.querySelector<HTMLElement>('#checks-handoff')]
    .map(element => element?.offsetHeight ?? 0).filter(height => height > 0)
  const measureKey = JSON.stringify([notesOpen, mode, review.status, review.review !== null, handoffOpen, running])
  const notesSplit = useResizablePane({ id: 'design-notes-resize', unit: 'pixels', invert: true, enabled: Boolean(notes?.length) && notesOpen, containerRef: panelRef, observeRef: toolbarRef, measureKey, measureCurrent: () => panelRef.current?.querySelector('#design-notes .details-panel-body')?.getBoundingClientRect().height ?? 0, measureBounds: () => designNotesBounds({ panelHeight: panelRef.current?.clientHeight ?? 0, keptHeights: keptHeights(), notesSummaryHeight: notesSummaryRef.current?.offsetHeight ?? 35, viewportWidth: window.innerWidth }) })
  const scroll = useRef<HTMLDivElement>(null)
  const ruleToggleRef = useRef<HTMLButtonElement>(null)
  const chooseRule = (rule: string) => {
    setSelectedRule(rule)
    setRulesExpanded(false)
    if (ruleToggleRef.current?.offsetParent) ruleToggleRef.current.focus()
  }
  const chooseMode = (next: ChecksMode, switchButton?: HTMLElement) => {
    setMode(next)
    panelRef.current?.scrollTo?.({ top: 0 })
    switchButton?.focus()
  }
  const showFindings = () => chooseMode('findings', findingsSwitch.current ?? undefined)
  useEffect(() => { scroll.current?.scrollTo(0, 0) }, [query, severity, selectedRule])
  const search = query.trim().toLowerCase()
  const matches = groups.filter(({ finding }) =>
    [finding.code, finding.message, finding.ref].some(text => text?.toLowerCase().includes(search)))
  const totals = { all: matches.length, error: 0, warning: 0, info: 0 }
  for (const { finding } of matches) totals[finding.severity]++
  const visible = matches.filter(({ finding }) => severity === 'all' || finding.severity === severity)
  const rules = summarizeRules(visible)
  const activeRule = selectedRule && rules.some(rule => rule.code === selectedRule) ? selectedRule : ''
  const shownFindings = activeRule ? visible.filter(group => group.finding.code === activeRule) : visible
  const occurrences = shownFindings.reduce((total, group) => total + group.count, 0)
  const showReports = shownFindings.some(group => group.count > 1)
  const filtered = severity !== 'all' || !!search || !!activeRule
  const openCount = review.review ? review.review.items.filter(item => item.state === 'open').length : null
  const modeCounts: Record<ChecksMode, number | null> = { review: openCount, findings: groups.length }

  return <section id="checks-panel" ref={panelRef} className="page" data-ground="desk" aria-labelledby="checks-title" data-notes-resized={notesSplit.hasCustomSize || undefined} style={notesSplit.hasCustomSize ? { '--checks-notes-height': `${notesSplit.value}px` } as CSSProperties : undefined}>
    <h2 id="checks-title" className="page-title sr-only" tabIndex={-1}>Checks</h2>
    <ReviewSummary review={review} pkg={pkg} running={running} onShowFindings={showFindings} onPackage={onPackage} />
    <div id="checks-toolbar" ref={toolbarRef} className="panel checks-toolbar-panel">
      <div id="checks-mode" className="segmented" role="group" aria-label="Checks view">
        {modes.map(([value, label]) => <button type="button" key={value} ref={value === 'findings' ? findingsSwitch : undefined} data-checks-mode={value} aria-pressed={mode === value} onClick={event => chooseMode(value, event.currentTarget)}>
          {`${label} `}{modeCounts[value] !== null && <span>{modeCounts[value]}</span>}
        </button>)}
      </div>
      {mode === 'findings' && groups.length > 0 && <>
      <div id="checks-filters" className="segmented scroll-quiet" role="group" aria-label="Filter by severity">
        {filters.map(([value, label]) => (value === 'all' || severity === value || groups.some(({ finding }) => finding.severity === value)) &&
          <button type="button" key={value} aria-pressed={severity === value} onClick={() => setSeverity(value)}>
            {label} <span>{totals[value]}</span>
          </button>)}
      </div>
      <input className="field-control checks-search" type="search" aria-label="Search findings" placeholder="Search findings…" value={query} onChange={event => setQuery(event.target.value)} />
      <span id="checks-count" className="muted num" role="status"><MetaRow items={[
        `${filtered ? `${shownFindings.length} of ${groups.length}` : shownFindings.length} unique`,
        `${occurrences} ${occurrences === 1 ? 'report' : 'reports'}`,
      ]} /></span>
      </>}
      <div className="checks-toolbar-actions">
        {mode === 'review' && review.review && <CopyButton target="handoff" name="for this revision" idleLabel="Copy handoff" text={review.review.handoff} source={handoffRef} />}
        <button className="btn" data-variant="secondary" type="button" disabled={busy || running || readOnly} aria-describedby={readOnly ? 'checks-read-only' : undefined} onClick={onRun}>{running ? 'Running…' : 'Run checks'}</button>
      </div>
      {readOnly && <p id="checks-read-only" className="muted checks-readonly-note">Viewers cannot run checks.</p>}
    </div>
    {candidateSource && revision && <BoardCandidatesLoader project={candidateSource.project} revision={revision} load={candidateSource.load} />}
    <div id="checks-findings-panel" className="panel checks-findings-panel">
      {mode === 'review' ? <ReviewPanel review={review} onOpenRef={onSelect} onShowFindings={showFindings} />
        : visible.length > 0 ? <>
        <div className="checks-rule-toggle" data-rule-list-toggle>
          <span>{activeRule || 'All rules'}</span>
          <button ref={ruleToggleRef} type="button" className="btn" data-variant="secondary" aria-expanded={rulesExpanded} aria-controls="checks-rules" onClick={() => setRulesExpanded(!rulesExpanded)}>Rules ({rules.length})</button>
        </div>
        <div id="checks-master-detail" className="checks-master-detail">
          <nav id="checks-rules" className="checks-rules" aria-label="Finding rules" data-expanded={rulesExpanded}>
            <button type="button" className="list-row checks-rule-row" data-rule-filter="all" aria-current={activeRule === '' ? 'true' : undefined} onClick={() => chooseRule('')}><span>All rules</span><span className="badge" data-status="neutral" data-variant="count">{visible.length}</span></button>
            {rules.map(rule => <button key={rule.code} type="button" className="list-row checks-rule-row" data-rule-filter={rule.code} aria-current={activeRule === rule.code ? 'true' : undefined} onClick={() => chooseRule(activeRule === rule.code ? '' : rule.code)}><span className="checks-rule-name"><span className="checks-rule-dot" data-severity={rule.severity} aria-hidden="true" /><span className="mono">{rule.code}</span></span><span className="badge" data-status={rule.severity === 'error' ? 'fail' : rule.severity} data-variant="count">{rule.uniqueCount}</span></button>)}
          </nav>
          <div id="checks-scroll" ref={scroll} tabIndex={0} role="region" aria-label="Check results">
            <table id="finding-table" className="data-table">
        <caption className="sr-only">Design and job findings for this revision. Identical findings share a row.</caption>
        <thead><tr>{['Severity', 'Rule', 'Message', ...(showReports ? ['Reports'] : [])].map(title => <th scope="col" key={title}>{title}</th>)}</tr></thead>
        <tbody id="finding-list">
          {shownFindings.map(({ finding: { code, severity, message, ref }, count }) =>
            <tr className="finding" data-finding-code={code} data-severity={severity} key={JSON.stringify([severity, code, message, ref])}>
              <td className="finding-severity"><span className="badge" data-status={severity === 'error' ? 'fail' : severity}>{severity[0].toUpperCase() + severity.slice(1)}</span></td>
              <td className="mono finding-rule">{code}</td>
              <td className="finding-body"><div className="finding-message">{message}{ref && <button className="btn mono finding-ref" data-variant="link" type="button" onClick={() => onSelect(ref)} aria-label={`Show ${ref} on PCB`}>{ref} ↗</button>}</div></td>
              {showReports && <td className="num finding-reports">{count > 1 && `×${count}`}</td>}
            </tr>)}
        </tbody>
            </table>
          </div>
        </div>
      </> : <div id="checks-scroll" ref={scroll} tabIndex={0} role="region" aria-label="Check results">
        {groups.length ? <p className="empty-state" data-inline>No findings match these filters. <button className="btn" data-variant="link" type="button" onClick={() => { setSeverity('all'); setQuery(''); setSelectedRule('') }}>Clear filters</button></p>
          : <p className="empty-state" data-inline>{running ? 'Checking this revision…' : 'No findings to show. Run checks to validate this revision.'}</p>}
      </div>}
    </div>
    {mode === 'review' && review.review && <ReviewHandoff handoff={review.review.handoff} textRef={handoffRef} open={handoffOpen} onToggle={setHandoffOpen} />}
    {Boolean(notes?.length) && notesOpen && notesSplit.active && <ResizeHandle id="design-notes-resize" controls="design-notes" direction="vertical" ariaLabel="Resize findings and Board notes" value={notesSplit.value} defaultValue={notesSplit.defaultValue} min={notesSplit.min} max={notesSplit.max} valueUnit="pixels" onResize={notesSplit.onResize} onResizeTo={notesSplit.onResizeTo} onResizeEnd={notesSplit.onResizeEnd} onResizeCancel={notesSplit.onResizeCancel} onResizeReset={notesSplit.onResizeReset} flexGutter />}
    {!!notes?.length && <details id="design-notes" className="details-panel" onToggle={event => setNotesOpen(event.currentTarget.open)}>
      <summary ref={notesSummaryRef}>Board notes <span className="badge" data-status="neutral" data-variant="count">{notes.length}</span></summary>
      <div className="details-panel-body">
        <p className="muted design-notes-intro">{revision
          ? <>Facts about the board, saved with revision <span className="mono">{revision.slice(0, 12)}</span>. They change only when the design changes.</>
          : 'Facts about the board, saved with each revision. They change only when the design changes.'}</p>
        <ul className="design-notes-list">{notes.map((note, index) => <li className="design-note-card" key={`${index}:${note}`}>{note}</li>)}</ul>
      </div>
    </details>}
  </section>
}
