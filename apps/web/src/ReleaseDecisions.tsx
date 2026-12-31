import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { formatRevision, type RevisionMeta } from './RevisionSelect'
import type { FormEvent, KeyboardEvent } from 'react'
import type { createApi } from './api'
import type { Project, ReleaseDecision, ReleaseDecisionAuthor, ReleaseDecisionKind, ReleaseDecisionsView } from './types'
import { canRenderReleaseDecisionVisual, ReleaseDecisionVisual } from './ReleaseDecisionVisual'
import './ReleaseDecisions.css'

type Api = ReturnType<typeof createApi>
type Snapshot = { key: string; data: ReleaseDecisionsView | null; error: string; loading: boolean; saving: boolean }
const REFRESH_INTERVAL_MS = 5000

export function useReleaseDecisions(project: Project | null, api: Api) {
  const name = project?.name ?? ''
  const revision = project?.revision ?? ''
  const key = JSON.stringify([name, revision])
  const scope = useRef(key)
  const sequence = useRef(0)
  const writing = useRef(false)
  const refreshAfterWrite = useRef(false)
  const refreshing = useRef(false)
  const hasError = useRef(false)
  const latestFingerprint = useRef<string | null>(null)
  if (scope.current !== key) {
    scope.current = key
    sequence.current++
    writing.current = false
    refreshAfterWrite.current = false
    refreshing.current = false
    hasError.current = false
    latestFingerprint.current = null
  }
  const [snapshot, setSnapshot] = useState<Snapshot>({ key, data: null, error: '', loading: !!name, saving: false })
  const current = snapshot.key === key ? snapshot : { key, data: null, error: '', loading: !!name, saving: false }

  const reload = useCallback(() => {
    if (writing.current) {
      refreshAfterWrite.current = true
      return
    }
    const request = ++sequence.current
    if (!name || !revision) {
      setSnapshot({ key, data: null, error: '', loading: false, saving: false })
      return
    }
    refreshing.current = true
    setSnapshot(previous => previous.key === key
      ? { ...previous, loading: !previous.data }
      : { key, data: null, error: '', loading: true, saving: false })
    api.releaseDecisions(name, revision).then(data => {
      if (scope.current !== key || sequence.current !== request) return
      if (data.revision !== revision) throw new Error('Release decisions belong to a different revision.')
      refreshing.current = false
      hasError.current = false
      latestFingerprint.current = data.fingerprint
      setSnapshot({ key, data, error: '', loading: false, saving: false })
    }).catch(error => {
      if (scope.current === key && sequence.current === request) {
        refreshing.current = false
        hasError.current = true
        setSnapshot(previous => previous.key === key
          ? { ...previous, error: error instanceof Error ? error.message : String(error), loading: false }
          : { key, data: null, error: error instanceof Error ? error.message : String(error), loading: false, saving: false })
      }
    })
  }, [api, key, name, revision])

  useEffect(() => {
    reload()
    const timer = name && revision ? setInterval(() => { if (document.visibilityState !== 'hidden' && !refreshing.current && !hasError.current) reload() }, REFRESH_INTERVAL_MS) : null
    return () => { if (timer !== null) clearInterval(timer); sequence.current++ }
  }, [name, revision, reload])

  const mutate = async (action: (data: ReleaseDecisionsView) => Promise<ReleaseDecisionsView>): Promise<boolean> => {
    if (!current.data || current.saving || current.loading || current.error || writing.current || current.data.fingerprint !== latestFingerprint.current) return false
    // A write supersedes an in-flight background read. The server checks the fingerprint.
    refreshing.current = false
    writing.current = true
    const request = ++sequence.current
    let succeeded = false
    setSnapshot({ ...current, saving: true, error: '' })
    try {
      const data = await action(current.data)
      if (scope.current !== key || sequence.current !== request) return false
      if (data.revision !== revision) throw new Error('Release decisions belong to a different revision.')
      latestFingerprint.current = data.fingerprint
      hasError.current = false
      succeeded = true
      setSnapshot({ key, data, error: '', loading: false, saving: false })
      return true
    } catch (error) {
      if (scope.current === key && sequence.current === request) {
        hasError.current = true
        setSnapshot(previous => previous.key === key ? { ...previous, error: error instanceof Error ? error.message : String(error), loading: false, saving: false } : previous)
      }
      return false
    } finally {
      if (scope.current === key && sequence.current === request) {
        writing.current = false
        const refresh = refreshAfterWrite.current && succeeded
        refreshAfterWrite.current = false
        if (refresh) reload()
      }
    }
  }
  const record = (itemId: string, kind: ReleaseDecisionKind, reason: string) => {
    const text = reason.trim()
    if (!text) return Promise.resolve(false)
    return mutate(data => api.recordReleaseDecision(name, { expected: revision, fingerprint: data.fingerprint, item_id: itemId, kind, reason: text }))
  }
  const withdraw = (decisionId: string) =>
    mutate(data => api.withdrawReleaseDecision(name, { expected: revision, fingerprint: data.fingerprint, withdraw: decisionId }))
  return { data: current.data, error: current.error, loading: current.loading, saving: current.saving, reload, record, withdraw }
}

