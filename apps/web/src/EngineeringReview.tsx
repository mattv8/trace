import { Fragment, useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { MetaRow } from './MetaRow'
import {
  SEPARATE_RESULTS, STILL_REQUIRED, changeLines, changesLead, closing, findingText, groupHeading, groupOf, httpsSource, isCheckItem, itemHeadline, itemName,
  itemTag, kicadPart, packagePart, reviewGroups, reviewPart, shownItem, whySentence,
  type ChangeLine, type ReviewFinding, type ReviewItem, type Sentence, type SummaryPart, type Tag,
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

interface SummarySectionProps {
  name: 'kicad' | 'review' | 'package'
  title: string
  part: SummaryPart
  tag?: string | null
  lineId?: string
  action?: ReactNode
}

function SummarySection({ name, title, part, tag, lineId, action }: SummarySectionProps) {
  const items: ReactNode[] = [...part.details]
  if (tag) items.unshift(<span className="badge" data-status="neutral" data-variant="tag">{tag}</span>)
  if (action) items.push(action)
  return <section className="checks-summary-part" data-summary-part={name} aria-labelledby={`checks-summary-${name}`}>
    <h3 id={`checks-summary-${name}`} className="checks-summary-title">{title}</h3>
    <span className="badge checks-summary-badge" data-status={part.tone} aria-live={name === 'kicad' ? 'polite' : undefined}>{part.word}</span>
    {items.length > 0 && <div id={lineId} className="checks-summary-line"><MetaRow items={items} /></div>}
  </section>
}

interface ReviewSummaryProps {
  review: EngineeringReviewState
  pkg: PackageView | null
  running: boolean
  onShowFindings: () => void
  onPackage: () => void
  readOnly?: boolean
  onRetryKicad?: (jobId: string) => void
}

export function ReviewSummary({ review, pkg, running, onShowFindings, onPackage, readOnly = false, onRetryKicad }: ReviewSummaryProps) {
  const kicad = kicadPart({ review: review.review, status: review.status, running, now: new Date() })
  const engineering = reviewPart(review.review, review.status)
  const release = packagePart(pkg)
  const findingsLink = <button className="btn" data-variant="link" type="button" onClick={onShowFindings}>Show findings</button>
  const failedJob = review.review?.kicad
  const termination = failedJob?.termination
  const jobId = failedJob?.job_id
  const canRetry = termination?.transient === true && termination.kind !== 'timeout' && termination.kind !== 'exit' && jobId && !readOnly && onRetryKicad
  return <section id="checks-summary" className="panel checks-summary" aria-label="Summary of the checks, the review and the package">
    <div className="checks-summary-parts">
      <SummarySection name="kicad" title="KiCad checks" part={kicad} action={kicad.showsFindings || canRetry ? <>{kicad.showsFindings && findingsLink}{canRetry && <button id="checks-kicad-retry" className="btn" data-variant="link" type="button" disabled={running} aria-disabled={running} onClick={() => onRetryKicad(jobId)}>Run checks again</button>}</> : null} />
      <SummarySection name="review" title="Engineering review" part={engineering} />
      <SummarySection name="package" title="Release package" part={release} tag={release.output} lineId="checks-package-status"
        action={<button className="btn" data-variant="link" type="button" onClick={onPackage}>View package</button>} />
    </div>
    <p id="checks-review-caveat" className="muted checks-summary-caveat">{SEPARATE_RESULTS}</p>
  </section>
}

interface ReviewPanelProps {
  review: EngineeringReviewState
  onOpenRef: (ref: string) => void
  onShowFindings: () => void
}

export function ReviewPanel({ review, onOpenRef, onShowFindings }: ReviewPanelProps) {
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
  return <ReviewMasterDetail items={data.items} chosen={review.chosen} onChoose={review.choose} onOpenRef={onOpenRef} />
}

/** Scrolls the list alone, never the page, so that the chosen row is in view. */
function showChosenRow(list: HTMLElement | null) {
  const row = list?.querySelector<HTMLElement>('[aria-current="true"]')
  if (list && row) list.scrollTop = Math.max(0, row.offsetTop - (list.clientHeight - row.offsetHeight) / 2)
}

function ReviewMasterDetail({ items, chosen, onChoose, onOpenRef }: { items: ReviewItem[]; chosen: string | null; onChoose: (id: string) => void; onOpenRef: (ref: string) => void }) {
  const [listOpen, setListOpen] = useState(true)
  const toggleRef = useRef<HTMLButtonElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  useEffect(() => { if (listOpen) showChosenRow(listRef.current) }, [listOpen])
  const current = shownItem(items, chosen)
  if (!current) return null
  const openCount = items.filter(item => item.state === 'open').length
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
      {openCount === 0 && <p className="muted review-nothing-open">{`Nothing open. ${STILL_REQUIRED}`}</p>}
      {reviewGroups(items).map(group => <section key={group.id} className="review-group" data-review-group={group.id} aria-labelledby={`checks-review-group-${group.id}`}>
        <h3 id={`checks-review-group-${group.id}`} className="review-group-title">{`${group.heading} `}<span className="badge" data-status="neutral" data-variant="count">{group.items.length}</span></h3>
        <ul className="review-group-items">
          {group.items.map(item => <ReviewRow key={item.id} item={item} current={item.id === current.id} onChoose={choose} />)}
        </ul>
      </section>)}
    </div>
    <ReviewDetail key={current.id} item={current} onOpenRef={onOpenRef} />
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

function ReviewDetail({ item, onOpenRef }: { item: ReviewItem; onOpenRef: (ref: string) => void }) {
  const open = item.state === 'open'
  const checkItem = isCheckItem(item)
  const tag = itemTag(item)
  const meta: ReactNode[] = [<span key="state" className="badge" data-status={open ? 'warning' : 'pass'}>{open ? 'Open' : 'Resolved'}</span>]
  if (!checkItem) meta.push(<span key="id" className="mono">{item.id}</span>)
  if (open) meta.push(groupHeading(groupOf(item)))
  if (tag) meta.push(<TagBadge key="tag" tag={tag} />)
  const why = whySentence(item)
  const lead = changesLead(item)
  const lines = changeLines(item)
  const close = closing(item)
  return <div id="checks-review-detail" className="review-detail" role="region" tabIndex={0} aria-labelledby="checks-review-detail-title">
    <h3 id="checks-review-detail-title" className={checkItem ? 'review-detail-title mono' : 'review-detail-title'}>{item.label}</h3>
    <MetaRow items={meta} />
    {open && !checkItem && <ReviewSection section="remaining-action" title="Remaining action">
      {item.disposition
        ? <>
          <p className="review-text">{item.disposition.action}</p>
          <p className="muted review-text">{`Responsible: ${item.disposition.responsible}`}</p>
          {item.disposition.limit && <p className="review-text">{`Limit: ${item.disposition.limit}`}</p>}
          {item.disposition.risk && <p className="review-text">{`Risk: ${item.disposition.risk}`}</p>}
        </>
        : <p className="review-text">None recorded yet. Ask your agent to review the open items.</p>}
    </ReviewSection>}
    {(why.before || why.revision || why.after || lead || lines.length > 0) && <ReviewSection section="reason" title={open ? 'Why it is open' : 'Why it is resolved'}>
      <p className="review-text"><SentenceText sentence={why} /></p>
      {lead && <p className="review-text">{lead}</p>}
      <ChangeList lines={lines} onOpenRef={onOpenRef} />
    </ReviewSection>}
    {close && <ReviewSection section="closing" title="What can close it">
      <div className="review-closing">
        {close.isUnruled && <TagBadge tag={{ tone: 'warning', word: 'No rule' }} />}
        <p className="review-text">{close.text}</p>
      </div>
    </ReviewSection>}
    {item.findings.length > 0 && <ReviewSection section="findings" title="Findings">
      {withUniqueKeys(item.findings, finding => JSON.stringify([finding.code, finding.ref, finding.message])).map(({ key, value }) =>
        <FindingRow key={key} item={item} finding={value} onOpenRef={onOpenRef} />)}
    </ReviewSection>}
    {item.footprint_source && <ReviewSection section="drawing-source" title="Drawing source"><SourceText source={item.footprint_source} /></ReviewSection>}
    {item.record && <ReviewSection section="record" title="Record">
      <dl className="kv">
        <dt>Category</dt><dd>{item.record.category}</dd>
        <dt>Source</dt><dd><SourceText source={item.record.source} /></dd>
        {item.record.result && <><dt>Result</dt><dd>{item.record.result}</dd></>}
      </dl>
      <p className="review-record-text">{item.record.text}</p>
    </ReviewSection>}
  </div>
}

function ReviewSection({ section, title, children }: { section: string; title: string; children: ReactNode }) {
  return <section className="review-section" data-review-section={section}>
    <h4 className="review-section-title">{title}</h4>
    {children}
  </section>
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
          : <button className="btn mono" data-variant="link" type="button" aria-label={`Show ${ref} on PCB`} onClick={() => onOpenRef(ref)}>{`${ref} ↗`}</button>)}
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

interface ReviewHandoffProps {
  handoff: string
  textRef: RefObject<HTMLPreElement | null>
  open: boolean
  onToggle: (open: boolean) => void
}

export function ReviewHandoff({ handoff, textRef, open, onToggle }: ReviewHandoffProps) {
  return <details id="checks-handoff" className="details-panel" open={open} onToggle={event => onToggle(event.currentTarget.open)}>
    <summary>Review handoff</summary>
    <div className="details-panel-body checks-handoff-body">
      <p className="muted review-text">The state of this revision as Markdown, for a colleague or your agent.</p>
      <pre id="checks-handoff-text" ref={textRef} className="prompt-text">{handoff}</pre>
    </div>
  </details>
}
