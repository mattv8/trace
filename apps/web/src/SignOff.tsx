import { useEffect, useId, useRef, useState } from 'react'
import { ApiError } from './api'
import { CopyButton } from './CopyButton'
import { ErrorBanner, InlineConfirm } from './accounts/shared'
import type { PackageView } from './package'
import type { EvidenceRecord, Project, SignOffPoint } from './types'
import { brokenPoints, confirmationText, firstBoardPoints, firstBoardText, firstSentence, missingRisks, missingRisksText, pointGroups, pointKey, settledRecords, signedAt, signOffPrompt, shortRevision, whoSignsText } from './signOff.ts'
import type { PointGroup } from './signOff.ts'
import './SignOff.css'

export interface SignOffProps {
  project: Project
  view: PackageView
  canSign: boolean
  ownerName?: string
  onSign: (jobId: string, note: string) => Promise<void>
  onSelectRef: (ref: string) => void
}

function PointRow({ point, record, stale, onSelectRef }: { point: SignOffPoint; record?: EvidenceRecord; stale: boolean; onSelectRef: (ref: string) => void }) {
  const [open, setOpen] = useState(false)
  const detailsId = useId()
  const isRecord = 'record' in point
  const hasDetails = !!point.benches?.length || (isRecord ? !!(point.action || point.responsible || (point.kind !== 'built_board' && point.limit) || point.findings.length || record?.source || record?.text) : point.names.length > 0)
  return <li className="record-row signoff-row" data-signoff-point={pointKey(point)} data-signoff-kind={point.kind}>
    <div className="signoff-row-heading">
      <div className="signoff-row-title">
      {isRecord ? <><span className="mono">{point.record}</span><span className="muted">{point.title}</span></> : <>
        {point.kind === 'error' && <span className="badge" data-status="fail">{point.code === 'simulation' || point.code === 'firmware' ? 'Failed' : 'Error'}</span>}
        {point.code !== 'simulation' && point.code !== 'firmware' && <span className="mono">{point.code}</span>}
        {point.rule_id && <span className="mono muted">{point.rule_id}</span>}
        <span>{point.message}</span>{point.count > 1 && <span>× {point.count}</span>}
      </>}
      {!isRecord && point.ref && !stale && <button type="button" className="btn" data-variant="link" onClick={() => onSelectRef(point.ref!)}>Show {point.ref} on PCB ↗</button>}
      </div>
      {hasDetails && <button type="button" className="btn signoff-details-toggle" data-variant="link" aria-label={`${open ? 'Less' : 'Details'} for ${isRecord ? point.title : point.message}`} aria-expanded={open} aria-controls={detailsId} onClick={() => setOpen(!open)}>{open ? 'Less' : 'Details'}</button>}
    </div>
    {isRecord && <p className={point.risk ? '' : 'signoff-missing-risk'}>{point.risk || 'No risk written yet.'}</p>}
    {isRecord && point.kind === 'built_board' && point.limit && <p className="muted">Limit: {point.limit}</p>}
    <div id={detailsId} hidden={!open} className="signoff-details">
      <dl className="kv">
        {isRecord ? <>
          {point.action && <><dt>Action</dt><dd>{point.action}</dd></>}
          {point.responsible && <><dt>Who</dt><dd>{point.responsible}</dd></>}
          {point.kind !== 'built_board' && point.limit && <><dt>Limit</dt><dd>{point.limit}</dd></>}
          {point.findings.length > 0 && <><dt>Findings</dt><dd>{point.findings.join('; ')}</dd></>}
          {record?.source && <><dt>Source</dt><dd>{record.source}</dd></>}
        </> : point.names.length > 0 && <><dt>Which</dt><dd>{point.names.join(', ')}</dd></>}
        {!!point.benches?.length && <><dt>Release benches</dt><dd className="mono">{point.benches.join(', ')}</dd></>}
      </dl>
      {record && <p className="signoff-record-text">{record.text}</p>}
    </div>
  </li>
}

