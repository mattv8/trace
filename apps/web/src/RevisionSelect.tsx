import type { Project } from './types'

const MAX_REVISIONS = 10

export type RevisionMeta = { history?: readonly string[]; revision_created_at?: Readonly<Record<string, string | null>> }

export function revisionOptions(history: string[], selected: string) {
  const recent = history.slice(0, MAX_REVISIONS)
  if (history.includes(selected) && !recent.includes(selected)) recent[MAX_REVISIONS - 1] = selected
  return recent
}

function revisionNumber(history: readonly string[], revision: string): number | null {
  const index = history.indexOf(revision)
  return index >= 0 ? history.length - index : null
}

export function formatRevisionDate(createdAt?: string | null): string | null {
  if (createdAt === undefined) return null
  const date = createdAt === null ? null : new Date(createdAt)
  if (!date || Number.isNaN(date.getTime())) return 'Creation time unavailable'
  const year = date.getFullYear() === new Date().getFullYear() ? undefined : 'numeric'
  return date.toLocaleString(undefined, { year, month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}

export function revisionName(history: readonly string[], revision: string): string {
  const number = revisionNumber(history, revision)
  return number !== null ? `Rev. ${number}` : 'Unlisted revision'
}

export function revisionLabel(revision: string, createdAt?: string | null, history: readonly string[] = []): string {
  const name = revisionName(history, revision)
  const date = formatRevisionDate(createdAt)
  return date ? `${name} (${date})` : name
}

export function formatRevision(meta: RevisionMeta | null | undefined, revision: string): string {
  return revisionLabel(revision, meta?.revision_created_at?.[revision], meta?.history ?? [])
}

export function RevisionText({ meta, revision, number }: {
  meta?: RevisionMeta | null
  revision: string
  number?: number | null
}) {
  const name = number !== undefined ? (number !== null ? `Rev. ${number}` : 'Unlisted revision') : revisionName(meta?.history ?? [], revision)
  const date = formatRevisionDate(meta?.revision_created_at?.[revision])
  return <><span className="mono">{name}</span>{date && ` (${date})`}</>
}

export function RevisionSelect({ project, value, onChange, compare = false, className, id }: {
  project: Project; value: string; onChange: (value: string) => void; compare?: boolean; className?: string; id?: string
}) {
  const history = compare ? project.history.filter(item => item !== project.revision) : project.history
  const options = revisionOptions(history, value)
  return <select id={id} aria-label={compare ? 'Compare' : 'Revision'} className={className} value={value} onChange={event => onChange(event.target.value)}>
    {compare && <option value="">None</option>}
    {options.map(item => <option key={item} value={item}>{formatRevision(project, item)}</option>)}
    {history.length > options.length && <option value="__older_history_hint__" disabled>{compare ? 'Choose older comparisons in Revisions' : 'Choose older revisions in Inspect'}</option>}
  </select>
}
