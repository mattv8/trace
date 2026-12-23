import { useEffect, useRef, useState } from 'react'
import { request } from '../accountApi'
import { activityActor, activityLabel, activityPaging, activityQuery, API_PAGE_SIZE, categories, mergeActivity, PAGE_SIZE, revealActivity, type AuditEvent, type Category } from './activity'
import { formatTime, messageOf, Panel } from './shared'

export function AdminActivity() {
  const [category, setCategory] = useState<Category>('')
  const [failures, setFailures] = useState(false)
  const [rows, setRows] = useState<AuditEvent[]>([])
  const [visible, setVisible] = useState(PAGE_SIZE)
  const [loaded, setLoaded] = useState(false)
  const [more, setMore] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [retryBefore, setRetryBefore] = useState<string | undefined>()
  const [retryCompleted, setRetryCompleted] = useState(0)
  const generation = useRef(0)
  const inFlight = useRef(false)
  const moreButton = useRef<HTMLButtonElement>(null)
  const retryButton = useRef<HTMLButtonElement>(null)
  const endMessage = useRef<HTMLDivElement>(null)
  const focusEnd = useRef(false)

  function changeCategory(next: Category) {
    if (next === category) return
    generation.current++
    setCategory(next)
  }

  function changeFailures(next: boolean) {
    generation.current++
    setFailures(next)
  }

  async function load(before?: string, retry = false) {
    if (inFlight.current) return
    inFlight.current = true
    const current = generation.current
    setLoading(true)
    if (!retry) setError(null)
    try {
      const page = await request<AuditEvent[]>(activityQuery(category, failures, before))
      if (generation.current !== current) return
      setError(null)
      const nextRows = before ? mergeActivity(rows, page) : page
      const nextVisible = before ? revealActivity(visible, nextRows.length) : PAGE_SIZE
      const hasMore = page.length === API_PAGE_SIZE
      focusEnd.current = !!before && document.activeElement === moreButton.current && activityPaging(nextVisible, nextRows.length, hasMore) === 'end'
      setRows(nextRows)
      setVisible(nextVisible)
      setMore(hasMore)
      setLoaded(true)
      if (retry && document.activeElement === retryButton.current) setRetryCompleted(value => value + 1)
    } catch (cause) {
      if (generation.current !== current) return
      setError(messageOf(cause))
      setRetryBefore(before)
    } finally {
      if (generation.current === current) {
        inFlight.current = false
        setLoading(false)
      }
    }
  }

  useEffect(() => {
    generation.current++
    inFlight.current = false
    setRows([])
    setVisible(PAGE_SIZE)
    setLoaded(false)
    setMore(false)
    focusEnd.current = false
    void load()
    return () => { generation.current++ }
  }, [category, failures])

  const paging = activityPaging(visible, rows.length, more)
  useEffect(() => {
    if (loaded && rows.length > 0 && paging === 'end' && focusEnd.current) {
      focusEnd.current = false
      endMessage.current?.focus()
    }
  }, [loaded, paging, rows.length])
  useEffect(() => {
    if (!retryCompleted) return
    const target = moreButton.current ?? endMessage.current ?? document.getElementById('admin-audit-title')
    target?.focus()
  }, [retryCompleted])

  function showOlder() {
    if (loading || inFlight.current) return
    if (paging === 'reveal') {
      const nextVisible = revealActivity(visible, rows.length)
      focusEnd.current = document.activeElement === moreButton.current && activityPaging(nextVisible, rows.length, more) === 'end'
      setVisible(nextVisible)
    } else if (paging === 'fetch') {
      void load(rows.at(-1)?.id)
    }
  }

  return <Panel id="admin-audit" title="Activity" action={<div id="admin-audit-filters" className="admin-filters">
    <label className="admin-failures"><input type="checkbox" checked={failures} onChange={event => changeFailures(event.target.checked)} /> Failures only</label>
    <div id="admin-audit-category" className="segmented" role="group" aria-label="Activity category">
      {categories.map(item => <button key={item.label} type="button" aria-pressed={category === item.value} onClick={() => changeCategory(item.value)}>{item.label}</button>)}
    </div>
  </div>}>
    {error && <div id="admin-audit-error" className="banner" data-tone="error" role="alert"><span>{error}</span><button ref={retryButton} type="button" className="btn" data-variant="secondary" aria-disabled={loading} onClick={() => void load(retryBefore, true)}>Retry</button></div>}
    {!loaded && loading && <div className="empty-state" data-inline role="status">Loading activity…</div>}
    {loaded && rows.length === 0 && <div className="empty-state" data-inline>No matching activity.</div>}
    {rows.length > 0 && <div className="table-scroll"><table id="admin-audit-table" className="data-table" data-reflow="cards">
      <thead><tr><th>Event</th><th>Time</th><th>Actor</th><th>Target</th><th>Source</th><th>Outcome</th></tr></thead>
      <tbody>{rows.slice(0, visible).map(event => <tr key={event.id} data-audit-id={event.id}>
        <td className="admin-audit-event" data-label="Event"><strong title={event.action}>{activityLabel(event.action, event.outcome)}</strong><span className="sr-only"> ({event.action})</span></td>
        <td data-label="Time">{formatTime(event.created_at)}</td>
        <td data-label="Actor">{activityActor(event.email, event.source)}</td>
        <td data-label="Target">{event.target_email}{event.project && (event.target_email ? <span className="admin-sub">{event.project}</span> : event.project)}{!event.target_email && !event.project && <span className="account-muted">None</span>}</td>
        <td data-label="Source">{event.source}</td>
        <td className="admin-audit-outcome" data-label="Outcome"><span className="badge" data-status={event.outcome === 'success' ? 'pass' : 'fail'}>{event.outcome === 'success' ? 'Success' : event.outcome === 'denied' ? 'Denied' : 'Failed'}</span></td>
      </tr>)}</tbody>
    </table></div>}
    {loaded && rows.length > 0 && (paging !== 'end' ? <div><button ref={moreButton} id="admin-audit-more" type="button" className="btn" data-variant="secondary" aria-disabled={loading} onClick={showOlder}>Show older</button></div> : <div ref={endMessage} className="empty-state" data-inline tabIndex={-1}>No older activity.</div>)}
  </Panel>
}
