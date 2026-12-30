import { Fragment, type ReactNode } from 'react'
import { amountText, NO_VALUE } from './LabChecks'
import { MetaRow } from './MetaRow'
import { httpsSource } from './engineeringReview'
import type { LabReport, LabStressAdvisory, LabStressOmittedPart, LabStressStatus } from './lab'
import { RoutePair } from './routedPathUi'
import './LabChecks.css'

const STATUS: Record<LabStressStatus, { order: number; tone: string; word: string }> = {
  exceeded: { order: 0, tone: 'fail', word: 'Exceeded' },
  insufficient_data: { order: 1, tone: 'warning', word: 'Not verified' },
  within_limit: { order: 2, tone: 'pass', word: 'Within limit' },
}
const QUANTITIES: Record<string, string> = {
  differential_voltage: 'Differential voltage', reverse_voltage: 'Reverse voltage',
  peak_to_peak_voltage: 'Peak-to-peak voltage', pulse_power: 'Pulse power',
  pulse_energy: 'Pulse energy', peak_current: 'Peak current',
}

export function stressSummaryCounts(advisories: LabStressAdvisory[] | undefined): { exceeded: number; unverified: number; withinLimit: number } {
  const counts = { exceeded: 0, unverified: 0, withinLimit: 0 }
  for (const advisory of advisories ?? []) {
    if (advisory.status === 'exceeded') counts.exceeded++
    else if (advisory.status === 'insufficient_data') counts.unverified++
    else counts.withinLimit++
  }
  return counts
}

function omittedParts(advisories: LabStressAdvisory[]): LabStressOmittedPart[] {
  const parts = new Map<string, LabStressOmittedPart>()
  for (const advisory of advisories) {
    for (const part of advisory.omitted_protection ?? []) {
      const key = `${part.ref}\0${part.net}`
      if (!parts.has(key)) parts.set(key, part)
    }
  }
  return [...parts.values()]
}

function hasCalculatedValue(advisory: LabStressAdvisory): boolean {
  return advisory.peak != null || advisory.peak_diff_v != null || advisory.peak_current_a != null || advisory.energy_j != null
}

/** A resistor's pulse duration is its own quantity; a capacitor's duration is the time above its limit. */
function measurementNotes(advisory: LabStressAdvisory): ReactNode[] {
  const resistor = advisory.kind === 'resistor'
  return [
    ...(advisory.peak_at_s != null ? [`at ${amountText(advisory.peak_at_s, 's')}`] : []),
    ...(resistor && advisory.peak_diff_v != null ? [amountText(advisory.peak_diff_v, 'V')] : []),
    ...(resistor && advisory.peak_current_a != null ? [amountText(advisory.peak_current_a, 'A')] : []),
    ...(resistor && advisory.duration_s != null ? [`Pulse duration ${amountText(advisory.duration_s, 's')}`] : []),
    ...(resistor && advisory.energy_j != null && advisory.quantity !== 'pulse_energy' ? [amountText(advisory.energy_j, 'J')] : []),
    ...(!resistor && advisory.duration_s != null && advisory.duration_s > 0 ? [`Time above limit ${amountText(advisory.duration_s, 's')}`] : []),
  ]
}

function sourceHost(href: string): string {
  return new URL(href).hostname.replace(/^www\./, '') || 'Limit source'
}

function StressMeasures({ advisory, notes }: { advisory: LabStressAdvisory; notes: ReactNode[] }) {
  const peak = <td className="lab-checks-cell lab-checks-number num" data-label="Peak">
    {advisory.peak != null ? amountText(advisory.peak, advisory.unit) : NO_VALUE}
    {notes.length > 0 && <span className="muted lab-checks-note"><MetaRow items={notes} /></span>}
  </td>
  if (advisory.status === 'insufficient_data') return <>
    {peak}
    <td className="lab-checks-cell lab-checks-detail" colSpan={2} data-label="Allowed">{advisory.detail}</td>
  </>
  return <>
    {peak}
    <td className="lab-checks-cell" data-label="Allowed">
      {advisory.allowed_text ?? (advisory.allowed != null ? `at most ${amountText(advisory.allowed, advisory.unit)}` : NO_VALUE)}
      {!!advisory.envelope_notes?.length && <span className="muted lab-checks-note"><MetaRow items={advisory.envelope_notes} /></span>}
    </td>
    <td className="lab-checks-cell lab-checks-number num" data-label="Margin">{advisory.margin != null ? amountText(advisory.margin, advisory.unit, 3) : NO_VALUE}</td>
  </>
}

