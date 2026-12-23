import type { ProjectSummary } from './types'

export interface StatusPill { text: string; tone: 'neutral' | 'warning' | 'info' | 'fail' }

export type ProjectFilter = 'all' | 'mine' | 'shared' | 'workspace'

export function matchesProjectFilter(project: ProjectSummary, filter: ProjectFilter): boolean {
  switch (filter) {
    case 'all': return true
    case 'mine': return project.role === 'owner'
    case 'shared': return project.role !== 'owner' && project.access_source === 'direct'
    case 'workspace': return project.general_access === 'viewer' || project.general_access === 'editor'
  }
}

export function projectFilterCounts(projects: ProjectSummary[]): Record<ProjectFilter, number> {
  return {
    all: projects.length,
    mine: projects.filter(project => matchesProjectFilter(project, 'mine')).length,
    shared: projects.filter(project => matchesProjectFilter(project, 'shared')).length,
    workspace: projects.filter(project => matchesProjectFilter(project, 'workspace')).length,
  }
}

export function projectOwnerLabel(project: ProjectSummary): string {
  return project.role === 'owner' ? 'You' : project.owner_name ?? ''
}

export function projectAccessLabel(project: ProjectSummary): string {
  if (project.general_access === 'editor') return 'All members can edit'
  if (project.general_access === 'viewer') return 'All members can view'
  if (typeof project.member_count === 'number' && project.member_count > 0) return `Shared with ${project.member_count}`
  return 'Private'
}

export function emptyFilterMessage(filter: ProjectFilter): string {
  switch (filter) {
    case 'mine': return 'No owned projects yet.'
    case 'shared': return 'No projects are shared with you yet.'
    case 'workspace': return 'No projects are open to all Trace members.'
    case 'all': return 'No projects available.'
  }
}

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
