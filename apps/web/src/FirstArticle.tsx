import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { InlineConfirm } from './accounts/shared'
import type { createApi } from './api'
import { requiresFirstArticleApproval } from './package'
import type { FirstArticle as FirstArticleRecord, Project } from './types'

type Api = ReturnType<typeof createApi>
export type FirstArticleState = { requiresApproval: boolean; approved: boolean }

/** Without a record the build stays open: the package gate still blocks what is not approved. */
const WITHOUT_RECORD: FirstArticleState = { requiresApproval: false, approved: false }

type Props = {
  api: Api
  project: string
  revision: string
  current: boolean
  readOnly: boolean
  /** Not called until the record has loaded or failed to load. */
  onStateChange?: (state: FirstArticleState) => void
  onApproved?: () => void
  latestExploratory?: string[]
}

function isApproved(record: FirstArticleRecord): boolean {
  return !!record.approved_by && !!record.approved_at && !!record.fingerprint
}

function stateOf(record: FirstArticleRecord): FirstArticleState {
  return { requiresApproval: requiresFirstArticleApproval(record), approved: isApproved(record) }
}

/** Whether the owner has to accept bench checks before a build. The state is null until the record has loaded or failed to load. */
export function useFirstArticleState(project: Project | null, api: Api, enabled: boolean): { state: FirstArticleState | null; reload: () => void } {
  const [answer, setAnswer] = useState<{ key: string; state: FirstArticleState } | null>(null)
  const [reloads, setReloads] = useState(0)
  const name = project?.name ?? ''
  const revision = project?.revision ?? ''
  const key = JSON.stringify([name, revision])
  useEffect(() => {
    setAnswer(null)
    if (!enabled) return
    let active = true
    const settle = (state: FirstArticleState) => { if (active) setAnswer({ key, state }) }
    void api.firstArticle(name, revision).then(record => settle(record.revision === revision ? stateOf(record) : WITHOUT_RECORD), () => settle(WITHOUT_RECORD))
    return () => { active = false }
  }, [api, name, revision, key, enabled, reloads])
  const reload = useCallback(() => setReloads(count => count + 1), [])
  return { state: enabled && answer?.key === key ? answer.state : null, reload }
}

export function FirstArticle({ api, project, revision, current, readOnly, onStateChange, onApproved, latestExploratory = [] }: Props) {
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

  const reportRecord = useCallback((value: FirstArticleRecord) => {
    onStateChange?.(stateOf(value))
  }, [onStateChange])
  const reportApprovalLost = () => {
    onStateChange?.({ requiresApproval: true, approved: false })
  }

  useEffect(() => {
    let active = true
    const failLoad = (message: string) => {
      setError(message)
      onStateChange?.(WITHOUT_RECORD)
    }
    generation.current++
    setRecord(null)
    setError('')
    setConfirming(false)
    setBusy(false)
    void api.firstArticle(project, revision).then(value => {
      if (!active) return
      if (value.revision !== revision) { failLoad('The approval is for another revision. Retry.'); return }
      setRecord(value)
      reportRecord(value)
    }, (cause: unknown) => {
      if (active) failLoad(cause instanceof Error ? cause.message : 'Could not load the bench checks.')
    })
    return () => { active = false; generation.current++ }
  }, [api, project, revision, reload, onStateChange, reportRecord])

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
        reportApprovalLost()
        setError('The approval changed. Reload and review the deferrals again.')
        return
      }
      const next = { ...value, requires_first_article: value.requires_first_article ?? record.requires_first_article }
      setRecord(next)
      reportRecord(next)
      setConfirming(false)
      if (isApproved(next)) onApproved?.()
    }, (cause: unknown) => {
      if (generation.current !== version) return
      setRecord(null)
      reportApprovalLost()
      setConfirming(false)
      setError(cause instanceof Error ? cause.message : 'Could not approve the prototype build.')
    }).finally(() => { if (generation.current === version) setBusy(false) })
  }

  if (record && !requiresFirstArticleApproval(record)) return null
  if (!record && !error) return <p id="package-first-article-loading" className="muted">Checking for post-build bench checks…</p>
  return <section id="package-first-article">
    <h4 className="package-panel-title">Post-build bench checks</h4>
    {error && <div id="package-first-article-error" className="banner" data-tone="error" role="alert"><p>{error}</p><button type="button" className="btn" data-variant="secondary" onClick={() => setReload(value => value + 1)}>Retry</button></div>}
    {record && <>
      <p>These checks need the built board, so this package is for a prototype only. Production still requires the measurements.</p>
      {record.deferred.length > 0 && <ul id="package-first-article-deferrals" role="list">{record.deferred.map(item => <li className="record-row" data-deferral-id={item.id} key={item.id}>
        <strong>{item.id}</strong><dl className="kv"><dt>Responsible</dt><dd>{item.responsible}</dd><dt>Action</dt><dd>{item.action}</dd><dt>Limit</dt><dd>{item.limit}</dd>{item.risk && <><dt>Risk</dt><dd>{item.risk}</dd></>}</dl>
      </li>)}</ul>}
      {!!record.exploratory?.length && <section id="first-article-models"><h5 className="package-panel-title">Exploratory simulations</h5>
        <ul>{record.exploratory.map(item => <li key={item}>{item}</li>)}</ul>
      </section>}
      {!!latestOnly.length && <section id="package-exploratory"><h5 className="package-panel-title">Latest run: exploratory simulations</h5><ul role="list">{latestOnly.map(item => <li key={item}>{item}</li>)}</ul></section>}
      {isApproved(record) ? <p>Approved by {record.approved_by} at {record.approved_at}.</p>
        : current && !readOnly && record.can_approve && record.fingerprint
          ? busy ? <p role="status">Approving prototype build…</p>
            : confirming ? <InlineConfirm id="package-first-article-confirm" confirmLabel="Approve prototype build" consequence="You accept building this revision with these bench checks and exploratory simulations still open. The package is for a prototype only, and production still requires the measurements." destructive={false} disabled={false} onCancel={() => { returnFocus.current = true; setConfirming(false) }} onConfirm={approve} />
            : <button ref={reviewButton} type="button" className="btn" data-variant="secondary" onClick={() => setConfirming(true)}>Review approval…</button>
          : <p className="muted">Only a signed-in project owner can approve the current revision.</p>}
    </>}
  </section>
}
