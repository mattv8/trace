import { useEffect, useRef, useState } from 'react'
import { request } from '../accountApi'
import { InlineConfirm, Panel, ResourceStatus, useAction, useResource } from './shared'
import './FirmwareStorage.css'

interface StorageRecord { project: string; id: string; kind: string; scenario: string; estimated_bytes: number }
interface Storage { used_bytes: number; reserved_bytes: number; available_bytes: number; limit_bytes: number; records: StorageRecord[] }
interface Selection { project: string; ids: string[] }
const MAX_RECORDS = 100

export function selectionAfterToggle(selection: Selection, project: string, id: string): Selection {
  if (selection.project !== project) return { project, ids: [id] }
  if (selection.ids.includes(id)) {
    const ids = selection.ids.filter(item => item !== id)
    return { project: ids.length ? project : '', ids }
  }
  if (selection.ids.length >= MAX_RECORDS) return selection
  return { project, ids: [...selection.ids, id] }
}

function bytes(value: number): string {
  return `${value.toLocaleString()} B`
}

export function FirmwareStorage() {
  const storage = useResource<Storage>('/api/account/firmware-storage')
  const action = useAction()
  const [selection, setSelection] = useState<Selection>({ project: '', ids: [] })
  const [reviewing, setReviewing] = useState(false)
  const [updated, setUpdated] = useState<Storage | null>(null)
  const [announcement, setAnnouncement] = useState('')
  const reviewRef = useRef<HTMLButtonElement>(null)
  useEffect(() => { setUpdated(null) }, [storage.data])
  const data = updated ?? storage.data
  const records = data?.records ?? []
  const selected = records.filter(record => record.project === selection.project && selection.ids.includes(record.id))
  const estimate = selected.reduce((total, record) => total + record.estimated_bytes, 0)
  const recordsByProject = new Map<string, StorageRecord[]>()
  for (const record of records) {
    const group = recordsByProject.get(record.project)
    if (group) group.push(record)
    else recordsByProject.set(record.project, [record])
  }
  const projects = [...recordsByProject.keys()]

  function cancelReview() {
    setReviewing(false)
    requestAnimationFrame(() => reviewRef.current?.focus())
  }
  function reload() {
    setSelection({ project: '', ids: [] })
    setReviewing(false)
    setUpdated(null)
    storage.reload()
  }
  async function clear() {
    const result = await action.run(() => request<Storage & { freed_bytes: number }>('/api/account/firmware-storage/clear', 'POST', selection))
    setReviewing(false)
    setSelection({ project: '', ids: [] })
    if (result) {
      setUpdated(result)
      setAnnouncement(`Cleared records from ${selection.project}. Freed ${bytes(result.freed_bytes)}.`)
    } else {
      setAnnouncement('Could not confirm whether records were cleared. Reloading storage.')
      storage.reload()
    }
    requestAnimationFrame(() => document.getElementById('account-firmware-storage-title')?.focus())
  }

  return <Panel id="account-firmware-storage" title="Firmware storage" description="Storage for your owned projects."
    action={<button type="button" className="btn" data-variant="secondary" disabled={storage.loading || action.busy} onClick={reload}>Reload</button>}
    error={action.error} onDismissError={() => action.setError(null)}>
    <ResourceStatus resource={storage} label="firmware storage" />
    {data && <>
      <dl className="kv" id="firmware-storage-totals">
        <dt>Used</dt><dd>{bytes(data.used_bytes)}</dd>
        <dt>Reserved</dt><dd>{bytes(data.reserved_bytes)}</dd>
        <dt>Available</dt><dd>{bytes(data.available_bytes)}</dd>
        <dt>Limit</dt><dd>{bytes(data.limit_bytes)}</dd>
      </dl>
      {records.length === 0 && <div className="empty-state" data-inline>No disposable firmware records.</div>}
      <div id="firmware-storage-projects">
        {projects.map(project => <fieldset key={project} data-storage-project={project} disabled={reviewing || action.busy || storage.loading}>
          <legend>{project}</legend>
          {(recordsByProject.get(project) ?? []).map(record => <label key={record.id} data-storage-record={record.id}>
            <input type="checkbox" checked={selection.project === project && selection.ids.includes(record.id)}
              disabled={selection.project === project && selection.ids.length >= MAX_RECORDS && !selection.ids.includes(record.id)}
              onChange={() => setSelection(current => selectionAfterToggle(current, project, record.id))} />
            {' '}{record.kind}: {record.scenario} ({record.id}) — {bytes(record.estimated_bytes)}
          </label>)}
        </fieldset>)}
      </div>
      <p>Selected: {selected.length} records, estimated {bytes(estimate)}. Select up to {MAX_RECORDS} records from one project.</p>
      {!reviewing
        ? <button ref={reviewRef} type="button" className="btn" data-variant="secondary" disabled={!selected.length || storage.loading || action.busy || !!storage.error} onClick={() => setReviewing(true)}>Review deletion</button>
        : <InlineConfirm id="firmware-storage-confirm" confirmLabel="Permanently delete records" disabled={action.busy}
            consequence={`Permanently delete ${selected.length} records from ${selection.project}, estimated ${bytes(estimate)}. This cannot be undone.`}
            onCancel={cancelReview} onConfirm={() => void clear()} />}
    </>}
    <span className="sr-only" role="status">{announcement}</span>
  </Panel>
}