function SettledRow({ record }: { record: EvidenceRecord }) {
  const [open, setOpen] = useState(false)
  const detailsId = useId()
  return <li className="record-row signoff-row" data-signoff-settled={record.id}>
    <div className="signoff-row-heading"><div className="signoff-row-title"><span className="mono">{record.id}</span><span>{firstSentence(record.text)}</span></div>
      <button type="button" className="btn signoff-details-toggle" data-variant="link" aria-label={`${open ? 'Less' : 'Details'} for ${record.id}`} aria-expanded={open} aria-controls={detailsId} onClick={() => setOpen(!open)}>{open ? 'Less' : 'Details'}</button>
    </div>
    <div id={detailsId} hidden={!open} className="signoff-details">
      {record.source && <dl className="kv"><dt>Source</dt><dd>{record.source}</dd></dl>}
      <p className="signoff-record-text">{record.text}</p>
    </div>
  </li>
}

function Group({ group, records, stale, onSelectRef }: { group: PointGroup; records?: EvidenceRecord[]; stale: boolean; onSelectRef: (ref: string) => void }) {
  return <section className="signoff-group" data-signoff-group={group.id}>
    <h5 className="package-panel-title">{group.title} {group.points.length > 0 && <span className="badge" data-status="neutral" data-variant="count">{group.points.length}</span>}</h5>
    {group.note && <p className="muted">{group.note}</p>}
    <ul className="signoff-list" role="list">{group.points.map(point => <PointRow key={pointKey(point)} point={point} record={'record' in point ? records?.find(item => item.id === point.record) : undefined} stale={stale} onSelectRef={onSelectRef} />)}</ul>
  </section>
}

