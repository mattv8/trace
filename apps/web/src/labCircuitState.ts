import type { LabCheck, LabDiagnostic, LabInfo, LabReport, LabResultSummary, LabSettings, LabStoredResult } from './lab'
import type { FieldRunState } from './fieldApi'
import { resultTitle } from './labResults'
import type { FieldAxis, FieldResult } from './useFieldView'

type Result = Pick<LabResultSummary, 'id' | 'revision' | 'created' | 'source' | 'settings'>

export function firstResult(results: Result[], revision: string): string | undefined {
  return results.find(result => result.revision === revision)?.id
}

/** A list names the number and the digest of a generator's points, a report has the points themselves. */
const withoutPoints = (settings: LabSettings): LabSettings => Object.fromEntries(Object.entries(settings).filter(([key]) => !key.startsWith('gen_points')))

export function matchRun<T extends Result>(results: T[], revision: string, settings: LabSettings): T | undefined {
  const wanted = Object.entries(withoutPoints(settings))
  const matches = (listed: LabSettings | null) => {
    const value = listed && withoutPoints(listed)
    return value !== null && Object.keys(value).length === wanted.length && wanted.every(([key, item]) => value[key] === item)
  }
  return results.find(result => result.revision === revision && result.source === 'page' && matches(result.settings))
}

type Seen = {
  /** When this browser showed the list the last time. */
  before: string | undefined
  /** Results that were on display. */
  results: ReadonlySet<string>
  selected: string
}

/** The results that nobody has seen in this browser. */
export function freshResults(results: Result[], { before, results: shown, selected }: Seen): Set<string> {
  const isNew = ({ id, created }: Result) => id !== selected && !shown.has(id) && (!before || Date.parse(created) > Date.parse(before))
  return new Set(results.filter(isNew).map(({ id }) => id))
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

const MS_PER_S = 1000

function fieldAxis({ axis, x }: LabReport): FieldAxis | null {
  if (x.length < 2) return null
  const [from, to] = [x[0], x[x.length - 1]]
  return axis === 'ms' ? { unit: 's', from: from / MS_PER_S, to: to / MS_PER_S } : { unit: axis, from, to }
}

/** The result whose fields the bench shows. Null while a new run has no id yet, and for a run that did not simulate. */
export function benchResult(id: string, report: LabReport | undefined): FieldResult | null {
  if (!id || !report || report.status === 'unavailable') return null
  const { bench } = report.settings
  return { id, label: resultTitle(report), revision: report.revision, bench: bench === undefined ? null : String(bench), axis: fieldAxis(report) }
}

/** The list entry of a run until the server lists it, so that nothing moves when it does. */
export function expectedSummary(report: LabReport, created: string): LabResultSummary {
  const count = (status: LabCheck['status']) => report.checks.filter(check => check.status === status).length
  return {
    id: '', revision: report.revision, created, source: 'page', status: report.status, engine: report.engine, axis: report.axis, settings: report.settings,
    purpose: report.purpose, diagnostic_suite_digest: report.diagnostic_suite_digest,
    checks: { pass: count('pass'), fail: count('fail'), unknown: count('unknown') },
    check_status: Object.fromEntries(report.checks.map(check => [check.name, check.status])),
    traces: report.traces.map(trace => trace.name), points: report.x.length, waveform_sha256: report.waveform_sha256 ?? null,
  }
}

/** The list with the expected entry on top. A repeated run takes the place of its equal, as on the server. */
export function withExpected(results: LabResultSummary[], expected: LabResultSummary): LabResultSummary[] {
  const equal = matchRun(storedCopies(results, expected), expected.revision, expected.settings ?? {})
  return [expected, ...results.filter(item => item !== equal)]
}

/** The stored results that can hold this report. An older run with the same settings but another waveform cannot. */
export function storedCopies<T extends Pick<LabResultSummary, 'waveform_sha256'>>(results: T[], report: { waveform_sha256?: string | null }): T[] {
  return results.filter(item => item.waveform_sha256 === (report.waveform_sha256 ?? null))
}

export function areFieldsPending(state: FieldRunState | null): boolean {
  return state === null || state === 'waiting' || state === 'recording' || state === 'calculating'
}
