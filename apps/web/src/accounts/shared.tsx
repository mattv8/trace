import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent, type KeyboardEventHandler, type ReactNode } from 'react'
import { request } from '../accountApi'
import './shared.css'

export interface Secret { title: string; value: string; hint: string }
interface Resource<T> { data: T | null; error: string | null; loading: boolean; reload: () => void }

const dateTimeFormatter = new Intl.DateTimeFormat(undefined, {
  year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
})
const dateFormatter = new Intl.DateTimeFormat(undefined, { year: 'numeric', month: 'short', day: 'numeric' })

export function formatTime(seconds: number | null): string {
  return seconds === null ? 'Never' : dateTimeFormatter.format(new Date(seconds * 1000))
}

export function formatDate(seconds: number): string {
  return dateFormatter.format(new Date(seconds * 1000))
}

export function messageOf(cause: unknown): string {
  return cause instanceof Error ? cause.message : 'Request failed'
}

export function useResource<T>(path: string): Resource<T> {
  const [result, setResult] = useState<{ path: string; version: number; data: T | null; error: string | null } | null>(null)
  const [version, setVersion] = useState(0)
  const reload = useCallback(() => setVersion(value => value + 1), [])
  useEffect(() => {
    let current = true
    request<T>(path).then(
      value => { if (current) setResult({ path, version, data: value, error: null }) },
      (cause: unknown) => { if (current) setResult(previous => ({ path, version, data: previous?.path === path ? previous.data : null, error: messageOf(cause) })) },
    )
    return () => { current = false }
  }, [path, version])
  const matching = result?.path === path ? result : null
  return { data: matching?.data ?? null, error: matching?.error ?? null, loading: matching?.version !== version, reload }
}

export function useAction() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  async function run<T>(task: () => Promise<T>): Promise<T | undefined> {
    setBusy(true)
    setError(null)
    try {
      return await task()
    } catch (cause) {
      setError(messageOf(cause))
      return undefined
    } finally {
      setBusy(false)
    }
  }
  return { busy, error, setError, run }
}

export function PageShell({ id, title, subtitle, controls, onClose, onKeyDownCapture, children }: {
  id: string; title: string; subtitle?: ReactNode; controls?: ReactNode; onClose: () => void; onKeyDownCapture?: KeyboardEventHandler<HTMLElement>; children: ReactNode
}) {
  return <section className="page account-page" data-ground="desk" id={id} aria-labelledby={`${id}-title`} onKeyDownCapture={onKeyDownCapture}>
    <div className="page-header">
      <div>
        <h2 className="page-title" id={`${id}-title`} tabIndex={-1}>{title}</h2>
        {subtitle && <p className="page-subtitle">{subtitle}</p>}
      </div>
      {controls}
      <button type="button" className="btn" data-variant="ghost" onClick={onClose}>Close</button>
    </div>
    <div className="page-body">{children}</div>
  </section>
}

export function ErrorBanner({ id, message, onDismiss }: { id?: string; message: string | null; onDismiss?: () => void }) {
  if (!message) return null
  return <div id={id} className="banner" data-tone="error" role="alert">
    <span>{message}</span>
    {onDismiss && <button type="button" className="btn banner-actions" data-variant="ghost" onClick={onDismiss}>Dismiss</button>}
  </div>
}

export function Panel({ id, title, description, action, error, onDismissError, children }: {
  id: string; title: string; description?: ReactNode; action?: ReactNode; error?: string | null
  onDismissError?: () => void; children: ReactNode
}) {
  return <section className="panel" id={id} aria-labelledby={`${id}-title`}>
    <div className="panel-header">
      <div>
        <h3 id={`${id}-title`} tabIndex={-1}>{title}</h3>
        {description && <p className="account-muted">{description}</p>}
      </div>
      {action}
    </div>
    <ErrorBanner id={`${id}-error`} message={error ?? null} onDismiss={onDismissError} />
    {children}
  </section>
}

export function ResourceStatus({ resource, label }: { resource: Resource<unknown>; label: string }) {
  if (resource.error) return <div className="banner" data-tone="error" role="alert">
    <span>Couldn't load {label}. {resource.error}</span>
    <button type="button" className="btn banner-actions" data-variant="secondary" onClick={resource.reload}>Retry</button>
  </div>
  if (resource.data !== null) return null
  return <div className="empty-state" data-inline role="status">
    <span className="spinner" aria-hidden="true" />
    <span>Loading {label}…</span>
  </div>
}

