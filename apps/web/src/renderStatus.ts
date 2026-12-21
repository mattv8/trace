import type { Project } from './types'

export type RenderState = 'idle' | 'ready' | 'missing' | 'outdated' | 'queued' | 'running' | 'failed'

const renderFiles = ['schematic.svg', 'pcb.svg', 'board.glb', 'top.png']

export function renderState(project: Project | null): RenderState {
  if (!project) return 'idle'
  const previews = project.jobs.filter(job => job.kind === 'preview')
  const current = previews.find(job => job.revision === project.revision)
  if (current) {
    if (current.status === 'queued' || current.status === 'running') return current.status
    const hasRender = current.files.some(file => renderFiles.includes(file))
    if (!hasRender || (current.status === 'failed' && current.findings.length === 0)) return 'failed'
    return 'ready'
  }
  if (project.history[0] && project.history[0] !== project.revision) return 'idle'
  return previews.length ? 'outdated' : 'missing'
}

export function needsRender(state: RenderState): boolean {
  return state === 'missing' || state === 'outdated' || state === 'failed'
}