function StressRow({ advisory }: { advisory: LabStressAdvisory }) {
  const status = STATUS[advisory.status]
  const quantity = QUANTITIES[advisory.quantity] ?? advisory.quantity.replace(/_/g, ' ').replace(/^./, char => char.toUpperCase())
  const href = httpsSource(advisory.source)
  const unverifiedOnly = advisory.status === 'insufficient_data' && !hasCalculatedValue(advisory)
  return <tr className="lab-checks-row" data-stress-advisory={advisory.id || `${advisory.ref}:${advisory.quantity}:${advisory.corner}`} data-stress-status={advisory.status}>
    <td className="lab-checks-cell">
      <span className="badge lab-checks-status" data-status={status.tone}>{status.word}</span> <strong className="mono">{advisory.ref}</strong> {quantity}
      <span className="muted lab-checks-note"><MetaRow items={[<RoutePair from={advisory.terminals[0]} to={advisory.terminals[1]} />, advisory.mpn ? <span className="mono">{advisory.mpn}</span> : null, advisory.corner].filter(Boolean)} /></span>
    </td>
    {unverifiedOnly
      ? <td className="lab-checks-cell lab-checks-detail" colSpan={3} data-label="Allowed">{advisory.detail}</td>
      : <StressMeasures advisory={advisory} notes={measurementNotes(advisory)} />}
    <td className="lab-checks-cell lab-stress-source" data-label="Source">{href ? <a href={href} target="_blank" rel="noopener noreferrer" aria-label={`Limit source for ${advisory.ref} (opens in new tab)`}>{sourceHost(href)}</a> : advisory.source}</td>
  </tr>
}

export function LabStressAdvisories({ report }: { report: LabReport }) {
  const advisories = report.stress_advisories
  if (report.status === 'unavailable' || !advisories?.length) return null
  const counts = stressSummaryCounts(advisories)
  const tallyWords = [
    ...(counts.exceeded ? [`${counts.exceeded} exceeded`] : []),
    ...(counts.unverified ? [`${counts.unverified} not verified`] : []),
    ...(counts.withinLimit ? [`${counts.withinLimit} within limit`] : []),
  ]
  const omitted = omittedParts(advisories)
  const ordered = [...advisories].sort((a, b) => STATUS[a.status].order - STATUS[b.status].order)
  return <section id="lab-stress-advisories" className="panel" aria-labelledby="lab-stress-advisories-heading">
    <h2 id="lab-stress-advisories-title" className="section-title"><span id="lab-stress-advisories-heading">Component stress</span> <span className="muted"><MetaRow items={tallyWords} /></span></h2>
    <p id="lab-stress-caveat" className="muted">Calculated from this run's simulated waveforms and compared with the cited limits. Not a measurement, and not a safety or reliability rating.</p>
    {omitted.length > 0 && <div id="lab-stress-omitted" className="banner" data-tone="warning"><span>Left out of these peaks: {omitted.map((part, index) => <Fragment key={`${part.ref}\0${part.net}`}>
      {index > 0 && (index === omitted.length - 1 ? ' and ' : ', ')}<span className="mono">{part.ref}</span>{part.value && ` (${part.value})`} on <span className="mono">{part.net}</span>
    </Fragment>)} {omitted.length === 1 ? 'has a pin map only, so its clamping is not in this result.' : 'have pin maps only, so their clamping is not in this result.'}</span></div>}
    <div className="lab-checks-scroll"><table id="lab-stress-advisories-table" className="data-table lab-checks-table lab-stress-table" data-reflow="cards">
      <thead><tr>{['Part', 'Peak', 'Allowed', 'Margin', 'Source'].map(name => <th key={name} scope="col" className="lab-checks-cell lab-checks-head">{name}</th>)}</tr></thead>
      <tbody>{ordered.map(advisory => <StressRow key={advisory.id || `${advisory.ref}:${advisory.quantity}:${advisory.corner}`} advisory={advisory} />)}</tbody>
    </table></div>
  </section>
}
