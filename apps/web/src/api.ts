import type { Component, Finding, Job, Project, ProjectSummary } from './types'
import type { LabInfo, LabReport, LabSettings } from './lab'

export function projectFromHash(hash: string): string {
  const match = /^#\/projects\/([^/]+)\/?$/.exec(hash)
  if (!match) return ''
  try { return decodeURIComponent(match[1]) } catch { return '' }
}

export function matchesComponent(part: Component, search: string): boolean {
  return [part.ref, part.value, part.footprint, part.mpn ?? '', ...Object.values(part.pins ?? {})]
    .join(' ').toLowerCase().includes(search.toLowerCase())
}

export function currentFindings(project: Project | null): Finding[] {
  if (!project) return []
  const job = project.jobs.find(item => item.revision === project.revision && item.status !== 'queued' && item.status !== 'running')
  return [...project.findings, ...(job?.findings ?? [])]
}

export function viewerProject(project: Project): Project {
  return { ...project, jobs: project.jobs.filter(job => job.kind !== 'preview' || (job.status !== 'queued' && job.status !== 'running')) }
}

export function groupFindings(findings: Finding[]): { finding: Finding; count: number }[] {
  const groups = new Map<string, { finding: Finding; count: number }>()
  for (const finding of findings) {
    const key = JSON.stringify([finding.severity, finding.code, finding.message, finding.ref ?? null])
    const group = groups.get(key)
    if (group) group.count++
    else groups.set(key, { finding, count: 1 })
  }
  const order = { error: 0, warning: 1, info: 2 }
  return [...groups.values()].sort((a, b) => order[a.finding.severity] - order[b.finding.severity])
}

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}

export function createApi(token: string) {
  async function request(path: string, init: RequestInit = {}): Promise<Response> {
    const headers: Record<string, string> = {}
    if (token) headers.Authorization = `Bearer ${token}`
    if (init.body) headers['Content-Type'] = 'application/json'
    const response = await fetch(path, { ...init, headers })
    if (!response.ok) throw new ApiError(response.status, (await response.text()) || response.statusText)
    return response
  }
  const projectPath = (name: string) => `/api/projects/${encodeURIComponent(name)}`
  return {
    projects: async (): Promise<ProjectSummary[]> => (await request('/api/projects')).json(),
    project: async (name: string, revision?: string): Promise<Project> => (await request(`${projectPath(name)}${revision ? `/revisions/${encodeURIComponent(revision)}` : ''}`)).json(),
    startJob: async (name: string, revision: string, kind: string): Promise<Job> => (await request(`${projectPath(name)}/jobs`, { method: 'POST', body: JSON.stringify({ revision, kind }) })).json(),
    file: async (name: string, jobId: string, file: string): Promise<Blob> => (await request(`${projectPath(name)}/jobs/${encodeURIComponent(jobId)}/files/${encodeURIComponent(file)}`)).blob(),
    labInspect: async (name: string, revision: string): Promise<LabInfo> => (await request(`${projectPath(name)}/lab?revision=${encodeURIComponent(revision)}`)).json(),
    labRun: async (name: string, revision: string, settings: LabSettings): Promise<LabReport> => (await request(`${projectPath(name)}/lab`, { method: 'POST', body: JSON.stringify({ revision, settings }) })).json(),
  }
}
