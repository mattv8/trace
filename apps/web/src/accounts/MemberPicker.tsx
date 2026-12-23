import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { request } from '../accountApi'

export interface Candidate { user_id: string; display_name: string; email: string; current_role: 'owner' | 'editor' | 'viewer' | null }

export function MemberPicker({ projectName, value, picked, disabled, open, onOpenChange, onValueChange, onPick }: {
  projectName: string; value: string; picked: Candidate | null; disabled: boolean
  open: boolean; onOpenChange: (open: boolean) => void
  onValueChange: (value: string) => void; onPick: (candidate: Candidate | null) => void
}) {
  const [results, setResults] = useState<Candidate[]>([])
  const [resultsQuery, setResultsQuery] = useState('')
  const [active, setActive] = useState<string | null>(null)
  const [state, setState] = useState<'idle' | 'searching' | 'done' | 'failed'>('idle')
  const sequence = useRef(0)
  const focused = useRef(false)
  const trimmed = value.trim()
  useEffect(() => {
    const current = ++sequence.current
    if (trimmed.length < 2 || picked) { setActive(null); return }
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      setActive(null); setState('searching'); if (focused.current) onOpenChange(true)
      request<Candidate[]>(`/api/projects/${encodeURIComponent(projectName)}/candidates?q=${encodeURIComponent(trimmed)}`, 'GET', undefined, controller.signal).then(
        candidates => { if (sequence.current === current) { setResults(candidates); setResultsQuery(trimmed); setActive(null); setState('done') } },
        (cause: unknown) => { if (cause instanceof DOMException && cause.name === 'AbortError') return; if (sequence.current === current) { setResults([]); setResultsQuery(trimmed); setActive(null); setState('failed') } },
      )
    }, 150)
    return () => { window.clearTimeout(timer); controller.abort(); sequence.current++ }
  }, [projectName, trimmed, picked, onOpenChange])
  function pick(candidate: Candidate) {
    onValueChange(candidate.display_name); onPick(candidate); onOpenChange(false); setActive(null)
  }
  const visible = !picked && open && trimmed.length >= 2
  const matchingState = resultsQuery === trimmed ? state : 'searching'
  const readyResults = visible && matchingState !== 'searching' && matchingState !== 'failed' && resultsQuery === trimmed && results.length > 0
  function keyDown(event: KeyboardEvent<HTMLInputElement>) {
    const selectable = readyResults ? results.filter(candidate => !candidate.current_role) : []
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (!selectable.length) return
      event.preventDefault(); onOpenChange(true)
      const index = selectable.findIndex(candidate => candidate.user_id === active)
      const next = event.key === 'ArrowDown' ? (index + 1) % selectable.length : (index <= 0 ? selectable.length - 1 : index - 1)
      setActive(selectable[next].user_id)
    } else if (event.key === 'Enter' && open && active) {
      const candidate = selectable.find(item => item.user_id === active)
      if (candidate) { event.preventDefault(); pick(candidate) }
    } else if (event.key === 'Tab') onOpenChange(false)
  }
  const announcement = matchingState === 'searching' ? 'Searching…' : matchingState === 'done' ? `${results.length} ${results.length === 1 ? 'person' : 'people'} found` : matchingState === 'failed' ? "Couldn't search members. Type their full email." : ''
  return <div className="field-label" id="share-picker-field">
    <label htmlFor="share-member-picker">Name or email</label>
    <div className="share-picker">
      <input id="share-member-picker" className="field-control" type="text" autoComplete="off" placeholder="Search active members or enter email" role="combobox" aria-autocomplete="list" aria-expanded={visible} aria-controls={visible ? 'share-member-options' : undefined} aria-activedescendant={readyResults && active ? `share-option-${active}` : undefined} aria-describedby={picked ? 'share-picked' : undefined} value={value} disabled={disabled} onChange={event => { onValueChange(event.target.value); onPick(null); if (event.target.value.trim() !== trimmed) { onOpenChange(false); setActive(null) } }} onKeyDown={keyDown} onFocus={() => { focused.current = true }} onBlur={() => { focused.current = false; onOpenChange(false) }} />
      {visible && <ul id="share-member-options" className="share-picker-list" role="listbox">
        {matchingState === 'searching' && <li className="share-picker-empty" role="option" aria-disabled="true">Searching…</li>}
        {matchingState === 'failed' && <li className="share-picker-empty" role="option" aria-disabled="true">Couldn't search members. Type their full email.</li>}
        {matchingState === 'done' && results.length === 0 && <li className="share-picker-empty" role="option" aria-disabled="true">No active Trace member matches "{trimmed}". Ask an administrator to invite them.</li>}
        {readyResults && results.map(candidate => <li className="share-picker-option" id={`share-option-${candidate.user_id}`} key={candidate.user_id} role="option" data-member-option={candidate.user_id} data-active={active === candidate.user_id ? 'true' : undefined} aria-selected={active === candidate.user_id} aria-disabled={!!candidate.current_role || undefined} onMouseDown={event => { event.preventDefault(); if (!candidate.current_role) pick(candidate) }}><strong>{candidate.display_name}</strong><span className="account-muted">{candidate.email}</span>{candidate.current_role && <span className="badge" data-status="neutral" data-variant="tag">{candidate.current_role === 'owner' ? 'Owner' : candidate.current_role === 'editor' ? 'Already an Editor' : 'Already a Viewer'}</span>}</li>)}
      </ul>}
    </div>
    {picked && <div id="share-picked" className="account-muted">{picked.email}</div>}
    <div id="share-picker-status" className="sr-only" role="status">{visible ? announcement : ''}</div>
  </div>
}
