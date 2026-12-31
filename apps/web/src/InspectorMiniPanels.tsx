import { useState } from 'react'
import { buildDesignRows } from './designRows'
import type { SummaryPart } from './engineeringReview'
import type { Component, Finding, RoutedPathResult } from './types'
import './InspectorMiniPanels.css'

export interface InspectorChecksProps {
  kicadStatus: SummaryPart
  packageStatus: SummaryPart
  blockerCount: number
  errorCount: number
  groupedFindings: { finding: Finding; count: number }[]
  running: boolean
  hasRun: boolean
  viewedRevision: string
  selected: string
  onOpenStage: (stage: 'kicad' | 'package') => void
  onSelectInPlace: (ref: string, anchor: HTMLElement | null) => void
  onShowRoute: (route: RoutedPathResult) => void
}

export interface InspectorBomProps {
  components: Component[]
  selected: string
  onSelectInPlace: (ref: string, anchor: HTMLElement | null) => void
  onOpenBom: () => void
}

export function checksMiniSummary({ blockerCount, errorCount, groupedFindings, kicadStatus }: Pick<InspectorChecksProps, 'blockerCount' | 'errorCount' | 'groupedFindings' | 'kicadStatus'>) {
  const warningCount = groupedFindings.filter(item => item.finding.severity === 'warning').length
  const count = blockerCount || errorCount || warningCount
  const noun = blockerCount ? 'blocker' : errorCount ? 'error' : 'warning'
  const clean = kicadStatus.tone === 'pass' || kicadStatus.word === 'Clean'
  return <span className="badge" data-status={count ? (blockerCount || errorCount ? 'fail' : 'warning') : clean ? 'pass' : kicadStatus.tone}>{count ? `${count} ${noun}${count === 1 ? '' : 's'}` : clean ? 'KiCad clean' : kicadStatus.word}</span>
}

const severityOrder = { error: 0, warning: 1, info: 2 }
const severityTone = { error: 'fail', warning: 'warning', info: 'info' }

function hasRouteCopper(route: RoutedPathResult) {
  return !!route.geometry?.segments.length || (route.return_path.status === 'reported' && !!route.return_path.geometry.segments.length)
}

export function InspectorChecks({ kicadStatus, packageStatus, groupedFindings, running, hasRun, viewedRevision, selected, onOpenStage, onSelectInPlace, onShowRoute }: InspectorChecksProps) {
  const findings = [...groupedFindings].sort((a, b) => severityOrder[a.finding.severity] - severityOrder[b.finding.severity])
  const state = running ? 'Checking this revision…'
    : !hasRun && !findings.length ? 'Checks have not run for this revision.'
      : !findings.length && (kicadStatus.word === 'Clean' || kicadStatus.tone === 'pass') ? 'KiCad reported no findings.'
        : !findings.length ? kicadStatus.details.join(' ') || 'Check status unavailable.' : ''
  return <div className="inspector-mini">
    <div className="inspector-mini-status">
      {([{ id: 'checks', label: 'KiCad checks', status: kicadStatus, stage: 'kicad' }, { id: 'package', label: 'Release package', status: packageStatus, stage: 'package' }] as const).map(row =>
        <button type="button" className="list-row project-status-row" data-status-row={row.id} key={row.id} onClick={() => onOpenStage(row.stage)}>
          <span>{row.label}</span><span className="badge" data-status={row.status.tone}>{row.status.word}</span>
        </button>)}
    </div>
    {state && <p className="muted inspector-mini-note">{state}</p>}
    {findings.length > 0 && <div className="inspector-mini-findings">
      {findings.slice(0, 5).map(({ finding, count }) => <div className="inspector-mini-finding" data-mini-finding={`${finding.code}:${finding.ref ?? finding.rule_id ?? finding.message}`} key={`${finding.code}:${finding.ref ?? finding.rule_id ?? finding.message}`}>
        <div className="inspector-mini-finding-meta"><span className="badge" data-status={severityTone[finding.severity]}>{finding.severity[0].toUpperCase() + finding.severity.slice(1)}</span>{count > 1 && <span className="badge" data-variant="count" data-status={severityTone[finding.severity]}>{count}</span>}</div>
        <div className="inspector-mini-message" data-clamped={finding.severity !== 'error' || undefined} title={finding.severity !== 'error' ? finding.message : undefined}>{finding.message}</div>
        <div className="inspector-mini-actions">
          {finding.ref && <button type="button" className="btn mono" data-variant="link" aria-pressed={selected === finding.ref} onClick={event => onSelectInPlace(finding.ref!, event.currentTarget)}>{finding.ref}</button>}
          {finding.routed_path && hasRouteCopper(finding.routed_path) && (!finding.routed_path.revision || finding.routed_path.revision === viewedRevision) && <button type="button" className="btn" data-variant="link" onClick={() => onShowRoute(finding.routed_path!)}>Show route</button>}
        </div>
      </div>)}
    </div>}
    <button id="inspector-open-checks" type="button" className="btn" data-variant="link" onClick={() => onOpenStage('kicad')}>Open Checks{findings.length > 5 && ` (${findings.length - 5} more)`}</button>
  </div>
}