export type ReleaseDecisionsState = ReturnType<typeof useReleaseDecisions>

function Attribution({ writer }: { writer: ReleaseDecisionAuthor }) {
  return <span className="release-decision-author">
    <span>{writer.name || writer.client || (writer.kind === 'agent' ? 'Agent' : 'Person')}</span>
    {writer.name && writer.client && <span>{writer.client}</span>}
    {writer.kind === 'agent' && <span className="badge" data-status="neutral" data-variant="tag">Agent</span>}
  </span>
}

const decisionLabels: Record<ReleaseDecisionKind, string> = {
  bypass: 'Bypass once', risk: 'Accept risk', false_positive: 'False positive', override: 'Firmware override',
}

function DecisionDetails({ decision }: { decision: ReleaseDecision }) {
  return <div className="release-decision-details">
    <p>Decision: {decisionLabels[decision.kind]}</p>
    <p>Reason: {decision.reason}</p>
    <p>Recorded by <Attribution writer={decision.author} /> <time dateTime={decision.created}>{localTime(decision.created)}</time></p>
  </div>
}

function localTime(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

export function ReleaseDecisions({ state, project, readOnly, onChanged, primary = false, packageSnapshot, onOpenFirmwareLab }: { state: ReleaseDecisionsState; project?: RevisionMeta; readOnly: boolean; onChanged: () => void; primary?: boolean; packageSnapshot?: ReleaseDecisionsView; onOpenFirmwareLab?: () => void }) {
  const prefix = useId()
  const actions = useRef(new Map<string, HTMLButtonElement>())
  const heading = useRef<HTMLHeadingElement>(null)
  const fallbackAction = useRef('')
  const [restoreFocus, setRestoreFocus] = useState<string | null>(null)
  const [itemId, setItemId] = useState<string | null>(null)
  const [kind, setKind] = useState<ReleaseDecisionKind>('risk')
  const [reason, setReason] = useState('')
  const [withdrawId, setWithdrawId] = useState<string | null>(null)
  const [draftScope, setDraftScope] = useState('')
  const [draftFingerprint, setDraftFingerprint] = useState('')
  const [actionKey, setActionKey] = useState('')
  const activeScope = JSON.stringify([state.data?.revision])
  const formItem = draftScope === activeScope ? itemId : null
  const withdrawal = draftScope === activeScope ? withdrawId : null
  const disabled = state.saving || state.loading || !!state.error
  const draftStale = !!formItem && draftFingerprint !== state.data?.fingerprint
  const cancel = () => { setItemId(null); setWithdrawId(null); setReason(''); setRestoreFocus(actionKey) }
  useEffect(() => {
    if (!restoreFocus || state.loading || state.saving) return
    const target = actions.current.get(restoreFocus) ?? actions.current.get(fallbackAction.current)
    if (target && !target.disabled) target.focus()
    else heading.current?.focus()
    setRestoreFocus(null)
  }, [restoreFocus, state.loading, state.saving, state.data])
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!formItem || !reason.trim() || readOnly || disabled || draftStale) return
    if (await state.record(formItem, kind, reason)) { cancel(); onChanged() }
  }
  const keyDown = (event: KeyboardEvent<HTMLFormElement>) => {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); cancel() }
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
      event.preventDefault()
      event.currentTarget.requestSubmit()
    }
  }
  const withdrawalControls = (decision: ReleaseDecision, buttonLabel: string, context: string, key: string) => {
    if (readOnly) return null
    if (withdrawal !== decision.id) return <button ref={node => { if (node) actions.current.set(key, node); else actions.current.delete(key) }} aria-describedby={context} className="btn" data-variant="secondary" disabled={disabled} onClick={() => { fallbackAction.current = `item:${decision.item_id}`; setActionKey(key); setDraftScope(activeScope); setWithdrawId(decision.id); setItemId(null) }}>{buttonLabel}</button>
    return <div data-withdraw-decision={decision.id} onKeyDown={event => { if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); cancel() } }}>
      <p>Withdrawing removes this exception from future release checks.</p>
      <div className="release-decision-actions">
        <button className="btn" data-variant="secondary" disabled={disabled} onClick={async () => { if (await state.withdraw(decision.id)) { cancel(); onChanged() } }}>Confirm withdrawal</button>
        <button className="btn" data-variant="ghost" autoFocus onClick={cancel}>Cancel</button>
      </div>
    </div>
  }
  if (!state.loading && !state.error && !state.data?.items.length && !state.data?.history.length && !itemId) return null
  const firstUnanswered = state.data?.items.find(item => !item.decision)?.id
  return <section id="release-decisions" aria-labelledby="release-decisions-title">
    <h3 id="release-decisions-title" ref={heading} tabIndex={-1}>Release decisions</h3>
    {state.loading && <p role="status">Loading release decisions…</p>}
    {state.error && <div id="release-decision-error" className="banner" data-tone="error" role="alert"><p>{state.error} Refresh the decisions before trying again.</p><button className="btn" data-variant="secondary" disabled={state.loading} onClick={state.reload}>Retry</button></div>}
    {state.data && <>
      <div id="release-decision-items">
        {state.data.items.map(item => {
          const context = `${prefix}-item-${encodeURIComponent(item.id)}`
          const captionId = `${context}-visual`
          const rawVisual = state.data?.visuals?.[item.id]
          const hasVisual = canRenderReleaseDecisionVisual(rawVisual)
          const action = `item:${item.id}`
          const packageDecision = packageSnapshot?.revision === state.data?.revision ? packageSnapshot?.items.find(entry => entry.id === item.id)?.decision : null
          const packageBypass = packageDecision?.kind === 'bypass' && !!packageDecision.job_id && state.data?.history.some(entry => entry.id === packageDecision.id && !entry.withdrawn && entry.job_id === packageDecision.job_id)
          return <article className="release-decision-item" data-release-item={item.id} data-has-visual={hasVisual ? 'true' : undefined} key={item.id}>
          <div className="release-decision-main">
          <h4 id={context}>{item.title}</h4>
          <p>{item.detail}</p>
          <p>Original result: {item.kind === 'firmware' ? 'Failed firmware qualification' : 'Simulation warning'}</p>
          {packageBypass && <p>Bypassed for this package</p>}
          {item.decision ? <DecisionDetails decision={item.decision} /> : <p>{packageBypass ? 'The next build needs a new decision.' : 'Decision: Not recorded'}</p>}
          {!readOnly && !item.decision && formItem !== item.id && <button ref={node => { if (node) actions.current.set(action, node); else actions.current.delete(action) }} aria-describedby={hasVisual ? `${context} ${captionId}` : context} className="btn" data-variant={primary && firstUnanswered === item.id ? 'primary' : 'secondary'} disabled={disabled} onClick={() => { setActionKey(action); setDraftScope(activeScope); setDraftFingerprint(state.data!.fingerprint); setItemId(item.id); setKind(item.kind === 'firmware' ? 'override' : 'risk'); setReason(''); setWithdrawId(null) }}>{item.kind === 'firmware' ? 'Override…' : 'Decide…'}</button>}
          {item.decision && withdrawalControls(item.decision, 'Withdraw decision', context, action)}
          {!readOnly && !item.decision && formItem === item.id && <form data-decision-form={item.id} onSubmit={submit} onKeyDown={keyDown}>
            {item.kind === 'simulation' && <fieldset data-decision-choices={item.id} className="release-decision-choices">
              <legend>Decision</legend>
              <label><input type="radio" name={`decision-${item.id}`} value="bypass" checked={kind === 'bypass'} onChange={() => setKind('bypass')} /> Bypass once — applies to the next build only.</label>
              <label><input type="radio" name={`decision-${item.id}`} value="risk" checked={kind === 'risk'} onChange={() => setKind('risk')} /> Accept risk — records that the warning is accepted.</label>
              <label><input type="radio" name={`decision-${item.id}`} value="false_positive" checked={kind === 'false_positive'} onChange={() => setKind('false_positive')} /> False positive — records that the warning is not applicable.</label>
            </fieldset>}
            {item.kind === 'firmware' && <p>Override this firmware qualification failure. The original failure remains recorded.</p>}
            <label>Reason for {item.kind === 'firmware' ? 'override' : 'decision'} <textarea autoFocus className="field-control" data-multiline maxLength={2000} value={reason} onChange={event => setReason(event.target.value)} required /></label>
            {draftStale && <div role="alert"><p>The finding changed. Review it before saving your draft.</p><button className="btn" type="button" data-variant="secondary" disabled={disabled} onClick={() => setDraftFingerprint(state.data!.fingerprint)}>Use current finding</button></div>}
            <div className="release-decision-actions"><button className="btn" data-variant="secondary" disabled={disabled || draftStale || !reason.trim()} type="submit">Save decision</button>
              <button className="btn" data-variant="ghost" type="button" onClick={cancel}>Cancel</button></div>
          </form>}
          </div>
          {hasVisual && <ReleaseDecisionVisual visual={rawVisual} captionId={captionId} onOpenFirmwareLab={onOpenFirmwareLab} />}
          </article>})}
      </div>
      {formItem && !state.data.items.some(item => item.id === formItem && !item.decision) && <div className="release-decision-draft" data-decision-fallback-form><p>This finding changed or is no longer available. Your unsaved reason:</p><textarea className="field-control" data-multiline aria-label="Unsaved reason" value={reason} onChange={event => setReason(event.target.value)} /><button className="btn" data-variant="ghost" onClick={cancel}>Discard draft</button></div>}
      {state.data.history.length > 0 && <details id="release-decision-history">
        <summary>Decision history ({state.data.history.length})</summary>
        <div>{state.data.history.map(decision => <article data-release-decision={decision.id} key={decision.id}>
          <h4 id={`${prefix}-history-${encodeURIComponent(decision.id)}`}>{decision.title || decision.item_id}</h4>
          {decision.detail && <p>{decision.detail}</p>}
          <DecisionDetails decision={decision} />
          <p>Item: {decision.item_id}</p>
          <p>Revision: {formatRevision(project, decision.revision)}</p>
          {decision.job_id && <p>Job: {decision.job_id}</p>}
          {decision.withdrawn && <p>Withdrawn {decision.withdrawn_by && <>by <Attribution writer={decision.withdrawn_by} /></>} {decision.withdrawn_at && <time dateTime={decision.withdrawn_at}>{localTime(decision.withdrawn_at)}</time>}</p>}
          {decision.kind === 'bypass' && !!decision.job_id && !decision.withdrawn && !state.data!.items.some(item => item.decision?.id === decision.id) && withdrawalControls(decision, 'Withdraw bypass', `${prefix}-history-${encodeURIComponent(decision.id)}`, `history:${decision.id}`)}
        </article>)}</div>
      </details>}
    </>}
  </section>
}
