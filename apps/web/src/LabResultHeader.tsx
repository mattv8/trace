import type { BenchPurpose, LabReport, LabResultSummary } from './lab'
import type { FirmwareLoad, OpenTrace } from './labFirmware'
import type { StimulusView } from './labFirmwareGuard'
import { LabGeneratorResult } from './LabGeneratorResult.tsx'
import { LabStimulusLine } from './LabFirmware.tsx'
import { LabDiagnostics } from './LabReview'
import { MetaRow } from './MetaRow'
import { LabLimitations, parameterNoteWords, type ResultNotes, type Tone } from './LabCircuitRunDetails'
import { faultReplayNotice, type CheckTally } from './labResults'
import './LabResultHeader.css'


export type ResultLine = {
  title: string
  benchPurpose?: BenchPurpose
  status?: { label: string; tone: Tone }
  exploratory: boolean
  /** Null when the run has no counts to show, as an unavailable run has none. */
  checks: CheckTally | null
  stress?: { exceeded: number; unverified: number }
  unmodeled: number
  source?: string
  age?: string
  /** The sentence that screen readers hear when a run has just completed. */
  completion?: string
}

export type StimulusLine = { view: StimulusView; load: FirmwareLoad | null; onShowTrace: (trace: OpenTrace, opener: HTMLElement) => void }

export type LabResultHeaderProps = {
  line?: ResultLine
  report?: LabReport
  notes: ResultNotes
  limitations: string[]
  differences: string[]
  faultCase?: string
  stimulus?: StimulusLine
  onReuse?: () => void
  onOpenDetails?: () => void
}

/** Names shown in full in a count; a longer list shows two and counts the rest. */
const NAMES_SHOWN = 2

/** A row of the result list keeps the counts and the status of each check, but not the checks. */
export function tallyRow(row: LabResultSummary): CheckTally {
  return {
    ...row.checks,
    failed: Object.entries(row.check_status).filter(([, status]) => status === 'fail').map(([name]) => name),
  }
}

export function failureNames(names: string[]): string {
  if (names.length <= NAMES_SHOWN) return names.join(' and ')
  return `${names.slice(0, NAMES_SHOWN).join(', ')} and ${names.length - NAMES_SHOWN} more`
}

/** One badge per kind of check that is there, so that a zero never reads as news. */
export function checkBadges(tally: CheckTally): { word: string; tone: Tone }[] {
  const badges: { word: string; tone: Tone }[] = []
  if (tally.fail > 0) badges.push({ word: tally.failed.length ? `${tally.fail} fail: ${failureNames(tally.failed)}` : `${tally.fail} fail`, tone: 'fail' })
  if (tally.unknown > 0) badges.push({ word: `${tally.unknown} not verified`, tone: 'warning' })
  if (tally.pass > 0) badges.push({ word: `${tally.pass} pass`, tone: 'pass' })
  return badges.length ? badges : [{ word: 'No checks', tone: 'neutral' }]
}

export function correctionWords(count: number): string {
  return `${count} model ${count === 1 ? 'correction' : 'corrections'}`
}

function DetailsToggle({ corrections, parameterNotes, onOpen }: { corrections: number; parameterNotes: number; onOpen?: () => void }) {
  return <button id="lab-run-details-toggle" type="button" className="btn lab-run-details-toggle" data-variant="link" onClick={onOpen}>
    <span>Run details</span>
    {corrections > 0 && <span className="badge" data-status="warning">{correctionWords(corrections)}</span>}
    {parameterNotes > 0 && <span className="badge" data-status="neutral">{parameterNoteWords(parameterNotes)}</span>}
  </button>
}

function LineSummary({ line }: { line: ResultLine }) {
  return <>
    <strong>{line.title}</strong>
    {line.benchPurpose === 'diagnostic' && <span id="lab-run-purpose" className="badge" data-status="neutral" data-variant="tag" data-bench-purpose="diagnostic">Diagnostic</span>}
    {line.status && <span className="badge" data-status={line.status.tone} data-variant="tag">{line.status.label}</span>}
    {line.exploratory && <span className="badge" data-status="neutral" data-variant="tag">Exploratory</span>}
    {line.checks && checkBadges(line.checks).map(badge => <span key={badge.word} className="badge" data-status={badge.tone}>{badge.word}</span>)}
    {line.stress && (line.stress.exceeded > 0
      ? <span id="lab-run-stress" className="badge" data-status="fail">{`${line.stress.exceeded} stress ${line.stress.exceeded === 1 ? 'limit' : 'limits'} exceeded`}</span>
      : line.stress.unverified > 0 && <span id="lab-run-stress" className="badge" data-status="warning">{`${line.stress.unverified} stress ${line.stress.unverified === 1 ? 'limit' : 'limits'} not verified`}</span>)}
    {line.unmodeled > 0 && <span className="badge" data-status="warning">{line.unmodeled} not modeled</span>}
    {line.completion && <span className="sr-only">{line.completion}</span>}
  </>
}

/** The result of the page: its line, then, in full, what concerns this run, then the run's details when there is a report. */
export function LabResultHeader({ line, report, notes, limitations, differences, faultCase, stimulus, onReuse, onOpenDetails }: LabResultHeaderProps) {
  const probedPorts = report?.coverage?.port_only?.on_probed_rails ?? 0
  const aboveContinuous = (report?.device_loading ?? []).filter(item => item.regime === 'above_continuous')
  // A device-loading note is in the Device loading section of the checks while that section shows.
  const diagnostics = notes.run.filter(item => item.code !== 'DEVICE_LOADING' || aboveContinuous.length === 0)
  const hasDetails = Boolean(report || notes.parameterNotes.length || notes.corrections.length)
  return <section id="lab-result-header" className="panel" hidden={!line && !diagnostics.length && !hasDetails}>
    <div className="lab-result-line">
      {/* It also stands here while it is empty: a live region tells only of what changes after it was added. */}
      <div id="lab-run-summary" className="lab-run-summary" aria-live="polite">{line && <LineSummary line={line} />}{probedPorts > 0 && <span className="badge" data-status="warning">{probedPorts} {probedPorts === 1 ? 'port' : 'ports'} without behavior</span>}{aboveContinuous.length > 0 && <span className="badge" data-status="warning">{aboveContinuous.length} above rating</span>}</div>
      {line?.source && <span className="muted"><MetaRow items={[line.source, line.age].filter(Boolean)} /></span>}
      {hasDetails && <DetailsToggle corrections={notes.corrections.length} parameterNotes={notes.parameterNotes.length} onOpen={onOpenDetails} />}
    </div>
    {line?.benchPurpose === 'diagnostic' && <p className="lab-notice" data-lab-purpose-notice="diagnostic">Companion diagnostic suite. Does not gate manufacturing sign-off.</p>}
    {faultCase && <div id="lab-fault-replay" className="banner" data-tone="warning">{faultReplayNotice(faultCase)}</div>}
    {differences.length > 0 && <p className="lab-notice">Server adjusted: {differences.join(', ')}</p>}
    <LabDiagnostics diagnostics={diagnostics} />
    {report && <LabGeneratorResult report={report} onReuse={onReuse} />}
    {stimulus && <LabStimulusLine stimulus={stimulus.view} load={stimulus.load} onShowTrace={stimulus.onShowTrace} />}
    {report?.status === 'unavailable' && limitations.length > 0 && <LabLimitations items={limitations} openly />}
  </section>
}
