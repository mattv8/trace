import { Fragment, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { AgentPrompt } from './AgentPrompt'
import { buildReviewItemPrompt, buildReviewPrompt } from './checkPrompts'
import type { ChecksStage } from './checksBadge'
import { CopyButton } from './CopyButton'
import { MetaRow } from './MetaRow'
import {
  STILL_REQUIRED, acceptsSourceLabel, changeLines, changesLead, closeHint, findingText, formatAcceptsList, httpsSource, isCheckItem, itemHeadline, itemName, limitsText,
  itemTag, kicadPart, packagePart, requiredByLabel, reviewGroups, reviewPart, shownItem, stageForKey, whySentence,
  type ChangeLine, type KicadSummary, type PackageProgress, type ProjectReview, type ReviewDisposition, type ReviewFinding, type ReviewItem, type Sentence, type SummaryPart, type Tag,
} from './engineeringReview'
import type { EngineeringReviewState } from './useEngineeringReview'
import type { PackageView } from './package'
import { RoutePair, routeWord } from './routedPathUi'
import './EngineeringReview.css'

function TagBadge({ tag }: { tag: Tag }) {
  return <span className="badge" data-status={tag.tone} data-variant="tag">{tag.word}</span>
}

function SentenceText({ sentence }: { sentence: Sentence }) {
  return <>{sentence.before}{sentence.revision && <span className="mono">{sentence.revision}</span>}{sentence.after}</>
}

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

/** The job to repeat after KiCad stopped for a passing reason, or null when a repeat would not help. */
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
  return <section id="checks-summary" className="panel checks-summary" aria-label="Summary of the checks, the review and the package">
    <div className="checks-summary-parts" role="tablist" aria-label="Checks stages">
      <StageTab {...tabProps('kicad')} title="KiCad checks" part={kicad}>
        {jobId && !readOnly && onRetryKicad && <button id="checks-kicad-retry" className="btn checks-stage-action" data-variant="link" type="button" disabled={running} onClick={() => onRetryKicad(jobId)}>Run checks again</button>}
      </StageTab>
      <StageTab {...tabProps('review')} title="Engineering review" part={reviewPart(review.review, review.status)} />
      <StageTab {...tabProps('package')} title="Release package" part={release} tag={release.output} badgeId="checks-package-status" />
    </div>
    <span className="sr-only" aria-live="polite">{`KiCad checks: ${kicad.word}`}</span>
  </section>
}

/** What the detail of an item needs besides the item. */
interface ReviewContext {
  projectName?: string
  revision?: string
  releaseBlockingIds?: ReadonlySet<string>
  onOpenRef: (ref: string) => void
  onOpenLab?: (part: 'circuit' | 'firmware') => void
}

interface RunChecksProps {
  running?: boolean
  busy?: boolean
  readOnly?: boolean
  onRun?: () => void
}

interface ReviewPanelProps extends ReviewContext, RunChecksProps {
  review: EngineeringReviewState
  onShowFindings: () => void
}

export function ReviewPanel({ review, projectName, revision, releaseBlockingIds, onOpenRef, onOpenLab, onShowFindings, ...run }: ReviewPanelProps) {
  return <>
    <ReviewHeader data={review.review} prompt={buildReviewPrompt(projectName ?? '', revision)} {...run} />
    <ReviewBody review={review} context={{ projectName, revision, releaseBlockingIds, onOpenRef, onOpenLab }} onShowFindings={onShowFindings} />
  </>
}

/** A viewer finds the reason in `#checks-read-only`, which stands beside the button. */
export function RunChecksButton({ running, busy, readOnly, onRun }: Required<RunChecksProps>) {
  return <button className="btn" data-variant="secondary" type="button" disabled={busy || running || readOnly} aria-describedby={readOnly ? 'checks-read-only' : undefined} onClick={onRun}>{running ? 'Running…' : 'Run checks'}</button>
}

/** These copies have no visible text to select when the clipboard refuses. */
const NO_COPY_SOURCE = { current: null }

function ReviewHeader({ data, prompt, running = false, busy = false, readOnly = false, onRun }: RunChecksProps & { data: ProjectReview | null; prompt: string }) {
  const openCount = data ? openItemCount(data.items) : 0
  return <div id="checks-review-header" className="pane-header review-header">
    <h3 id="checks-review-title">Open items {data && <span className="badge" data-status={openCount ? 'warning' : 'neutral'} data-variant="count">{openCount}</span>}</h3>
    <div className="review-header-actions">
      {data && <>
        <CopyButton target="review-prompt" name="for this revision" text={prompt} source={NO_COPY_SOURCE} idleLabel="Copy review prompt" variant={openCount > 0 ? 'primary' : 'secondary'} />
        <CopyButton target="handoff" name="of this review" text={data.handoff} source={NO_COPY_SOURCE} idleLabel="Copy Markdown" variant="secondary" />
      </>}
      {onRun && <RunChecksButton running={running} busy={busy} readOnly={readOnly} onRun={onRun} />}
    </div>
    {onRun && readOnly && <p id="checks-read-only" className="muted review-read-only">Viewers cannot run checks.</p>}
  </div>
}

