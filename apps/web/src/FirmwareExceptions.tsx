import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import type { createApi } from './api'
import type { FirmwareQualification } from './firmwareLive'
import { currentRevision } from './package'
import { InfoTip } from './InfoTip'
import { openAncestorDetails } from './openDetails'
import type { Project } from './types'

type Row = FirmwareQualification['rows'][number]
type Api = ReturnType<typeof createApi>

export function canExceptFirmware(qualification: FirmwareQualification, row: Row, current: boolean): boolean {
  return current && qualification.can_review && !!qualification.fingerprint && row.can_except
    && ['missing', 'unsupported', 'unknown'].includes(row.status)
    && !qualification.rows.some(other => other.ref === row.ref && other.scenario === row.scenario && other.status === 'fail')
}

function rowIdentity(row: Row): string {
  return JSON.stringify([row.ref, row.scenario, row.image])
}

export function groupFirmwareRows(rows: Row[]): { key: string; rows: Row[] }[] {
  const groups = new Map<string, { key: string; rows: Row[] }>()
  for (const row of rows) {
    const key = rowIdentity(row)
    const existing = groups.get(key)
    if (existing) existing.rows.push(row)
    else groups.set(key, { key, rows: [row] })
  }
  return [...groups.values()]
}

type Review = { row: Row; fingerprint: string; project: string; revision: string }

export function isExceptionReviewCurrent(review: Review, qualification: FirmwareQualification, context: { current: boolean; project: string; revision: string }): boolean {
  return review.project === context.project && review.revision === context.revision
    && review.fingerprint === qualification.fingerprint && qualification.rows.some(row =>
    JSON.stringify(row) === JSON.stringify(review.row) && canExceptFirmware(qualification, row, context.current))
}

export function pollFirmware(read: () => Promise<void>, interval: number): () => void {
  let active = true
  let timer: ReturnType<typeof setTimeout> | undefined
  const run = async () => {
    try { await read() } catch { /* The read handles its own error state. */ }
    if (active) timer = setTimeout(() => void run(), interval)
  }
  void run()
  return () => { active = false; if (timer !== undefined) clearTimeout(timer) }
}

function ExceptionForm({ review, valid, revision, project, api, onSaved }: {
  review: Review; valid: boolean; revision: string; project: string; api: Api; onSaved: () => void
}) {
  const { row, fingerprint } = review
  const [kind, setKind] = useState<'hardware' | 'risk'>('hardware')
  const [reason, setReason] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!valid || !reason.trim() || !fingerprint || saving) return
    setSaving(true)
    setError('')
    try {
      await api.firmwareException(project, { expected: revision, ref: row.ref, scenario: row.scenario, kind, reason: reason.trim(), fingerprint })
      setReason('')
      onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not record exception')
      onSaved()
    } finally {
      setSaving(false)
    }
  }
  return <form data-firmware-exception={`${row.ref}:${row.scenario}`} onSubmit={event => void submit(event)}>
    <p>Only a signed-in project owner can record an exception. Review the selected firmware and coverage before recording.</p>
    {!valid && <p role="alert"><span className="badge" data-status="fail">Review expired</span> Qualification changed. Review the current row again before recording.</p>}
    <label>Exception type <select className="field-quiet" value={kind} onChange={event => setKind(event.target.value as 'hardware' | 'risk')} disabled={saving}>
      <option value="hardware">Hardware verification</option><option value="risk">Accepted risk</option>
    </select></label>
    <label>Reason <textarea className="field-quiet" value={reason} onChange={event => setReason(event.target.value)} required disabled={saving} /></label>
    <button className="btn" data-variant="secondary" type="submit" disabled={!valid || saving || !reason.trim() || !fingerprint}>{saving ? 'Saving…' : 'Record exception'}</button>
    {error && <p role="alert"><span className="badge" data-status="fail">Error</span> {error}</p>}
  </form>
}

export function useFirmwareQualification(project: Project | null, api: Api) {
  const [result, setResult] = useState<{ key: string; data: FirmwareQualification } | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const name = project?.name ?? ''
  const revision = project?.revision ?? ''
  const key = JSON.stringify([name, revision, project?.jobs, refresh])

  useEffect(() => {
    let active = true
    if (!name || !revision) return
    const load = async () => {
      try {
        const data = await api.firmwareQualification(name, revision)
        if (active) { setResult({ key, data }); setError('') }
      } catch (err) {
        if (active) { setResult(null); setError(err instanceof Error ? err.message : 'Could not load firmware qualification') }
      }
    }
    const stop = pollFirmware(load, 5000)
    return () => { active = false; stop() }
  }, [api, name, revision, key])

  const qualification = result?.key === key ? result.data : null
  return { qualification, error, reload: () => setRefresh(value => value + 1) }
}

type QualificationState = ReturnType<typeof useFirmwareQualification>

/** The requested revision is the project's latest one; only then may a statement, exception or chip be changed. */
export function isLatestRevision(project: Project, requestedRevision: string): boolean {
  return requestedRevision === project.revision && project.revision === currentRevision(project)
}

