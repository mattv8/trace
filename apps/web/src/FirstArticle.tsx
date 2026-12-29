import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { InlineConfirm } from './accounts/shared'
import type { createApi } from './api'
import type { FirstArticle as FirstArticleRecord } from './types'

type Props = {
  api: ReturnType<typeof createApi>
  project: string
  revision: string
  current: boolean
  readOnly: boolean
  onApproval: (approved: boolean) => void
  onApproved?: () => void
  latestExploratory?: string[]
}

export function FirstArticle({ api, project, revision, current, readOnly, onApproval, onApproved, latestExploratory = [] }: Props) {
  const [record, setRecord] = useState<FirstArticleRecord | null>(null)
  const [error, setError] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [reload, setReload] = useState(0)
  const generation = useRef(0)
  const reviewButton = useRef<HTMLButtonElement>(null)
  const returnFocus = useRef(false)
  const latestOnly = latestExploratory.filter(item => !record?.exploratory?.includes(item))
  useLayoutEffect(() => {
    if (!confirming && returnFocus.current && reviewButton.current) {
      returnFocus.current = false
      reviewButton.current.focus()
    }
  }, [confirming])

  useEffect(() => {
    let active = true
    generation.current++
    onApproval(false)
    setRecord(null)
    setError('')
    setConfirming(false)
    setBusy(false)
    void api.firstArticle(project, revision).then(value => {
      if (!active) return
      if (value.revision !== revision) { setError('The approval is for another revision. Retry.'); return }
      setRecord(value)
      onApproval(!!value.approved_by && !!value.approved_at && !!value.fingerprint)
    }, (cause: unknown) => {
      if (active) setError(cause instanceof Error ? cause.message : 'Could not load first-article approval.')
    })
    return () => { active = false; generation.current++ }
  }, [api, project, revision, reload, onApproval])

  useEffect(() => {
    if (!current || readOnly) setConfirming(false)
  }, [current, readOnly])

  const approve = () => {
    if (!record || !current || readOnly || !record.can_approve || busy || !record.fingerprint) return
    const fingerprint = record.fingerprint
    const version = generation.current
    setBusy(true)
    setError('')
    void api.approveFirstArticle(project, revision, fingerprint).then(value => {
      if (generation.current !== version) return
      if (value.revision !== revision || value.fingerprint !== fingerprint) {
        setRecord(null)
        onApproval(false)
        setError('The approval changed. Reload and review the deferrals again.')
        return
      }
      setRecord(value)
      onApproval(!!value.approved_by && !!value.approved_at)
      setConfirming(false)
      if (value.approved_by && value.approved_at) onApproved?.()
    }, (cause: unknown) => {
      if (generation.current !== version) return
      setRecord(null)
      onApproval(false)
      setConfirming(false)
      setError(cause instanceof Error ? cause.message : 'Could not approve first article.')
    }).finally(() => { if (generation.current === version) setBusy(false) })
  }

  return <section id="package-first-article">
    <p>This package is for a prototype only. Simulations without a physical comparison remain exploratory. Production still requires the measurements.</p>
    {error && <div id="package-first-article-error" className="banner" data-tone="error" role="alert"><p>{error}</p><button type="button" className="btn" data-variant="secondary" onClick={() => setReload(value => value + 1)}>Retry</button></div>}
    {!record && !error && <p className="muted">Loading first-article review…</p>}
    {record && <>
      {!!record.exploratory?.length && <section id="first-article-models"><h5 className="package-panel-title">Exploratory simulations</h5>
        <ul>{record.exploratory.map(item => <li key={item}>{item}</li>)}</ul>
      </section>}
      <h5 className="package-panel-title">Deferred built-board measurements</h5>
      {record.deferred.length ? <ul id="package-first-article-deferrals" role="list">{record.deferred.map(item => <li className="record-row" data-deferral-id={item.id} key={item.id}>
        <strong>{item.id}</strong><dl className="kv"><dt>Responsible</dt><dd>{item.responsible}</dd><dt>Action</dt><dd>{item.action}</dd><dt>Limit</dt><dd>{item.limit}</dd>{item.risk && <><dt>Risk</dt><dd>{item.risk}</dd></>}</dl>
      </li>)}</ul> : <p className="muted">No built-board measurements deferred. Approval is still required.</p>}
      {record.approved_by && record.approved_at ? <p>Approved by {record.approved_by} at {record.approved_at}.</p>
        : current && !readOnly && record.can_approve && record.fingerprint
          ? busy ? <p role="status">Approving first article…</p>
            : confirming ? <InlineConfirm id="package-first-article-confirm" confirmLabel="Approve first article" consequence="Approve these deferrals and exploratory simulations for this revision. Production checks remain required." destructive={false} disabled={false} onCancel={() => { returnFocus.current = true; setConfirming(false) }} onConfirm={approve} />
            : <button ref={reviewButton} type="button" className="btn" data-variant="secondary" onClick={() => setConfirming(true)}>Review approval…</button>
          : <p className="muted">Only a signed-in project owner can approve the current revision.</p>}
    </>}
    {!!latestOnly.length && <section id="package-exploratory"><h5 className="package-panel-title">Latest run: exploratory simulations</h5><ul role="list">{latestOnly.map(item => <li key={item}>{item}</li>)}</ul></section>}
  </section>
}