export function ConfirmAction({ label, confirmLabel, consequence, subject, disabled, onConfirm }: {
  label: string; confirmLabel: string; consequence?: ReactNode; subject?: string; disabled: boolean; onConfirm: () => void
}) {
  const [armed, setArmed] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const restoreFocus = useRef(false)
  useEffect(() => {
    if (!armed && restoreFocus.current) {
      restoreFocus.current = false
      triggerRef.current?.focus()
    }
  }, [armed])

  function cancel() {
    restoreFocus.current = true
    setArmed(false)
  }
  if (!armed) return <button ref={triggerRef} type="button" className="btn" data-variant="secondary" aria-label={subject ? `${label} ${subject}` : undefined} disabled={disabled} onClick={() => setArmed(true)}>{label}</button>
  return <InlineConfirm confirmLabel={confirmLabel} consequence={consequence} subject={subject} disabled={disabled} onCancel={cancel} onConfirm={() => { setArmed(false); onConfirm() }} />
}

export function InlineConfirm({ id, confirmLabel, cancelLabel = 'Cancel', consequence, subject, disabled, destructive = true, onConfirm, onCancel }: {
  id?: string; confirmLabel: string; cancelLabel?: string; consequence?: ReactNode; subject?: string; disabled: boolean
  destructive?: boolean; onConfirm: () => void; onCancel: () => void
}) {
  const cancelRef = useRef<HTMLButtonElement>(null)
  const consequenceId = useId()
  useEffect(() => { cancelRef.current?.focus() }, [])
  function onKeyDown(event: KeyboardEvent<HTMLSpanElement>) {
    if (event.key !== 'Escape') return
    event.stopPropagation()
    if (!destructive && disabled) return
    onCancel()
  }
  return <span id={id} className="confirm-action" data-armed="true" role="group" aria-describedby={consequence ? consequenceId : undefined} onKeyDown={onKeyDown}>
    {consequence && <span id={consequenceId} className="account-muted">{consequence}</span>}
    <span className="confirm-action-buttons">
      <button type="button" className={destructive ? 'btn account-destructive' : 'btn'} data-variant="secondary" aria-label={subject ? `${confirmLabel} ${subject}` : undefined} disabled={destructive && disabled} aria-disabled={!destructive && disabled || undefined} aria-describedby={consequence ? consequenceId : undefined} onClick={() => { if (destructive || !disabled) onConfirm() }}>{confirmLabel}</button>
      <button ref={cancelRef} type="button" className="btn" data-variant="ghost" aria-disabled={!destructive && disabled || undefined} onClick={() => { if (destructive || !disabled) onCancel() }}>{cancelLabel}</button>
    </span>
  </span>
}

export function CopyButton({ id, text, label = 'Copy', idleText = 'Copy', autoFocus = false }: { id?: string; text: string; label?: string; idleText?: string; autoFocus?: boolean }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  async function copy() {
    try {
      await navigator.clipboard.writeText(text)
      setState('copied')
    } catch {
      setState('failed')
    }
  }
  return <>
    <button id={id} type="button" className="btn" data-variant="secondary" aria-label={state === 'idle' ? label : undefined} autoFocus={autoFocus} onClick={() => void copy()}>{state === 'failed' ? 'Copy failed' : state === 'copied' ? 'Copied' : idleText}</button>
    <span className="sr-only" role="status">{state === 'copied' ? 'Copied' : state === 'failed' ? 'Copy failed. Select the text and copy it.' : ''}</span>
  </>
}

export function SecretBanner({ secret, secretFor, copyLabel, onDismiss }: {
  secret: Secret; secretFor: string; copyLabel: string; onDismiss: () => void
}) {
  return <div className="banner account-secret" data-tone="info" data-secret-for={secretFor} role="group" aria-label={secret.title} onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation() }}>
    <div className="account-secret-body">
      <strong>{secret.title}</strong>
      <code className="mono secret-value">{secret.value}</code>
      <span className="account-muted">{secret.hint}</span>
    </div>
    <div className="banner-actions account-secret-actions">
      <CopyButton key={secret.value} text={secret.value} label={copyLabel} autoFocus />
      <button type="button" className="btn" data-variant="ghost" onClick={onDismiss}>Dismiss</button>
    </div>
  </div>
}
