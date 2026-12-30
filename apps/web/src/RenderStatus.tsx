import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import type { RenderState } from './renderStatus'

export interface RenderNoticeProps {
  state: RenderState
  /** What to do in Checks once renders are ready; null shows nothing. */
  actionNotice: string | null
  unreachable: boolean
  onChecks?: () => void
  announceUpdated?: boolean
}

export function hasRenderNotice({ state, actionNotice, unreachable, onChecks }: RenderNoticeProps): boolean {
  return unreachable || state === 'failed' ||
    (state === 'ready' && !!actionNotice && !!onChecks)
}

export function RenderNotice({ state, actionNotice, unreachable, onChecks, announceUpdated = false }: RenderNoticeProps): ReactNode {
  const previousState = useRef(state)
  const [showUpdated, setShowUpdated] = useState(false)
  const justUpdated = announceUpdated && state === 'ready' && (previousState.current === 'queued' || previousState.current === 'running')
  useEffect(() => {
    if (justUpdated) setShowUpdated(true)
    else if (state !== 'ready') setShowUpdated(false)
    previousState.current = state
  }, [state, justUpdated])
  const updatedNote = announceUpdated && (justUpdated || showUpdated) && state === 'ready'
    ? <span className="sr-only">Renders updated</span>
    : null
  let content: ReactNode
  if (unreachable) content = <><i className="status-dot error" aria-hidden="true" /><span className="render-notice-error">Can’t reach server</span></>
  else if (state === 'failed') content = <><span className="render-notice-error">Render stopped</span>{onChecks && <button className="btn" data-variant="link" onClick={onChecks}>View checks</button>}</>
  else if (state === 'ready' && actionNotice && onChecks) content = <><button className="btn" data-variant="link" onClick={onChecks}>{actionNotice}</button>{updatedNote}</>
  else if (state === 'queued') content = <span className="sr-only">Renders queued</span>
  else if (state === 'running') content = <span className="sr-only">Rendering</span>
  else if (updatedNote) content = updatedNote
  else return null
  return <span className="render-notice">{content}</span>
}

export function UpdateRendersButton({ state, starting, enabled, visible = true, title, onRun }: {
  state: RenderState
  starting: boolean
  enabled: boolean
  visible?: boolean
  title?: string
  onRun: () => void
}): ReactNode {
  const focusedRef = useRef(false)
  const wasVisibleRef = useRef(visible)
  useLayoutEffect(() => {
    if (wasVisibleRef.current && !visible && focusedRef.current) {
      if (document.activeElement === document.body || !document.activeElement) {
        document.getElementById(window.matchMedia('(max-width: 719px)').matches ? 'menu-trigger' : 'revision-picker')?.focus()
      }
      focusedRef.current = false
    }
    wasVisibleRef.current = visible
  }, [visible])
  const isUpdating = starting || state === 'queued' || state === 'running'
  const inactive = !enabled || isUpdating
  const label = starting || state === 'queued' ? 'Queued…' : state === 'running' ? 'Rendering…' : 'Update renders'
  if (!visible) return null
  return <button id="update-renders" type="button" className="app-bar-update"
    aria-disabled={inactive} data-rendering={isUpdating ? 'true' : undefined} title={title}
    onFocus={() => { focusedRef.current = true }}
    onBlur={event => {
      if (event.relatedTarget !== null) focusedRef.current = false
      else {
        const button = event.currentTarget
        queueMicrotask(() => { if (wasVisibleRef.current && document.activeElement !== button) focusedRef.current = false })
      }
    }} onClick={() => { if (!inactive) onRun() }}>
    {isUpdating && <span className="spinner" aria-hidden="true" />}{label}
  </button>
}