function openItemCount(items: ReviewItem[]): number { return items.filter(item => item.state === 'open').length }

function ReviewBody({ review, context, onShowFindings }: { review: EngineeringReviewState; context: ReviewContext; onShowFindings: () => void }) {
  const data = review.review
  if (!data) {
    if (review.status !== 'error') {
      return <div id="checks-review-loading" className="empty-state" data-inline><span className="spinner" aria-hidden="true" />Loading the review…</div>
    }
    return <div id="checks-review-error" className="empty-state" data-inline>
      <strong className="empty-state-title">{"Couldn't load the review"}</strong>
      <span>The findings are still available.</span>
      <span className="review-state-row">
        <button className="btn" data-variant="secondary" type="button" onClick={review.retry}>Retry</button>
        <button className="btn" data-variant="link" type="button" onClick={onShowFindings}>Show findings</button>
      </span>
    </div>
  }
  if (!data.items.length) {
    return <p id="checks-review-empty" className="empty-state" data-inline>Nothing to review in this revision. Independent engineering review is still required before fabrication.</p>
  }
  return <ReviewMasterDetail items={data.items} chosen={review.chosen} onChoose={review.choose} context={context} />
}

/** Scrolls the list alone, never the page, so that the chosen row is in view. */
function showChosenRow(list: HTMLElement | null) {
  const row = list?.querySelector<HTMLElement>('[aria-current="true"]')
  if (list && row) list.scrollTop = Math.max(0, row.offsetTop - (list.clientHeight - row.offsetHeight) / 2)
}

function ReviewMasterDetail({ items, chosen, onChoose, context }: { items: ReviewItem[]; chosen: string | null; onChoose: (id: string) => void; context: ReviewContext }) {
  const [listOpen, setListOpen] = useState(true)
  const toggleRef = useRef<HTMLButtonElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  useEffect(() => { if (listOpen) showChosenRow(listRef.current) }, [listOpen])
  const current = shownItem(items, chosen)
  if (!current) return null
  const choose = (id: string) => {
    onChoose(id)
    setListOpen(false)
    if (toggleRef.current?.offsetParent) toggleRef.current.focus()
  }
  return <div id="checks-review-master-detail" className="review-master-detail">
    <div className="review-toggle" data-review-list-toggle>
      <span className="mono">{itemName(current)}</span>
      <button ref={toggleRef} type="button" className="btn" data-variant="secondary" aria-expanded={listOpen} aria-controls="checks-review-list" onClick={() => setListOpen(!listOpen)}>{`Items (${items.length})`}</button>
    </div>
    <div id="checks-review-list" ref={listRef} className="review-list" data-expanded={listOpen} role="region" aria-label="Review items">
      {openItemCount(items) === 0 && <p className="muted review-nothing-open">{`Nothing open. ${STILL_REQUIRED}`}</p>}
      {reviewGroups(items).map(group => <section key={group.id} className="review-group" data-review-group={group.id} aria-labelledby={`checks-review-group-${group.id}`}>
        <h3 id={`checks-review-group-${group.id}`} className="review-group-title">{`${group.heading} `}<span className="badge" data-status="neutral" data-variant="count">{group.items.length}</span></h3>
        <ul className="review-group-items">
          {group.items.map(item => <ReviewRow key={item.id} item={item} current={item.id === current.id} onChoose={choose} />)}
        </ul>
      </section>)}
    </div>
    <ReviewDetail key={current.id} item={current} context={context} />
  </div>
}

function ReviewRow({ item, current, onChoose }: { item: ReviewItem; current: boolean; onChoose: (id: string) => void }) {
  const open = item.state === 'open'
  const tag = itemTag(item)
  const meta: ReactNode[] = [<span key="name" className="mono">{itemName(item)}</span>]
  if (tag) meta.push(<TagBadge key="tag" tag={tag} />)
  if (item.findings.length > 1) meta.push(`${item.findings.length} findings`)
  return <li data-review-item={item.id} data-review-state={item.state} data-review-why={item.why ?? undefined}>
    <button type="button" className="list-row review-row" aria-current={current ? 'true' : undefined} onClick={() => onChoose(item.id)}>
      <span className="review-row-text">
        <span className="badge" data-status={open ? 'warning' : 'pass'}><span className="sr-only">{open ? 'Open' : 'Resolved'}</span></span>
        <span className="review-row-title">{itemHeadline(item)}</span>
        <span className="review-row-meta"><MetaRow items={meta} /></span>
      </span>
    </button>
  </li>
}

