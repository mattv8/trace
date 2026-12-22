import type { ProjectSummary } from './types'

export interface StatusPill { text: string; tone: 'neutral' | 'warning' | 'info' | 'fail' }

export function sortProjects(projects: ProjectSummary[]): ProjectSummary[] {
  const timestamp = (value?: string | null) => {
    const parsed = value ? Date.parse(value) : NaN
    return Number.isFinite(parsed) ? parsed : -Infinity
  }
  return [...projects].sort((a, b) => timestamp(b.modified_at) - timestamp(a.modified_at) || a.name.localeCompare(b.name))
}

export function modifiedLabel(iso: string | null | undefined, now: Date = new Date()): string {
  const time = iso ? Date.parse(iso) : NaN
  if (!Number.isFinite(time)) return ''
  const seconds = (now.getTime() - time) / 1000
  if (seconds < 60) return 'just now'
  const relative = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' })
  if (seconds < 3600) return relative.format(-Math.floor(seconds / 60), 'minute')
  if (seconds < 86400) return relative.format(-Math.floor(seconds / 3600), 'hour')
  if (seconds < 604800) return relative.format(-Math.floor(seconds / 86400), 'day')
  if (seconds < 2592000) return relative.format(-Math.floor(seconds / 604800), 'week')
  return new Date(time).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
}

export function statusPills(project: ProjectSummary): StatusPill[] {
  const pills: StatusPill[] = []
  if (project.role === 'viewer') pills.push({ text: 'Viewer', tone: 'neutral' })
  if (project.role === 'editor') pills.push({ text: 'Editor', tone: 'neutral' })
  const preview = project.preview
  if (preview?.state === 'outdated') pills.push({ text: 'Render out of date', tone: 'warning' })
  else if (preview?.state === 'rendering') pills.push({ text: 'Rendering', tone: 'info' })
  else if (preview?.state === 'failed') pills.push({ text: 'Render failed', tone: 'fail' })
  else if (preview?.file === 'schematic.svg') pills.push({ text: 'Schematic', tone: 'neutral' })
  return pills
}
