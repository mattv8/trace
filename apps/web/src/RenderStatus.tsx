import type { ReactNode } from 'react'
import { needsRender } from './renderStatus'
import type { RenderState } from './renderStatus'

export interface RenderNoticeProps {
  state: RenderState
  /** What to do in Checks once renders are ready; null shows nothing. */
  actionNotice: string | null
  unreachable: boolean
  onChecks?: () => void
}

export function hasRenderNotice({ state, actionNotice, unreachable, onChecks }: RenderNoticeProps): boolean {
  return unreachable || state === 'failed' || state === 'outdated' || state === 'missing' ||
    (state === 'ready' && !!actionNotice && !!onChecks)
}

export function RenderNotice({ state, actionNotice, unreachable, onChecks }: RenderNoticeProps): ReactNode {
  let content: ReactNode
  if (unreachable) content = <><i className="status-dot error" aria-hidden="true" /><span className="render-notice-error">Can’t reach server</span></>
  else if (state === 'failed') content = <><span className="render-notice-error">Render stopped</span>{onChecks && <button className="btn" data-variant="link" onClick={onChecks}>View checks</button>}</>
  else if (state === 'ready' && actionNotice && onChecks) content = <button className="btn" data-variant="link" onClick={onChecks}>{actionNotice}</button>
  else if (state === 'outdated') content = 'Renders out of date'
  else if (state === 'missing') content = 'No renders yet'
  else if (state === 'queued') content = <span className="sr-only">Renders queued</span>
  else if (state === 'running') content = <span className="sr-only">Rendering</span>
  else return null
  return <span className="render-notice">{content}</span>
}

export function UpdateRendersButton({ state, starting, enabled, title, onRun }: {
  state: RenderState
  starting: boolean
  enabled: boolean
  title?: string
  onRun: () => void
}): ReactNode {
  const inactive = !enabled || starting || state === 'queued' || state === 'running'
  const label = starting || state === 'queued' ? 'Queued…' : state === 'running' ? 'Rendering…' : 'Update renders'
  return <button id="update-renders" className="btn" data-variant={!inactive && needsRender(state) ? 'primary' : 'secondary'}
    aria-disabled={inactive} title={title} onClick={() => { if (!inactive) onRun() }}>
    {(starting || state === 'queued' || state === 'running') && <span className="spinner" aria-hidden="true" />}{label}
  </button>
}
