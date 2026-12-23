import type { Component, Finding, Job, Project, ProjectSummary } from './types'
import type { LabInfo, LabReport, LabSettings } from './lab'
import type { FirmwareEvidenceView, PinTraceView } from './labFirmware'
import { parseFirmwareEvidence, parsePinTrace } from './labFirmwareGuard'
import type { OnboardingInfo } from './onboarding'
import type { FirmwareCapabilities, FirmwareExceptionRequest, FirmwareQualification, FirmwareRun, FirmwareTrace } from './firmwareLive'
import type { ChipsAnswer, DeclareChipsAnswer, DeclareChipsRequest, SupplierAnswer } from './chips'

export function projectFromHash(hash: string): string {
  const match = /^#\/projects\/([^/]+)\/?$/.exec(hash)
  if (!match) return ''
  try { return decodeURIComponent(match[1]) } catch { return '' }
}

export function isProjectHomeHash(hash: string): boolean {
  return hash === '' || hash === '#/projects' || hash === '#/projects/'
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

export class NetworkError extends Error {}

export function isUnreachable(error: unknown): boolean {
  if (error instanceof NetworkError) return true
  return error instanceof ApiError && [502, 503, 504].includes(error.status)
}

export function createApi(token: string, canWrite: (path: string) => boolean = () => true, notifyUnauthorized = true) {
  async function request(path: string, init: RequestInit = {}, viewerAllowed = false): Promise<Response> {
    const headers: Record<string, string> = {}
    const mutation = !['GET', 'HEAD'].includes((init.method ?? 'GET').toUpperCase())
    if (mutation && !viewerAllowed && !canWrite(path)) throw new ApiError(403, 'This project is read-only')
    if (token) headers.Authorization = `Bearer ${token}`
    if (init.body) headers['Content-Type'] = 'application/json'
    if (mutation) headers['X-Trace-Request'] = '1'
    let response: Response
    try {
      response = await fetch(path, { ...init, headers })
    } catch (error) {
      throw new NetworkError(error instanceof Error ? error.message : String(error), { cause: error })
    }
    if (response.status === 401 && notifyUnauthorized && typeof window !== 'undefined') window.dispatchEvent(new Event('trace:unauthorized'))
    if (!response.ok) throw new ApiError(response.status, (await response.text()) || response.statusText)
    return response
  }
  const projectPath = (name: string) => `/api/projects/${encodeURIComponent(name)}`
  return {
    onboarding: async (): Promise<OnboardingInfo> => (await request('/api/onboarding')).json(),
    projects: async (): Promise<ProjectSummary[]> => (await request('/api/projects')).json(),
    project: async (name: string, revision?: string): Promise<Project> => (await request(`${projectPath(name)}${revision ? `/revisions/${encodeURIComponent(revision)}` : ''}`)).json(),
    startJob: async (name: string, revision: string, kind: string): Promise<Job> => (await request(`${projectPath(name)}/jobs`, { method: 'POST', body: JSON.stringify({ revision, kind }) })).json(),
    file: async (name: string, jobId: string, file: string): Promise<Blob> => (await request(`${projectPath(name)}/jobs/${encodeURIComponent(jobId)}/files/${encodeURIComponent(file)}`)).blob(),
    labInspect: async (name: string, revision: string): Promise<LabInfo> => (await request(`${projectPath(name)}/lab?revision=${encodeURIComponent(revision)}`)).json(),
    labRun: async (name: string, revision: string, settings: LabSettings): Promise<LabReport> => (await request(`${projectPath(name)}/lab`, { method: 'POST', body: JSON.stringify({ revision, settings }) })).json(),
    labFirmware: async (name: string, revision: string): Promise<FirmwareEvidenceView | null> => parseFirmwareEvidence(await (await request(`${projectPath(name)}/lab/firmware?revision=${encodeURIComponent(revision)}`)).json()),
    labPinTrace: async (name: string, sha256: string, revision?: string): Promise<PinTraceView> => parsePinTrace(await (await request(`${projectPath(name)}/lab/pin-traces/${encodeURIComponent(sha256)}${revision ? `?revision=${encodeURIComponent(revision)}` : ''}`)).json()),
    firmwareQualification: async (name: string, revision: string): Promise<FirmwareQualification> => (await request(`${projectPath(name)}/firmware/qualification?revision=${encodeURIComponent(revision)}`)).json(),
    firmwareChips: async (name: string, revision: string): Promise<ChipsAnswer> => (await request(`${projectPath(name)}/firmware/chips?revision=${encodeURIComponent(revision)}`)).json(),
    firmwareDeclare: async (name: string, body: DeclareChipsRequest): Promise<DeclareChipsAnswer> => (await request(`${projectPath(name)}/firmware/declare`, { method: 'POST', body: JSON.stringify(body) })).json(),
    firmwareChipSuppliers: async (name: string, ref: string, revision: string): Promise<SupplierAnswer> => (await request(`${projectPath(name)}/firmware/chips/${encodeURIComponent(ref)}/suppliers?revision=${encodeURIComponent(revision)}`, { method: 'POST' }, true)).json(),
    firmwareException: async (name: string, body: FirmwareExceptionRequest): Promise<FirmwareQualification> => (await request(`${projectPath(name)}/firmware/exception`, { method: 'POST', body: JSON.stringify(body) })).json(),
    firmwareCapabilities: async (name: string, revision: string): Promise<FirmwareCapabilities> => (await request(`${projectPath(name)}/firmware/capabilities?revision=${encodeURIComponent(revision)}`)).json(),
    firmwareRunStatus: async (name: string, id: string): Promise<FirmwareRun> => (await request(`${projectPath(name)}/firmware/runs/${encodeURIComponent(id)}`)).json(),
    firmwareTrace: async (name: string, id: string, after: number): Promise<FirmwareTrace> => (await request(`${projectPath(name)}/firmware/runs/${encodeURIComponent(id)}/trace?after=${after}&limit=512`)).json(),
    firmwareExperiment: async (name: string, body: { expected: string; ref: string; scenario_id: string; kind: 'experiment'; source_run: string }): Promise<FirmwareRun> => (await request(`${projectPath(name)}/firmware/run`, { method: 'POST', body: JSON.stringify(body) })).json(),
    firmwareInject: async (name: string, body: { expected: string; run_id: string; gpio: number; level: number }): Promise<{ queued: boolean }> => (await request(`${projectPath(name)}/firmware/inject`, { method: 'POST', body: JSON.stringify(body) })).json(),
  }
}
