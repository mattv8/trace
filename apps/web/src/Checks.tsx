import { useEffect, useRef, useState } from 'react'
import { MetaRow } from './MetaRow'
import type { Finding } from './types'
import './Checks.css'

type Severity = 'all' | Finding['severity']
const filters = [
  ['all', 'All'], ['error', 'Errors'], ['warning', 'Warnings'], ['info', 'Info'],
] as const

interface ChecksProps {
  groups: { finding: Finding; count: number }[]
  notes?: string[]
  submission?: string
  busy: boolean
  running: boolean
  readOnly?: boolean
  onRun: () => void
  onPackage: () => void
  onSelect: (ref: string) => void
}

export function Checks({ groups, notes, submission, busy, running, readOnly = false, onRun, onPackage, onSelect }: ChecksProps) {
  const [query, setQuery] = useState('')
  const [severity, setSeverity] = useState<Severity>('all')
  const scroll = useRef<HTMLDivElement>(null)
  useEffect(() => { scroll.current?.scrollTo(0, 0) }, [query, severity])
  const search = query.trim().toLowerCase()
  const matches = groups.filter(({ finding }) =>
    [finding.code, finding.message, finding.ref].some(text => text?.toLowerCase().includes(search)))
  const totals = { all: matches.length, error: 0, warning: 0, info: 0 }
  for (const { finding } of matches) totals[finding.severity]++
  const visible = matches.filter(({ finding }) => severity === 'all' || finding.severity === severity)
  const occurrences = visible.reduce((total, group) => total + group.count, 0)

  return <section id="checks-panel" aria-labelledby="checks-title">
    <header id="checks-heading" className="page-header">
      <div>
        <h2 id="checks-title" className="page-title">Checks</h2>
        {submission && <p id="checks-package-status" className="page-subtitle">{submission} <button className="btn" data-variant="link" onClick={onPackage}>View package</button></p>}
      </div>
      <button className="btn" data-variant="secondary" disabled={busy || running || readOnly} aria-describedby={readOnly ? 'checks-read-only' : undefined} onClick={onRun}>{running ? 'Running…' : 'Run checks'}</button>
    </header>
    {readOnly && <p id="checks-read-only" className="muted">Viewers cannot run checks.</p>}
    {groups.length > 0 && <div id="checks-toolbar" className="toolbar">
      <div id="checks-filters" className="segmented scroll-quiet" role="group" aria-label="Filter by severity">
        {filters.map(([value, label]) => (value === 'all' || severity === value || groups.some(({ finding }) => finding.severity === value)) &&
          <button key={value} aria-pressed={severity === value} onClick={() => setSeverity(value)}>
            {label} <span>{totals[value]}</span>
          </button>)}
      </div>
      <input type="search" aria-label="Search findings" placeholder="Search findings…" value={query} onChange={event => setQuery(event.target.value)} />
      <span id="checks-count" className="muted num" role="status"><MetaRow items={[
        `${visible.length === groups.length ? visible.length : `${visible.length} of ${groups.length}`} unique`,
        `${occurrences} ${occurrences === 1 ? 'report' : 'reports'}`,
      ]} /></span>
    </div>}
    <div id="checks-scroll" ref={scroll} tabIndex={0} role="region" aria-label="Check results">
      {!!notes?.length && <details id="design-notes">
        <summary>Design notes <span className="badge" data-status="neutral">{notes.length}</span></summary>
        <ul>{notes.map((note, index) => <li key={`${index}:${note}`}>{note}</li>)}</ul>
      </details>}
      {visible.length > 0 ? <table id="finding-table" className="data-table">
        <caption className="sr-only">Design and job findings for this revision. Identical findings share a row.</caption>
        <thead><tr>{['Severity', 'Rule', 'Message', 'Reports'].map(title => <th scope="col" key={title}>{title}</th>)}</tr></thead>
        <tbody id="finding-list">
          {visible.map(({ finding: { code, severity, message, ref }, count }) =>
            <tr className="finding" data-finding-code={code} data-severity={severity} key={JSON.stringify([severity, code, message, ref])}>
              <td><span className="badge" data-status={severity === 'error' ? 'fail' : severity}>{severity[0].toUpperCase() + severity.slice(1)}</span></td>
              <td className="mono">{code}</td>
              <td>{message}{ref && <button className="btn mono" data-variant="link" onClick={() => onSelect(ref)} aria-label={`Show ${ref} on PCB`}>{ref} ↗</button>}</td>
              <td className="num">{count > 1 && `×${count}`}</td>
            </tr>)}
        </tbody>
      </table> : groups.length ? <p className="empty-state" data-inline>No findings match these filters. <button className="btn" data-variant="link" onClick={() => { setSeverity('all'); setQuery('') }}>Clear filters</button></p>
        : <p className="empty-state" data-inline>{running ? 'Checking this revision…' : 'No findings to show. Run checks to validate this revision.'}</p>}
    </div>
  </section>
}
