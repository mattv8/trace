import { Fragment } from 'react'
import type { LabCheck, LabCoverage, LabDiagnostic } from './lab'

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
    if (paired && key === 'total') return []
    if (paired && key === 'resolved') return [{ key, label: 'Resolved', value: `${resolved} of ${total}`, numeric: false, warning: resolved < total }]
    const label = coverageLabels[key] ?? humanize(key)
    if (Array.isArray(value)) {
      const refs = value.map(String)
      return [{ key, label, value: refs.length ? `${refs.length} (${refs.join(', ')})` : '0', numeric: false, warning: refs.length > 0 }]
    }
    if (typeof value === 'object' && value !== null) {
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

export function LabDiagnostics({ diagnostics }: { diagnostics: LabDiagnostic[] }) {
  if (!diagnostics.length) return null
  return <section id="lab-diagnostics" className="panel">
    <h2 className="section-title">Diagnostics <span className="badge" data-status="neutral" data-variant="count">{diagnostics.length}</span></h2>
    {diagnostics.map((item, index) => <div className="record-row" data-diagnostic-code={item.code} key={`${item.code}-${item.ref ?? ''}-${index}`}>
      <span><span className="badge" data-status="warning">{item.code}</span></span>
      <div>{item.message}{item.ref && !item.message.includes(item.ref) && <> <span className="mono">{item.ref}</span></>}</div>
      <span />
    </div>)}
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

export function CheckRows({ checks, general, empty = true }: { checks: LabCheck[]; general: boolean; empty?: boolean }) {
  if (general && !checks.length) return empty ? <p className="empty-state" data-inline>No assertions. Exploration only; nothing is verified.</p> : null
  const order = { fail: 0, unknown: 1, pass: 2 }
  return <>{[...checks].sort((a, b) => order[a.status] - order[b.status]).map((check, index) => <div className="record-row" data-check-name={check.name} key={`${check.name}-${index}`}>
    <span><span className="badge" data-status={check.status === 'unknown' ? 'warning' : check.status}>{check.status === 'unknown' ? 'Not verified' : check.status === 'fail' ? 'Fail' : 'Pass'}</span></span>
    <div><strong>{check.name}</strong>{check.requirement && <> <span className="muted mono">{check.requirement}</span></>}<p>{check.detail}{check.margin !== undefined && ` Margin ${check.margin}.`}</p></div>
  </div>)}</>
}