function ReviewDetail({ item, context }: { item: ReviewItem; context: ReviewContext }) {
  const { releaseBlockingIds, onOpenRef } = context
  const open = item.state === 'open'
  const checkItem = isCheckItem(item)
  const limits = limitsText(item)
  const findings = item.findings.filter(finding => !isParameterRange(finding))
  const rangeFindings = item.findings.filter(isParameterRange)
  return <div id="checks-review-detail" className="review-detail" role="region" tabIndex={0} aria-labelledby="checks-review-detail-title">
    <div className="review-detail-header">
      <h3 id="checks-review-detail-title" className={checkItem ? 'review-detail-title mono' : 'review-detail-title'}>{item.label}</h3>
      <span className="badge" data-status={open ? 'warning' : 'pass'}>{open ? 'Open' : 'Resolved'}</span>
      {open && releaseBlockingIds?.has(item.id) && <TagBadge tag={{ tone: 'fail', word: 'Blocks package' }} />}
      {!checkItem && <span className="mono muted">{item.id}</span>}
    </div>
    {findings.length > 0 && <ReviewSection section="findings" label="Findings">
      <FindingRows item={item} findings={findings} onOpenRef={onOpenRef} />
    </ReviewSection>}
    {rangeFindings.length > 0 && <ReviewSection section="parameter-ranges" label="Parameter ranges">
      <FindingRows item={item} findings={rangeFindings} onOpenRef={onOpenRef} />
    </ReviewSection>}
    {open && <NextStep item={item} context={context} />}
    {open && (item.required || Boolean(item.accepts_sources?.length)) && <ReviewSection section="requirement" label="Requirement">
      <dl className="kv">
        {item.required && <><dt>Required by</dt><dd>{requiredByLabel(item)}</dd></>}
        {item.required && item.profile_required === null && <><dt>Package profile</dt><dd>Not evaluated until the first export</dd></>}
        {item.accepts && item.accepts.length > 0 && <><dt>Accepts</dt><dd>{formatAcceptsList(item.accepts)}</dd></>}
        {Boolean(item.accepts_sources?.length) && <><dt>Rule from</dt><dd><MetaRow items={item.accepts_sources!.map(acceptsSourceLabel)} /></dd></>}
      </dl>
    </ReviewSection>}
    {limits && <p className="review-text" data-review-limits>{`Evidence must stay within ${limits}.`}</p>}
    {!item.history_complete && <p className="muted review-text" data-review-history="incomplete">Part of the history could not be read. An earlier resolution may be missing here.</p>}
    {open && item.disposition && <Disposition disposition={item.disposition} />}
    {(item.why === 'reopened' || item.why === 'refused' || !open) && <Reason item={item} onOpenRef={onOpenRef} />}
    {item.footprint_source && <ReviewSection section="drawing-source" label="Drawing source">
      <dl className="kv"><dt>Drawing source</dt><dd><SourceText source={item.footprint_source} /></dd></dl>
    </ReviewSection>}
    {item.record && <ReviewSection section="record" label="Record">
      <dl className="kv">
        <dt>Category</dt><dd>{item.record.category}</dd>
        <dt>Source</dt><dd><SourceText source={item.record.source} /></dd>
        {item.record.result && <><dt>Result</dt><dd>{item.record.result}</dd></>}
      </dl>
      <p className="review-record-text">{item.record.text}</p>
    </ReviewSection>}
  </div>
}

/** A part run outside its published range by an override of the design, shown apart from the other findings. */
function isParameterRange(finding: ReviewFinding): boolean {
  return finding.code === 'PARAMETER_RANGE'
}

function FindingRows({ item, findings, onOpenRef }: { item: ReviewItem; findings: ReviewFinding[]; onOpenRef: (ref: string) => void }) {
  return <>{withUniqueKeys(findings, finding => JSON.stringify([finding.code, finding.ref, finding.message])).map(({ key, value }) =>
    <FindingRow key={key} item={item} finding={value} onOpenRef={onOpenRef} />)}</>
}

