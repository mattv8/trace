import type { KeyboardEvent, ReactNode } from 'react'
import type { ChecksStage } from './checksBadge'
import { MetaRow } from './MetaRow'
import { PadSpacing } from './PadSpacing'
import { PAD_SPACING_CODE, padSpacingLead } from './padSpacingData'
import { acceptsSourceLabel, formatAcceptsList, isCheckItem, kicadPart, packagePart, requiredByLabel, stageForKey, type KicadSummary, type PackageProgress, type ReviewFinding, type ReviewItem, type SummaryPart } from './engineeringReview'
import type { EngineeringReviewState } from './useEngineeringReview'
import { needsLabel, type PackageView } from './package'
import './EngineeringReview.css'

interface StageTabProps {
  name: ChecksStage
  title: string
  part: SummaryPart
  tag?: string | null
  badgeId?: string
  selected: boolean
  onSelect: (stage: ChecksStage) => void
  children?: ReactNode
}

function StageTab({ name, title, part, tag, badgeId, selected, onSelect, children }: StageTabProps) {
  const items: ReactNode[] = [...part.details]
  if (tag) items.unshift(<span className="badge" data-status="neutral" data-variant="tag">{tag}</span>)
  const moveByKey = (event: KeyboardEvent<HTMLButtonElement>) => {
    const next = stageForKey(name, event.key)
    if (!next) return
    event.preventDefault()
    document.getElementById(stageTabId(next))?.focus()
    onSelect(next)
  }
  return <div role="presentation" className="checks-summary-part" data-summary-part={name}>
    <button type="button" role="tab" id={stageTabId(name)} aria-selected={selected} aria-controls={name === 'package' ? 'package-panel' : 'checks-findings-panel'} tabIndex={selected ? 0 : -1} className="checks-stage-tab" onClick={() => onSelect(name)} onKeyDown={moveByKey}>
      <span className="checks-summary-title">{title}</span>
      <span id={badgeId} className="badge checks-summary-badge" data-status={part.tone}>{part.word}</span>
      {items.length > 0 && <span className="checks-summary-line"><MetaRow items={items} /></span>}
    </button>
    {children}
  </div>
}

function stageTabId(stage: ChecksStage): string { return `checks-stage-${stage}` }

function retryableJob(kicad: KicadSummary | undefined): string | null {
  const termination = kicad?.termination
  if (!termination?.transient || termination.kind === 'timeout' || termination.kind === 'exit') return null
  return kicad?.job_id ?? null
}

interface ReviewSummaryProps {
  review: EngineeringReviewState
  pkg: PackageView | null
  running: boolean
  stage: ChecksStage
  onSelectStage: (stage: ChecksStage) => void
  findingCount: number
  errorFindingCount: number
  packageProgress: PackageProgress
  readOnly?: boolean
  onRetryKicad?: (jobId: string) => void
}

export function ReviewSummary({ review, pkg, running, stage, onSelectStage, findingCount, errorFindingCount, packageProgress, readOnly = false, onRetryKicad }: ReviewSummaryProps) {
  const kicad = kicadPart({ review: review.review, status: review.status, running, now: new Date(), findingCount, errorFindingCount })
  const release = packagePart(pkg, packageProgress)
  const jobId = retryableJob(review.review?.kicad)
  const tabProps = (name: ChecksStage) => ({ name, selected: stage === name, onSelect: onSelectStage })
  return <section id="checks-summary" className="panel checks-summary" aria-label="Summary of the checks and the package">
    <div id="checks-stage-tabs" className="checks-summary-parts" role="tablist" aria-label="Checks stages">
      <StageTab {...tabProps('kicad')} title="KiCad checks" part={kicad}>
        {jobId && !readOnly && onRetryKicad && <button id="checks-kicad-retry" className="btn checks-stage-action" data-variant="link" type="button" disabled={running} onClick={() => onRetryKicad(jobId)}>Run checks again</button>}
      </StageTab>
      <StageTab {...tabProps('package')} title="Release package" part={release} tag={release.output} badgeId="checks-package-status" />
    </div>
    <span className="sr-only" aria-live="polite">{`KiCad checks: ${kicad.word}`}</span>
  </section>
}

interface RunChecksProps {
  running?: boolean
  busy?: boolean
  readOnly?: boolean
  onRun?: () => void
}

/** A viewer finds the reason in `#checks-read-only`, which stands beside the button. */
export function RunChecksButton({ running, busy, readOnly, onRun }: Required<RunChecksProps>) {
  return <button className="btn" data-variant="secondary" type="button" disabled={busy || running || readOnly} aria-describedby={readOnly ? 'checks-read-only' : undefined} onClick={onRun}>{running ? 'Running…' : 'Run checks'}</button>
}