/**
 * Rows of chips that wait for a statement leave the list, except failures, recorded exceptions and the row of an open exception form.
 * `waitingRefs` null (chips not loaded yet) leaves every row.
 */
export function firmwareRowsShown(rows: Row[], waitingRefs: string[] | null, keep: Row | null = null): Row[] {
  if (!waitingRefs) return rows
  const waiting = new Set(waitingRefs)
  const kept = keep ? JSON.stringify(keep) : null
  return rows.filter(item => !waiting.has(item.ref) || item.status === 'fail' || !!item.exception || JSON.stringify(item) === kept)
}

function WaitingChipsRow({ count }: { count: number }) {
  return <div className="record-row" role="listitem" id="package-firmware-chips-waiting">
    <span className="badge" data-status="warning">Waiting</span>
    <span>{`${count} ${count === 1 ? 'chip waits' : 'chips wait'} for a statement in Chips without firmware.`}</span>
    <button id="package-firmware-chips-goto" type="button" className="btn" data-variant="link"
      onClick={() => {
        const target = document.getElementById('package-chips-title')
        openAncestorDetails(target)
        target?.focus()
      }}>Go to chips</button>
  </div>
}

export function FirmwareExceptions({ project, api, requestedRevision, state, waitingRefs }: {
  project: Project; api: Api; requestedRevision: string; state: QualificationState; waitingRefs: string[] | null
}) {
  const { qualification, error, reload } = state
  const [review, setReview] = useState<Review | null>(null)
  const revision = project.revision
  const current = isLatestRevision(project, requestedRevision)
  const shown = firmwareRowsShown(qualification?.rows ?? [], waitingRefs, review?.row ?? null)
  const waiting = (waitingRefs?.length ?? 0) > 0
  const groups = groupFirmwareRows(shown)
  const reviewValid = !!review && !!qualification && isExceptionReviewCurrent(review, qualification, { current, project: project.name, revision })
  const form = review && <ExceptionForm key={JSON.stringify(review)} review={review} valid={reviewValid} revision={revision} project={project.name} api={api} onSaved={reload} />
  return <section id="package-firmware-qualification">
    {error ? <div role="alert"><p><span className="badge" data-status="fail">Error</span> {error}</p><button className="btn" data-variant="secondary" onClick={reload}>Retry</button></div>
      : !qualification ? <p className="empty-state" data-inline>Loading firmware qualification…</p>
        : <>
          {!shown.length && !waiting && <p className="empty-state" data-inline>No firmware qualification rows.</p>}
          <InfoTip id="package-firmware-about" label="About firmware exceptions"><p>Only signed-in project owners can record exceptions. Failed tests cannot be excepted; an identical passing test is required to clear a failure.</p></InfoTip>
          {shown.some(row => row.status === 'fail') && <p id="package-firmware-fail-note" className="muted">Failed tests cannot be excepted; an identical passing test is required to clear a failure.</p>}
          <div id="package-firmware-rows" role="list">{waiting && <WaitingChipsRow count={waitingRefs?.length ?? 0} />}{groups.map(({ rows, key }) => {
            const row = rows[0]
            const details = new Map<string, { row: Row; count: number }>()
            for (const item of rows) {
              const id = JSON.stringify(item)
              const existing = details.get(id)
              if (existing) existing.count++
              else details.set(id, { row: item, count: 1 })
            }
            return <div className="record-row package-firmware-row" role="listitem" data-firmware-row={key} key={key}>
              <div><strong className="mono">{row.ref}</strong> <span className="muted">{row.scenario}</span>
                {row.image && <p className="mono muted" title={row.image}>{row.image.slice(0, 12)}</p>}
              </div>
              <div>
                {[...details.entries()].map(([id, detail]) => <div data-firmware-detail={id} key={id}>
                  <p><span className="badge" data-status={detail.row.status === 'pass' ? 'pass' : detail.row.status === 'fail' ? 'fail' : 'warning'}>{detail.row.status.charAt(0).toUpperCase() + detail.row.status.slice(1)}</span>
                  {detail.count > 1 && <span> × {detail.count}</span>} {detail.row.detail}</p>
                  {detail.row.exception && <dl className="kv"><dt>Decision</dt><dd>{String(detail.row.exception.kind ?? 'Not recorded')}</dd><dt>Reason</dt><dd>{String(detail.row.exception.reason ?? 'Not recorded')}</dd><dt>Reviewer</dt><dd>{String(detail.row.exception.actor ?? 'Not recorded')}</dd><dt>Time</dt><dd>{String(detail.row.exception.created_at ?? detail.row.exception.timestamp ?? 'Not recorded')}</dd></dl>}
                  {canExceptFirmware(qualification, detail.row, current) && <button type="button" className="btn" data-variant="secondary" onClick={() => setReview({ row: detail.row, fingerprint: qualification.fingerprint, project: project.name, revision })}>Record exception…</button>}
                </div>)}
                {review && rowIdentity(review.row) === key && form}
              </div>
            </div>
          })}</div>
        </>}
    {review && !groups.some(group => group.key === rowIdentity(review.row)) && form}
  </section>
}
