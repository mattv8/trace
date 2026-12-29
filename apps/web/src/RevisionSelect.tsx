import type { Project } from './types'

const MAX_REVISIONS = 10

export function revisionOptions(history: string[], selected: string) {
  const recent = history.slice(0, MAX_REVISIONS)
  if (history.includes(selected) && !recent.includes(selected)) recent[MAX_REVISIONS - 1] = selected
  return recent
}

export function revisionLabel(revision: string, createdAt?: string | null) {
  const hash = revision.slice(0, 12)
  if (createdAt === undefined) return hash
  const date = createdAt === null ? null : new Date(createdAt)
  if (!date || Number.isNaN(date.getTime())) return `${hash}, Creation time unavailable`
  const year = date.getFullYear() === new Date().getFullYear() ? undefined : 'numeric'
  return `${hash}, ${date.toLocaleString(undefined, { year, month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}`
}

export function RevisionSelect({ project, value, onChange, compare = false, className, id }: {
  project: Project; value: string; onChange: (value: string) => void; compare?: boolean; className?: string; id?: string
}) {
  const history = compare ? project.history.filter(item => item !== project.revision) : project.history
  const options = revisionOptions(history, value)
  return <select id={id} aria-label={compare ? 'Compare' : 'Revision'} className={className} value={value} onChange={event => onChange(event.target.value)}>
    {compare && <option value="">None</option>}
    {options.map(item => <option key={item} value={item}>{revisionLabel(item, project.revision_created_at?.[item])}</option>)}
    {history.length > options.length && <option value="__older_history_hint__" disabled>{compare ? 'Choose older comparisons in Revisions' : 'Choose older revisions in Inspect'}</option>}
  </select>
}
