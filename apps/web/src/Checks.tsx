import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { MetaRow } from './MetaRow'
import { ResizeHandle } from './ResizeHandle'
import { designNotesBounds } from './panelSizes'
import { useResizablePane } from './useResizablePane'
import type { Finding, RoutedPathResult } from './types'
import type { packageStateBadge } from './package'
import { formatMmPair, RoutePair, RoutedReturn, routeReasonText } from './routedPathUi'
import './Checks.css'

type Severity = 'all' | Finding['severity']
const filters = [
  ['all', 'All'], ['error', 'Errors'], ['warning', 'Warnings'], ['info', 'Info'],
] as const

interface ChecksProps {
  groups: { finding: Finding; count: number }[]
  notes?: string[]
  revision?: string
  submission?: ReturnType<typeof packageStateBadge>
  busy: boolean
  running: boolean
  readOnly?: boolean
  onRun: () => void
  onPackage: () => void
  onSelect: (ref: string) => void
  /** Shows a routed path on Layout. Only the finding's own revision can be shown. */
  onShowRoute: (route: RoutedPathResult) => void
  onChooseRevision?: (revision: string) => void
}

const severityOrder: Record<Finding['severity'], number> = { error: 0, warning: 1, info: 2 }

/** Whether a route has copper to draw, on its supply side or its return side. */
function hasRouteCopper(route: RoutedPathResult): boolean {
  const back = route.return_path.status === 'reported' ? route.return_path.geometry : null
  return !!route.geometry?.segments.length || !!back?.segments.length
}

function RouteBadge({ fail }: { fail: boolean }) {
  return <span className="badge" data-status={fail ? 'fail' : 'pass'}>{fail ? 'Fail' : 'Pass'}</span>
}

/** The supply route in words: a limit per measure, or why it could not be measured. */
function SupplyRoute({ route }: { route: RoutedPathResult }) {
  if (route.status === 'unknown') return <><span className="badge" data-status="warning">Not verified</span> <span>{routeReasonText(route.reason)}</span></>
  const lengthFail = route.length_mm !== null && route.length_mm > route.limits.max_length_mm
  const length = route.length_mm === null ? null : formatMmPair(route.length_mm, route.limits.max_length_mm)
  const viasFail = route.via_count !== null && route.via_count > route.limits.max_vias
  const vias = `${route.via_count} ${route.via_count === 1 ? 'via' : 'vias'}, limit ${route.limits.max_vias}`
  return <MetaRow items={[
    ...(length ? [<><RouteBadge fail={lengthFail} /> <span>{`${length[0]} mm routed, limit ${length[1]} mm`}</span></>] : []),
    <><RouteBadge fail={viasFail} /> <span>{vias}</span></>,
  ]} />
}

/** One routed-path finding: its pads, the supply and return summaries, and the action to show it on Layout. */
function RouteSummary({ route, revision, onShow, onChooseRevision }: { route: RoutedPathResult; revision?: string; onShow: (route: RoutedPathResult) => void; onChooseRevision?: (revision: string) => void }) {
  const stale = revision !== undefined && route.revision !== revision
  const label = `Show route ${route.from_pad} to ${route.to_pad} on Layout`
  return <div className="route-summary" data-route-summary={route.rule_id}>
    <p className="route-pair"><MetaRow items={[
      <RoutePair from={route.from_pad} to={route.to_pad} />,
      <span className="mono muted">{route.rule_id}</span>,
    ]} /></p>
    <dl className="kv route-kv">
      <dt>Supply route</dt><dd><SupplyRoute route={route} /></dd>
      <dt>Return path</dt><dd><RoutedReturn path={route.return_path} /></dd>
    </dl>
    <p className="route-action">
      {!hasRouteCopper(route) ? <span className="muted">No routed copper between these pads.</span>
        : stale ? route.revision ? <span className="muted">From revision {route.revision.slice(0, 12)}. {onChooseRevision ? <button className="btn" data-variant="link" type="button" onClick={() => onChooseRevision(route.revision!)}>Switch to {route.revision.slice(0, 12)}</button> : 'Switch to it to show the route.'}</span> : <span className="muted">Revision unavailable. Cannot show this route.</span>
        : <button className="btn" data-variant="link" type="button" data-route-action="show" aria-label={label} onClick={() => onShow(route)}>Show route ↗</button>}
    </p>
  </div>
}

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

