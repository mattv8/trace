import { Fragment } from 'react'
import type { LabCoverage, LabDiagnostic } from './lab'

export type CoverageRow = { key: string; label: string; value: string; numeric: boolean; warning: boolean }

function humanize(key: string): string {
  const text = key.replace(/_/g, ' ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

const coverageLabels: Record<string, string> = { requirements: 'Requirements with assertions' }

export function coverageRows(coverage: LabCoverage | undefined): CoverageRow[] {
  const resolved = coverage?.resolved
  const total = coverage?.total
  const paired = typeof resolved === 'number' && typeof total === 'number'
  return Object.entries(coverage ?? {}).flatMap(([key, value]): CoverageRow[] => {
    if (key === 'port_only') {
      const ports = coverage?.port_only
      return ports ? [{ key, label: 'Port-only bindings', value: `${ports.total} (${ports.on_probed_rails} on probed rails)`, numeric: false, warning: ports.on_probed_rails > 0 }] : []
    }
    if (paired && key === 'total') return []
    if (paired && key === 'resolved') return [{ key, label: 'Resolved', value: `${resolved} of ${total}`, numeric: false, warning: resolved < total }]
    const label = coverageLabels[key] ?? humanize(key)
    if (Array.isArray(value)) {
      const refs = value.map(String)
      return [{ key, label, value: refs.length ? `${refs.length} (${refs.join(', ')})` : '0', numeric: false, warning: refs.length > 0 }]
    }
    if (typeof value === 'object' && value !== null && 'covered' in value) {
      const { covered, total } = value
      if (!Number.isFinite(covered) || !Number.isFinite(total)) return []
      return [{ key, label, value: `${covered} of ${total}`, numeric: false, warning: covered < total }]
    }
    if (typeof value === 'number' && Number.isFinite(value)) return [{ key, label, value: String(value), numeric: true, warning: false }]
    if (typeof value === 'boolean') return [{ key, label, value: value ? 'Yes' : 'No', numeric: false, warning: false }]
    if (typeof value === 'string') return [{ key, label, value, numeric: false, warning: false }]
    return []
  })
}

export function splitDiagnostics(diagnostics: LabDiagnostic[]) {
  return {
    corrections: diagnostics.filter(item => item.code === 'LIMITATION_CORRECTION'),
    unverified: diagnostics.filter(item => item.code === 'UNVERIFIED'),
    parameterNotes: diagnostics.filter(isNeutralParameterNote),
    run: diagnostics.filter(item => item.code !== 'LIMITATION_CORRECTION' && item.code !== 'UNVERIFIED' && !isNeutralParameterNote(item)),
  }
}

type DiagnosticBadge = { word: string; status: 'warning' | 'neutral' }

const RANGE_BADGES: Record<NonNullable<LabDiagnostic['basis']>, DiagnosticBadge> = {
  outside_published: { word: 'Outside published range', status: 'warning' },
  at_published_bound: { word: 'At published bound', status: 'neutral' },
  typical_only: { word: 'Typical only', status: 'neutral' },
  assumption: { word: 'Assumption', status: 'neutral' },
  independent_characterization: { word: 'Independent characterization', status: 'neutral' },
  no_comparable_fact: { word: 'No comparable fact', status: 'neutral' },
}

export function parameterRangeBadge(basis: LabDiagnostic['basis']): DiagnosticBadge | undefined {
  return basis ? RANGE_BADGES[basis] : undefined
}

export function isNeutralParameterNote(item: LabDiagnostic): boolean {
  return item.code === 'PARAMETER_RANGE' && parameterRangeBadge(item.basis)?.status === 'neutral'
}

/** A parameter note says how its value compares with the published range; a note without a basis is outside it. */
function badgeOf(item: LabDiagnostic): DiagnosticBadge {
  if (item.code !== 'PARAMETER_RANGE') return { word: item.code, status: 'warning' }
  return parameterRangeBadge(item.basis ?? 'outside_published') ?? { word: item.code, status: 'warning' }
}

/** The notes of a result, each in full. */
export function LabDiagnostics({ diagnostics }: { diagnostics: LabDiagnostic[] }) {
  if (!diagnostics.length) return null
  return <section id="lab-diagnostics" aria-label="Diagnostics">
    {diagnostics.map((item, index) => {
      const range = item.code === 'PARAMETER_RANGE'
      const badge = badgeOf(item)
      return <p className="lab-diagnostic" data-diagnostic-code={item.code} data-diagnostic-ref={range ? item.ref : undefined} data-parameter={range ? item.parameter : undefined} data-range-basis={range ? item.basis : undefined} key={`${item.code}-${item.ref ?? ''}-${index}`}>
        <span className="badge" data-status={badge.status}>{badge.word}</span>
        <span>{item.message}{item.ref && !item.message.includes(item.ref) && <> <span className="mono">{item.ref}</span></>}</span>
      </p>
    })}
  </section>
}

export function LabCoverageSection({ coverage }: { coverage: LabCoverage | undefined }) {
  const rows = coverageRows(coverage)
  if (!rows.length) return null
  return <section id="lab-coverage">
    <h2 className="section-title">Coverage</h2>
    <dl className="kv" id="lab-coverage-values">
      {rows.map(row => <Fragment key={row.key}>
        <dt>{row.label}</dt>
        <dd className={[row.numeric ? 'num' : '', row.warning ? 'lab-warning' : ''].filter(Boolean).join(' ') || undefined}>{row.value}</dd>
      </Fragment>)}
    </dl>
  </section>
}