function NextStep({ item, context: { projectName, revision, onOpenLab } }: { item: ReviewItem; context: ReviewContext }) {
  return <ReviewSection section="next-step" label="Next step">
    <AgentPrompt target="review-item" name={itemName(item)} text={buildReviewItemPrompt(projectName ?? '', revision, item)} idleLabel="Copy item prompt" promptKind="item" />
    {item.disposition?.needs === 'software' && onOpenLab && <button className="btn" data-variant="secondary" type="button" onClick={() => onOpenLab('firmware')}>Open Firmware Lab →</button>}
    <span className="muted">{closeHint(item)}</span>
  </ReviewSection>
}

function Disposition({ disposition }: { disposition: ReviewDisposition }) {
  return <ReviewSection section="disposition" label="Assigned action">
    <dl className="kv">
      <dt>Action</dt><dd>{disposition.action}</dd>
      <dt>Responsible</dt><dd>{disposition.responsible}</dd>
      {disposition.limit && <><dt>Limit</dt><dd>{disposition.limit}</dd></>}
      {disposition.risk && <><dt>Risk</dt><dd>{disposition.risk}</dd></>}
    </dl>
  </ReviewSection>
}

function Reason({ item, onOpenRef }: { item: ReviewItem; onOpenRef: (ref: string) => void }) {
  const why = whySentence(item)
  const lead = changesLead(item)
  const lines = changeLines(item)
  if (!why.before && !lead && !lines.length) return null
  return <ReviewSection section="reason" label={item.state === 'open' ? 'Why it is open' : 'Why it is resolved'}>
    {why.before && <p className="review-text"><SentenceText sentence={why} /></p>}
    {lead && <p className="review-text">{lead}</p>}
    <ChangeList lines={lines} onOpenRef={onOpenRef} />
  </ReviewSection>
}

function ReviewSection({ section, label, children }: { section: string; label: string; children: ReactNode }) {
  return <section className="review-section" data-review-section={section} aria-label={label}>{children}</section>
}

function ChangeList({ lines, onOpenRef }: { lines: ChangeLine[]; onOpenRef: (ref: string) => void }) {
  if (!lines.length) return null
  return <dl className="kv">
    {lines.map(line => <Fragment key={line.label}>
      <dt>{line.label}</dt>
      <dd>{line.text || <span className="review-ref-list">
        {line.refs.map(ref => line.isOnBoard
          ? <button key={ref} className="btn mono" data-variant="link" type="button" aria-label={`Show ${ref} on PCB`} onClick={() => onOpenRef(ref)}>{`${ref} ↗`}</button>
          : <span key={ref} className="mono">{ref}</span>)}
        {line.more > 0 && <span className="muted">and {line.more} more</span>}
      </span>}</dd>
    </Fragment>)}
  </dl>
}

function FindingRow({ item, finding, onOpenRef }: { item: ReviewItem; finding: ReviewFinding; onOpenRef: (ref: string) => void }) {
  const { ref } = finding
  const removed = Boolean(ref && item.resolution?.changes.removed.includes(ref))
  return <div className="record-row">
    <span className="badge" data-status={finding.severity === 'error' ? 'fail' : finding.severity}>{finding.severity[0].toUpperCase() + finding.severity.slice(1)}</span>
    <div className="review-finding-body">
      <p className="review-finding-head">
        <span className="mono">{finding.code}</span>
        {ref && (removed
          ? <span className="mono">{ref}</span>
          : <button className="btn" data-variant="link" type="button" aria-label={`Show ${ref} on PCB`} onClick={() => onOpenRef(ref)}>{`Show ${ref} on PCB ↗`}</button>)}
      </p>
      <p className="review-text">{findingText(item, finding)}</p>
      {finding.rule_id && <p className="review-text">Rule: <span className="mono">{finding.rule_id}</span></p>}
      {finding.routed_path && <p className="review-text"><RoutePair from={finding.routed_path.from_pad} to={finding.routed_path.to_pad} />: {routeWord(finding.routed_path)}</p>}
      {Boolean(finding.benches?.length) && <p className="review-text">Benches: {finding.benches?.join(', ')}</p>}
    </div>
    {finding.accepted && <span className="badge" data-status="neutral" data-variant="tag">Accepted</span>}
  </div>
}

/** Keys that stay unique when equal values occur twice: the n-th copy of a value gets the key `value#n`. */
function withUniqueKeys<T>(values: T[], keyOf: (value: T) => string): { key: string; value: T }[] {
  const copies = new Map<string, number>()
  return values.map(value => {
    const base = keyOf(value)
    const copy = copies.get(base) ?? 0
    copies.set(base, copy + 1)
    return { key: `${base}#${copy}`, value }
  })
}

function SourceText({ source }: { source: string | null }) {
  if (!source) return <>None yet</>
  const href = httpsSource(source)
  return href ? <a href={href} target="_blank" rel="noopener noreferrer">{source}</a> : <>{source}</>
}
