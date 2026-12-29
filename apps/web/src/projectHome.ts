import { ApiError } from './api'
import type { ProjectPreview, ProjectSummary } from './types'

export const HOME_RENDER_OPTIMISTIC_MS = 20_000
export type RenderPillState = 'outdated' | 'rendering' | 'failed'
export interface QueuedHomeRender { since: number; previousJobId: string | null }
export interface StatusPill { text: string; tone: 'neutral' | 'warning' | 'info' | 'fail'; kind?: 'render-status'; actionable?: boolean; renderState?: RenderPillState }

export function pruneQueuedHomeRenders(queued: Readonly<Record<string, QueuedHomeRender>>, projects: readonly ProjectSummary[], now = Date.now()): { next: Record<string, QueuedHomeRender>; removed: string[] } {
  const removed = Object.entries(queued).filter(([name, entry]) => {
    const summary = projects.find(item => item.name === name)
    return !summary || summary.preview?.state === 'rendering' || summary.preview?.state === 'current'
      || (summary.preview?.job_id ?? null) !== entry.previousJobId || now - entry.since >= HOME_RENDER_OPTIMISTIC_MS
  }).map(([name]) => name)
  if (!removed.length) return { next: queued as Record<string, QueuedHomeRender>, removed }
  const next = { ...queued }
  for (const name of removed) delete next[name]
  return { next, removed }
}

export function pruneHomeRenderErrors(errors: Readonly<Record<string, string>>, projects: readonly ProjectSummary[]): Record<string, string> {
  const removed = Object.keys(errors).filter(name => {
    const summary = projects.find(item => item.name === name)
    return !summary || summary.preview?.state === 'rendering' || summary.preview?.state === 'current'
  })
  if (!removed.length) return errors as Record<string, string>
  const next = { ...errors }
  for (const name of removed) delete next[name]
  return next
}

export function homeRenderErrorMessage(err: unknown): string {
  if (err instanceof ApiError && err.status === 404) return 'That project is no longer available.'
  if (err instanceof ApiError && err.status === 409) return err.message || 'Couldn’t start the render. Try again.'
  return 'Couldn’t start the render. Try again.'
}

export function canWriteProject(project: ProjectSummary): boolean { return project.role !== 'viewer' }

export function effectivePreviewState(project: ProjectSummary, starting: boolean, queued?: QueuedHomeRender): ProjectPreview['state'] | undefined {
  return starting || queued ? 'rendering' : project.preview?.state
}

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

export function statusPills(project: ProjectSummary, options?: { starting?: boolean; queued?: QueuedHomeRender }): StatusPill[] {
  const pills: StatusPill[] = []
  if (project.role === 'viewer') pills.push({ text: 'Viewer', tone: 'neutral' })
  if (project.role === 'editor') pills.push({ text: 'Editor', tone: 'neutral' })
  const state = effectivePreviewState(project, Boolean(options?.starting), options?.queued)
  const canWrite = canWriteProject(project)
  if (state === 'outdated') pills.push({ text: 'Render out of date', tone: 'warning', kind: 'render-status', actionable: canWrite, renderState: 'outdated' })
  else if (state === 'rendering') pills.push({ text: 'Rendering', tone: 'info', kind: 'render-status', actionable: false, renderState: 'rendering' })
  else if (state === 'failed') pills.push({ text: 'Render failed', tone: 'fail', kind: 'render-status', actionable: canWrite, renderState: 'failed' })
  else if (project.preview?.file === 'schematic.svg') pills.push({ text: 'Schematic', tone: 'neutral' })
  return pills
}
