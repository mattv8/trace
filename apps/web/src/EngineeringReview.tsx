import type { KeyboardEvent, ReactNode } from 'react'
import type { ChecksStage } from './checksBadge'
import { MetaRow } from './MetaRow'
import { isCheckItem, kicadPart, packagePart, stageForKey, type KicadSummary, type PackageProgress, type SummaryPart } from './engineeringReview'
import type { EngineeringReviewState } from './useEngineeringReview'
import type { PackageView } from './package'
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
    <div className="checks-summary-parts" role="tablist" aria-label="Checks stages">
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

export function EngineeringNotes({ review }: { review: EngineeringReviewState }) {
  const items = review.review?.items.filter(item => !isCheckItem(item)) ?? []
  if (!items.length) return null
  return <details id="engineering-notes" className="details-panel engineering-notes">
    <summary>Engineering notes</summary>
    <div className="details-panel-body">
      <ul className="engineering-notes-list">
        {items.map(item => <li key={item.id} data-engineering-note={item.id} data-note-state={item.state}>
          <strong>{item.label}</strong>{' '}
          <span>{item.state === 'open' ? 'Open' : 'Resolved'}</span>
          {item.record && <div data-note-evidence>
            {item.record.text && <p>{item.record.text}</p>}
            {item.record.source && <p>{item.record.source}</p>}
          </div>}
        </li>)}
      </ul>
    </div>
  </details>
}