export function SignOff({ project, view, canSign, ownerName, onSign, onSelectRef }: SignOffProps) {
  const [note, setNote] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [announcement, setAnnouncement] = useState('')
  const [showList, setShowList] = useState(false)
  const [showSettled, setShowSettled] = useState(false)
  const [showPrompt, setShowPrompt] = useState(false)
  const promptRef = useRef<HTMLPreElement>(null)
  const signRef = useRef<HTMLButtonElement>(null)
  const returnFocus = useRef(false)
  const listIdentity = JSON.stringify([view.jobId, view.evidenceRevision, view.points, view.simulation])
  const [confirmedList, setConfirmedList] = useState<string | null>(null)
  const confirmationOpen = confirming && view.state === 'needs-sign-off' && confirmedList === listIdentity
  useEffect(() => {
    if (view.state !== 'needs-sign-off' || confirmedList !== listIdentity) setConfirming(false)
  }, [view.state, confirmedList, listIdentity])
  useEffect(() => {
    if (!confirming && returnFocus.current) { signRef.current?.focus(); returnFocus.current = false }
  }, [confirming])
  useEffect(() => {
    function revealSelection() {
      const selection = window.getSelection()
      if (selection?.anchorNode && promptRef.current?.contains(selection.anchorNode)) setShowPrompt(true)
    }
    document.addEventListener('selectionchange', revealSelection)
    return () => document.removeEventListener('selectionchange', revealSelection)
  }, [])
  const records = view.evidenceRevision === project.revision ? project.design.evidence : undefined
  const missing = missingRisks(view.points)
  const firstBoard = firstBoardPoints(view.points)
  const settled = settledRecords(records, view.points)
  const signed = !!view.signOff
  const validSignOff = signed && view.state !== 'stale'
  const groups = pointGroups(view)
  const boardGroup = validSignOff ? groups.find(group => group.id === 'built-board') : undefined
  const visibleGroups = validSignOff ? groups.filter(group => group.id !== 'built-board') : groups

  function cancel() { returnFocus.current = true; setConfirming(false) }
  async function sign() {
    if (busy || !confirmationOpen) return
    setBusy(true)
    setError(null)
    try {
      await onSign(view.jobId, note)
      setConfirming(false)
      setAnnouncement('Signed off. The ZIP is available.')
      document.getElementById('package-signoff-title')?.focus()
    } catch (reason) {
      setError(reason instanceof ApiError && reason.status === 409 ? 'The package changed. Read the list again.' : reason instanceof Error ? reason.message : 'Could not sign off.')
      returnFocus.current = true
      setConfirming(false)
    } finally { setBusy(false) }
  }

  return <section id="package-signoff">
    {brokenPoints(view.points).length > 0 && <p>A check could not run, so the risks are not known. Run again.</p>}
    {missing.length > 0 && <div id="package-signoff-writeup" className="banner" data-tone="error">
      <p>{missingRisksText(missing.length)}</p>
      <div className="signoff-actions"><CopyButton target="package-signoff-prompt" name="" text={signOffPrompt(project.name, view.points)} source={promptRef} idleLabel="Copy prompt for your agent" />
        <button type="button" className="btn" data-variant="link" aria-expanded={showPrompt} aria-controls="package-signoff-prompt" onClick={() => setShowPrompt(!showPrompt)}>{showPrompt ? 'Hide prompt' : 'Show prompt'}</button></div>
      <pre id="package-signoff-prompt" className={showPrompt ? 'prompt-text' : 'prompt-text sr-only'} aria-hidden={!showPrompt} ref={promptRef}>{signOffPrompt(project.name, view.points)}</pre>
    </div>}
    {view.signOff && <>
      <dl id="package-signoff-record" className="kv">
        {view.signOff.name && <><dt>Signed off by</dt><dd>{view.signOff.name}</dd></>}
        <dt>Time</dt><dd><time dateTime={view.signOff.at}>{signedAt(view.signOff.at)}</time></dd><dt>Revision</dt><dd className="mono">{shortRevision(view.evidenceRevision ?? '')}</dd>
        {view.signOff.note && <><dt>Note</dt><dd>{view.signOff.note}</dd></>}
      </dl>
      <p className="muted">{validSignOff ? 'A design change or a new run ends this sign-off.' : 'This sign-off no longer counts. Run again, then sign off again.'}</p>
      {validSignOff && firstBoard.length > 0 && <div id="package-signoff-first-board" className="banner" data-tone="info">{firstBoardText(firstBoard.length)}</div>}
    </>}
    {view.state === 'needs-sign-off' && !canSign && <p id="package-signoff-who">{whoSignsText(ownerName)}</p>}
    <div id="package-signoff-list">
      {boardGroup && <Group group={boardGroup} records={records} stale={view.state === 'stale'} onSelectRef={onSelectRef} />}
      {validSignOff && <button type="button" className="btn signoff-list-toggle" data-variant="link" aria-expanded={showList} onClick={() => setShowList(!showList)}>{showList ? 'Hide the list' : `Show the list you signed (${view.points.length})`}</button>}
      {(!validSignOff || showList) && visibleGroups.map(group => <Group key={group.id} group={group} records={records} stale={view.state === 'stale'} onSelectRef={onSelectRef} />)}
      {(!validSignOff || showList) && settled.length > 0 && <section className="signoff-group" id="package-signoff-settled">
        <div className="signoff-group-heading"><h5 className="package-panel-title">Settled by your agent <span className="badge" data-status="neutral" data-variant="count">{settled.length}</span></h5>
        <button type="button" className="btn" data-variant="link" aria-expanded={showSettled} aria-controls="package-signoff-settled-list" onClick={() => setShowSettled(!showSettled)}>{showSettled ? 'Hide' : 'Show'}</button>
        </div>
        <ul id="package-signoff-settled-list" className="signoff-list" role="list" hidden={!showSettled}>{settled.map(record => <SettledRow key={record.id} record={record} />)}</ul>
      </section>}
    </div>
    <ErrorBanner id="package-signoff-error" message={error} onDismiss={() => setError(null)} />
    {view.state === 'needs-sign-off' && canSign && <div id="package-signoff-form" className="signoff-form">
      <p className="muted">With your sign-off you accept these points and release the files. It is not a certification. Trace places no order.</p>
      <label className="field-label" htmlFor="package-signoff-note">Note (optional)<textarea id="package-signoff-note" className="field-control" data-multiline maxLength={500} placeholder="For example, why you go ahead" value={note} onChange={event => setNote(event.target.value)} /></label>
      {confirmationOpen ? <InlineConfirm id="package-signoff-confirm" confirmLabel={busy ? 'Signing off…' : 'Sign off'} consequence={confirmationText(view)} disabled={busy} destructive={false} onConfirm={() => void sign()} onCancel={cancel} /> :
        <button ref={signRef} id="package-signoff-start" type="button" className="btn" data-variant="secondary" disabled={busy} onClick={() => { setError(null); setConfirmedList(listIdentity); setConfirming(true) }}>Sign off…</button>}
    </div>}
    <span id="package-signoff-status" className="sr-only" aria-live="polite">{announcement}</span>
  </section>
}