export function Checks({ groups, notes, revision, submission, busy, running, readOnly = false, onRun, onPackage, onSelect, onShowRoute, onChooseRevision }: ChecksProps) {
  const [query, setQuery] = useState('')
  const [severity, setSeverity] = useState<Severity>('all')
  const [selectedRule, setSelectedRule] = useState('')
  const [rulesExpanded, setRulesExpanded] = useState(false)
  const [notesOpen, setNotesOpen] = useState(false)
  const panelRef = useRef<HTMLElement>(null)
  const toolbarRef = useRef<HTMLDivElement>(null)
  const summaryRef = useRef<HTMLElement>(null)
  const notesSplit = useResizablePane({ id: 'design-notes-resize', unit: 'pixels', invert: true, enabled: Boolean(notes?.length) && notesOpen, containerRef: panelRef, observeRef: toolbarRef, measureKey: notesOpen, measureCurrent: () => panelRef.current?.querySelector('#design-notes .details-panel-body')?.getBoundingClientRect().height ?? 0, measureBounds: () => designNotesBounds({ panelHeight: panelRef.current?.clientHeight ?? 0, toolbarHeight: toolbarRef.current?.offsetHeight ?? 0, summaryHeight: summaryRef.current?.offsetHeight ?? 35, viewportWidth: window.innerWidth }) })
  const scroll = useRef<HTMLDivElement>(null)
  const ruleToggleRef = useRef<HTMLButtonElement>(null)
  const chooseRule = (rule: string) => {
    setSelectedRule(rule)
    setRulesExpanded(false)
    if (ruleToggleRef.current?.offsetParent) ruleToggleRef.current.focus()
  }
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

  return <section id="checks-panel" ref={panelRef} className="page" data-ground="desk" aria-labelledby="checks-title" data-notes-resized={notesSplit.hasCustomSize || undefined} style={notesSplit.hasCustomSize ? { '--checks-notes-height': `${notesSplit.value}px` } as CSSProperties : undefined}>
    <h2 id="checks-title" className="page-title sr-only" tabIndex={-1}>Checks</h2>
    <div id="checks-toolbar" ref={toolbarRef} className="panel checks-toolbar-panel">
      {groups.length > 0 && <>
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
        {submission && <p id="checks-package-status" className="muted">Package <span className="badge" data-status={submission.tone}>{submission.word}</span> <button className="btn" data-variant="link" type="button" onClick={onPackage}>View package</button></p>}
        <button className="btn" data-variant="secondary" type="button" disabled={busy || running || readOnly} aria-describedby={readOnly ? 'checks-read-only' : undefined} onClick={onRun}>{running ? 'Running…' : 'Run checks'}</button>
      </div>
      {readOnly && <p id="checks-read-only" className="muted checks-readonly-note">Viewers cannot run checks.</p>}
    </div>
    <div id="checks-findings-panel" className="panel checks-findings-panel">
      {visible.length > 0 ? <>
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
          {shownFindings.map(({ finding, count }) => {
            const { code, severity, message, ref, routed_path: route } = finding
            const rule = route ? finding.rule_id ?? route.rule_id : undefined
            return <tr className="finding" data-finding-code={code} data-severity={severity} data-route-rule={rule} tabIndex={rule ? -1 : undefined} key={JSON.stringify([severity, code, message, ref, finding.rule_id ?? null])}>
              <td className="finding-severity"><span className="badge" data-status={severity === 'error' ? 'fail' : severity}>{severity[0].toUpperCase() + severity.slice(1)}</span></td>
              <td className="mono finding-rule">{code}</td>
              <td className="finding-body"><div className="finding-message">{message}{ref && <button className="btn mono finding-ref" data-variant="link" type="button" onClick={() => onSelect(ref)} aria-label={`Show ${ref} on PCB`}>{ref} ↗</button>}{route && <RouteSummary route={route} revision={revision} onShow={onShowRoute} onChooseRevision={onChooseRevision} />}</div></td>
              {showReports && <td className="num finding-reports">{count > 1 && `×${count}`}</td>}
            </tr>
          })}
        </tbody>
            </table>
          </div>
        </div>
      </> : <div id="checks-scroll" ref={scroll} tabIndex={0} role="region" aria-label="Check results">
        {groups.length ? <p className="empty-state" data-inline>No findings match these filters. <button className="btn" data-variant="link" type="button" onClick={() => { setSeverity('all'); setQuery(''); setSelectedRule('') }}>Clear filters</button></p>
          : <p className="empty-state" data-inline>{running ? 'Checking this revision…' : 'No findings to show. Run checks to validate this revision.'}</p>}
      </div>}
    </div>
    {Boolean(notes?.length) && notesOpen && notesSplit.active && <ResizeHandle id="design-notes-resize" controls="design-notes" direction="vertical" ariaLabel="Resize findings and Board notes" value={notesSplit.value} defaultValue={notesSplit.defaultValue} min={notesSplit.min} max={notesSplit.max} valueUnit="pixels" onResize={notesSplit.onResize} onResizeTo={notesSplit.onResizeTo} onResizeEnd={notesSplit.onResizeEnd} onResizeCancel={notesSplit.onResizeCancel} onResizeReset={notesSplit.onResizeReset} flexGutter />}
    {!!notes?.length && <details id="design-notes" className="details-panel" onToggle={event => setNotesOpen(event.currentTarget.open)}>
      <summary ref={summaryRef}>Board notes <span className="badge" data-status="neutral" data-variant="count">{notes.length}</span></summary>
      <div className="details-panel-body">
        <p className="muted design-notes-intro">{revision
          ? <>Facts about the board, saved with revision <span className="mono">{revision.slice(0, 12)}</span>. They change only when the design changes.</>
          : 'Facts about the board, saved with each revision. They change only when the design changes.'}</p>
        <ul className="design-notes-list">{notes.map((note, index) => <li className="design-note-card" key={`${index}:${note}`}>{note}</li>)}</ul>
      </div>
    </details>}
  </section>
}