function noteFindings(findings: ReviewFinding[], onOpenTarget?: () => void) {
  const unique = new Map(findings.map(finding => [JSON.stringify(finding), finding]))
  return Array.from(unique, ([key, finding]) => <li key={key} data-note-finding={finding.code}>
    <span>{finding.code}{finding.ref && ` · ${finding.ref}`}: {padSpacingLead(finding)}</span>
    {finding.code === PAD_SPACING_CODE && <PadSpacing refName={finding.ref} value={finding.pad_spacing} onOpenTarget={onOpenTarget} />}
    {finding.rule_id && <div>Rule: {finding.rule_id}</div>}
    {finding.routed_path && <div>{`${finding.routed_path.from_pad} → ${finding.routed_path.to_pad}: ${finding.routed_path.status}`}</div>}
    {!!finding.benches?.length && <div>Benches: {finding.benches.join(', ')}</div>}
    {finding.accepted && <div>Accepted</div>}
  </li>)
}

function hasRequirementContext(item: ReviewItem): boolean {
  return item.state === 'open' && (item.required || !!item.project_required || item.profile_required !== undefined
    || item.accepts != null || !!item.accepts_sources?.length)
}

export function EngineeringNotes({ review, onOpenTarget }: { review: EngineeringReviewState; onOpenTarget?: () => void }) {
  const items = review.review?.items.filter(item =>
    !isCheckItem(item) || item.record || item.disposition || item.limits || item.footprint_source
    || item.findings.some(finding => finding.code === 'PARAMETER_RANGE') || hasRequirementContext(item)) ?? []
  if (!items.length) return null
  return <details id="engineering-notes" className="details-panel engineering-notes">
    <summary>Engineering notes</summary>
    <div className="details-panel-body">
      <ul id="engineering-notes-list" className="engineering-notes-list">
        {items.map(item => <li key={item.id} data-engineering-note={item.id} data-note-state={item.state}>
          <strong>{item.label}</strong>{' '}
          <span>{item.state === 'open' ? 'Open' : 'Resolved'}</span>
          {hasRequirementContext(item) && <section data-review-section="requirement" aria-label="Requirement context">
            <strong>Requirement context</strong>
            <dl className="kv">
              {(item.required || item.project_required || item.profile_required === true) && <><dt>Required by</dt><dd>{requiredByLabel(item)}</dd></>}
              {item.profile_required === null && <><dt>Package profile</dt><dd>Not evaluated until the first export</dd></>}
              {item.profile_required === false && <><dt>Package profile</dt><dd>Not required by profile</dd></>}
              {item.accepts != null && <><dt>Accepts</dt><dd>{formatAcceptsList(item.accepts) || 'No categories'}</dd></>}
              {!!item.accepts_sources?.length && <><dt>Rule from</dt><dd><MetaRow items={item.accepts_sources.map(acceptsSourceLabel)} /></dd></>}
            </dl>
          </section>}
          {item.disposition && <dl className="kv" data-note-disposition>
            <dt>Needs</dt><dd>{needsLabel(item.disposition.needs)}</dd>
            <dt>Action</dt><dd>{item.disposition.action}</dd>
            {item.disposition.responsible && <><dt>Responsible</dt><dd>{item.disposition.responsible}</dd></>}
            {item.disposition.limit && <><dt>Limit</dt><dd>{item.disposition.limit}</dd></>}
            {item.disposition.risk && <><dt>Risk</dt><dd>{item.disposition.risk}</dd></>}
          </dl>}
          {item.limits && <dl className="kv" data-note-limits>
            {item.limits.max_voltage_v != null && <><dt>Voltage limit</dt><dd>{item.limits.max_voltage_v} V</dd></>}
            {item.limits.max_current_a != null && <><dt>Current limit</dt><dd>{item.limits.max_current_a} A</dd></>}
          </dl>}
          {item.findings.some(finding => finding.code === 'PARAMETER_RANGE') && <section data-review-section="parameter-ranges" aria-label="Parameter ranges">
            <strong>Parameter ranges</strong>
            <ul data-note-findings="ranges">{noteFindings(item.findings.filter(finding => finding.code === 'PARAMETER_RANGE'), onOpenTarget)}</ul>
          </section>}
          {!isCheckItem(item) && item.findings.some(finding => finding.code !== 'PARAMETER_RANGE') && <ul data-note-findings="other">
            {noteFindings(item.findings.filter(finding => finding.code !== 'PARAMETER_RANGE'), onOpenTarget)}
          </ul>}
          {item.footprint_source && <p>Drawing source: {item.footprint_source}</p>}
          {item.record && <div data-note-evidence>
            {item.record.category && <p>{`Category: ${item.record.category}`}</p>}
            {item.record.text && <p>{item.record.text}</p>}
            {item.record.source && <p>{item.record.source}</p>}
            {item.record.result && <p>{`Result: ${item.record.result}`}</p>}
          </div>}
        </li>)}
      </ul>
    </div>
  </details>
}
