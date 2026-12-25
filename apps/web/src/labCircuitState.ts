import type { LabDiagnostic, LabInfo, LabReport, LabResultSummary, LabSettings, LabStoredResult } from './lab'

type Result = Pick<LabResultSummary, 'id' | 'revision' | 'created' | 'source' | 'settings'>

export function firstResult(results: Result[], revision: string): string | undefined {
  return results.find(result => result.revision === revision)?.id
}

export function matchRun<T extends Result>(results: T[], revision: string, settings: LabSettings): T | undefined {
  const matches = (value: LabSettings | null) => value !== null && Object.keys(value).length === Object.keys(settings).length
    && Object.entries(settings).every(([key, item]) => value[key] === item)
  return results.find(result => result.revision === revision && result.source === 'page' && matches(result.settings))
}

export function freshResults(results: Result[], seen: string | undefined, madeHere: Set<string>): Set<string> {
  return new Set(results.filter(result => !madeHere.has(result.id) && (!seen || Date.parse(result.created) > Date.parse(seen))).map(result => result.id))
}

type ReportView = Pick<LabStoredResult, 'report' | 'additional_diagnostics'>
type ResultNotes = { report: Pick<LabReport, 'revision' | 'diagnostics'> } & Pick<ReportView, 'additional_diagnostics'>

export function reportDiagnostics(result: ResultNotes | null, info: Pick<LabInfo, 'revision' | 'diagnostics'> | null): LabDiagnostic[] {
  if (!result) return info?.diagnostics ?? []
  return [...(result.report.diagnostics ?? []), ...(result.additional_diagnostics ?? [])]
}

export async function loadReport(id: string, source: {
  cached?: LabReport
  fetch: (id: string) => Promise<ReportView & { id: string }>
  show: (result: ReportView) => void
}) {
  // Only the saved report is immutable. The server may have learned about a fault since the last visit.
  if (source.cached) source.show({ report: source.cached })
  const result = await source.fetch(id)
  if (result.id !== id) throw new Error('The server returned a different simulation result.')
  source.show(result)
}

export function cacheReport<T>(cache: Map<string, T>, id: string, report: T): Map<string, T> {
  const next = new Map(cache)
  next.delete(id)
  next.set(id, report)
  if (next.size > 10) next.delete(next.keys().next().value!)
  return next
}
