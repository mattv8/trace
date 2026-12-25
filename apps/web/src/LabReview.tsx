import { Fragment, useState } from 'react'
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

const ABOUT_THIS_RUN = /^(GENERATOR_UNMODELED_DRIVER|KNOWN_FAULT)$|_BINDING$/
const FIRST_DIAGNOSTICS = 2
/** Longer texts about a model in general start shortened, so that the board stays in view. */
const SHORT_MESSAGE = 160

/** What concerns this run first, and last what the status badge already says. */
function diagnosticRank({ code }: LabDiagnostic): number {
  return ABOUT_THIS_RUN.test(code) ? 0 : code === 'UNVERIFIED' ? 2 : 1
}

const isLong = (item: LabDiagnostic) => diagnosticRank(item) > 0 && item.message.length > SHORT_MESSAGE

/** The warnings of a result, in its header. A result without waveforms lists all of them at once. */
export function LabDiagnostics({ diagnostics, showsAll = false }: { diagnostics: LabDiagnostic[]; showsAll?: boolean }) {
  const [isOpen, setIsOpen] = useState(false)
  if (!diagnostics.length) return null
  const ranked = [...diagnostics].sort((a, b) => diagnosticRank(a) - diagnosticRank(b))
  const rest = showsAll ? [] : ranked.slice(FIRST_DIAGNOSTICS)
  const shown = isOpen ? ranked : ranked.slice(0, ranked.length - rest.length)
  const isShortened = !showsAll && !isOpen
  const canOpen = rest.length > 0 || (!showsAll && ranked.some(isLong))
  return <section id="lab-diagnostics" aria-label="Diagnostics">
    {shown.map((item, index) => <p className="lab-diagnostic" data-diagnostic-code={item.code} key={`${item.code}-${item.ref ?? ''}-${index}`}>
      <span className="badge" data-status="warning">{item.code}</span>
      <span className={isShortened && isLong(item) ? 'lab-diagnostic-short' : undefined}>{item.message}{item.ref && !item.message.includes(item.ref) && <> <span className="mono">{item.ref}</span></>}</span>
    </p>)}
    {canOpen && <button type="button" className="btn" data-variant="link" aria-expanded={isOpen} aria-controls="lab-diagnostics" onClick={() => setIsOpen(!isOpen)}>
      {isOpen ? 'Show fewer' : rest.length ? `Show ${rest.length} more: ${[...new Set(rest.map(item => item.code))].join(', ')}` : 'Show in full'}</button>}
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