export function bomMiniSummary(components: Component[]): string {
  const rows = buildDesignRows('BOM', components)
  const totalParts = rows.reduce((sum, row) => sum + row.refs.length, 0)
  return totalParts ? `${rows.length} ${rows.length === 1 ? 'line' : 'lines'}, ${totalParts} ${totalParts === 1 ? 'part' : 'parts'}` : 'No parts'
}

export function InspectorBom({ components, selected, onSelectInPlace, onOpenBom }: InspectorBomProps) {
  const [filter, setFilter] = useState('')
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set())
  const rows = buildDesignRows('BOM', components)
  const query = filter.trim().toLocaleLowerCase()
  const matches = (text: string) => text.toLocaleLowerCase().includes(query)
  const visible = rows.filter(row => row.cells.slice(0, 3).some(matches) || row.refs.some(ref => matches(ref.label) || matches(ref.ref)))
  return <div className="inspector-mini">
    {!rows.length && <p className="muted inspector-mini-note">No BOM parts in this revision.</p>}
    {rows.length > 6 && <input id="inspector-bom-filter" type="search" className="field-control inspector-bom-filter" placeholder="Filter BOM…" aria-label="Filter BOM" value={filter} onChange={event => setFilter(event.currentTarget.value)} />}
    {rows.length > 0 && <div id="inspector-bom-list">
      {visible.map(row => {
        const value = row.cells[0] || row.cells[2] || row.cells[1]
        const matchingRefs = query ? row.refs.filter(ref => matches(ref.label) || matches(ref.ref)) : []
        const showMetadata = !!query && !matches(row.cells[0]) && !matchingRefs.length
        const refs = expanded.has(row.key) ? row.refs : matchingRefs.length ? [...matchingRefs, ...row.refs.filter(ref => !matchingRefs.includes(ref)).slice(0, Math.max(0, 6 - matchingRefs.length))] : row.refs.slice(0, 6)
        return <div className="inspector-bom-line" data-bom-line={row.key} key={row.key}>
          <div className="inspector-bom-heading"><span className="inspector-bom-value" title={value}>{value}</span><span className="mono">×{row.refs.length}</span></div>
          <div className="inspector-bom-refs">{refs.map(ref => <button key={ref.ref} type="button" className="btn mono" data-variant="link" data-bom-ref={ref.ref} aria-pressed={selected === ref.ref} onClick={event => onSelectInPlace(ref.ref, event.currentTarget)}>{ref.label}</button>)}
            {refs.length < row.refs.length && <button type="button" className="btn" data-variant="link" onClick={() => setExpanded(previous => new Set(previous).add(row.key))}>+{row.refs.length - refs.length}</button>}
          </div>
          {showMetadata && <div className="inspector-bom-metadata muted mono">{[row.cells[1], row.cells[2]].filter(Boolean).map((item, index) => <span key={index}>{item}</span>)}</div>}
        </div>
      })}
      {!visible.length && <p className="muted inspector-mini-note">No matching lines.</p>}
    </div>}
    <button id="inspector-open-bom" type="button" className="btn" data-variant="link" onClick={onOpenBom}>Open BOM</button>
  </div>
}
