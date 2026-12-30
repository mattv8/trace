import { Fragment } from 'react'
import type { BenchPurpose, LabDiagnostic, LabReport, LabResultSummary } from './lab'
import type { FirmwareLoad, OpenTrace } from './labFirmware'
import type { StimulusView } from './labFirmwareGuard'
import { Icon } from './EditorShell'
import { LabGeneratorResult } from './LabGeneratorResult.tsx'
import { LabStimulusLine } from './LabFirmware.tsx'
import { LabDiagnostics } from './LabReview'
import { MetaRow } from './MetaRow'
import { RevisionText, type RevisionMeta } from './RevisionSelect'
import { faultReplayNotice, type CheckTally } from './labResults'
import './LabResultHeader.css'

export type Tone = 'pass' | 'fail' | 'warning' | 'info' | 'neutral'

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

export type ModelLine = { label: string; count: number; missing: boolean }

export type ResultNotes = { corrections: LabDiagnostic[]; unverified: LabDiagnostic[]; run: LabDiagnostic[] }

export type StimulusLine = { view: StimulusView; load: FirmwareLoad | null; onShowTrace: (trace: OpenTrace, opener: HTMLElement) => void }

export type LabResultHeaderProps = {
  revisionMeta?: RevisionMeta
  line?: ResultLine
  report?: LabReport
  models: ModelLine[]
  notes: ResultNotes
  limitations: string[]
  comparison: string
  differences: string[]
  faultCase?: string
  stimulus?: StimulusLine
  onReuse?: () => void
  detailsOpen: boolean
  onToggleDetails: () => void
}

/** Names shown in full in a count; a longer list shows two and counts the rest. */
const NAMES_SHOWN = 2
/** The start of a waveform or suite digest that a person can compare by eye. */
const SHORT_DIGEST = 12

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

/** The server writes the part in front of the message, so the part is shown once, in mono. */
export function correctionParts({ ref, message }: LabDiagnostic): { part?: string; text: string } {
  const prefix = ref ? `${ref}: ` : ''
  return { part: ref, text: prefix && message.startsWith(prefix) ? message.slice(prefix.length) : message }
}

function DetailsToggle({ corrections, open, onToggle }: { corrections: number; open: boolean; onToggle: () => void }) {
  return <button id="lab-run-details-toggle" type="button" className="btn lab-run-details-toggle" data-variant="link" aria-expanded={open} aria-controls="lab-run-details" onClick={onToggle}>
    <span>Run details</span>
    {corrections > 0 && <span className="badge" data-status="warning">{correctionWords(corrections)}</span>}
    <Icon name="Chevron" />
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

function Limitations({ items, openly }: { items: string[]; openly: boolean }) {
  const list = <ul id="lab-limitations-list">{items.map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}</ul>
  if (openly) return <section id="lab-limitations" className="lab-limitations" aria-labelledby="lab-limitations-title">
    <h3 id="lab-limitations-title" className="section-title">Limitations</h3>{list}
  </section>
  return <details id="lab-limitations" className="lab-limitations"><summary>All limitations ({items.length}) <Icon name="Chevron" /></summary>{list}</details>
}

function RunDetails({ report, models, notes, limitations, comparison, open, revisionMeta }: { report: LabReport; models: ModelLine[]; notes: ResultNotes; limitations: string[]; comparison: string; open: boolean; revisionMeta?: RevisionMeta }) {
  const otherModels = report.coverage?.port_only ? models.filter(model => model.label !== 'pin map only') : models
  return <section id="lab-run-details" className="lab-run-details" aria-label="Run details" hidden={!open}>
    <div className="lab-details-columns">
      <dl className="kv">
        <dt>Engine</dt><dd>{[report.engine, report.version].filter(Boolean).join(' ')}</dd>
        <dt>Revision</dt><dd><RevisionText meta={revisionMeta} revision={report.revision} /></dd>
        {report.purpose === 'diagnostic' && <><dt>Suite</dt><dd>Diagnostic{report.diagnostic_suite_digest && <> <span className="mono" title={report.diagnostic_suite_digest}>{report.diagnostic_suite_digest.slice(0, SHORT_DIGEST)}</span></>}</dd></>}
        {report.waveform_sha256 && <><dt>Waveform</dt><dd className="mono" title={report.waveform_sha256}>{report.waveform_sha256.slice(0, SHORT_DIGEST)}</dd></>}
        {(otherModels.length > 0 || !!report.coverage?.port_only?.total) && <><dt>Models</dt><dd>{otherModels.map((model, index) => <Fragment key={model.label}>
          {index > 0 && ', '}<span className={model.missing ? 'lab-warning' : undefined}>{model.count} {model.label}</span>
        </Fragment>)}{(report.coverage?.port_only?.total ?? 0) > 0 && <>{otherModels.length > 0 && ', '}{report.coverage?.port_only?.total} port-only</>}</dd></>}
      </dl>
      <div className="lab-details-notes">
        {notes.corrections.length > 0 && <section id="lab-model-corrections">
          <h3 className="section-title">Model corrections</h3>
          <ul>{notes.corrections.map((item, index) => {
            const { part, text } = correctionParts(item)
            return <li key={`${item.message}-${index}`}>{part && <><span className="mono">{part}</span> </>}{text}</li>
          })}</ul>
        </section>}
        {notes.unverified.map((item, index) => <p key={`${item.message}-${index}`}>{item.message}</p>)}
        {comparison && <p id="lab-comparison" className="muted">{comparison}</p>}
        {limitations.length > 0 && <Limitations items={limitations} openly={report.status === 'unavailable'} />}
      </div>
    </div>
    {!!Object.keys(report.device_provenance ?? {}).length && <section id="lab-device-provenance">
      <h3 className="section-title">Packaged device models</h3>
      {Object.entries(report.device_provenance ?? {}).map(([ref, device]) => <div data-device-provenance={ref} key={ref}>
        <dl className="kv">
          <dt>Ref</dt><dd className="mono">{ref}</dd>
          {device.mpn && <><dt>MPN</dt><dd className="mono">{device.mpn}</dd></>}
          <dt>Model</dt><dd>{device.model} v{device.version}</dd>
          {device.footprint && <><dt>Footprint</dt><dd>{device.footprint}</dd></>}
          <dt>Source</dt><dd>{device.source}</dd>
          <dt>Verification</dt><dd><span className="badge" data-status={device.verified ? 'pass' : 'warning'} data-variant="tag">{device.verified ? 'Verified' : 'Unverified'}</span></dd>
          <dt>Digest</dt><dd className="mono" title={device.digest}>{device.digest.slice(0, SHORT_DIGEST)}</dd>
          <dt>Pins</dt><dd><ul className="lab-pin-map" data-device-pins={ref}>{Object.entries(device.pins).map(([terminal, pad]) => {
            const pads = [pad, ...(device.shared_pads?.[terminal] ?? [])]
            return <li key={terminal} data-device-pin={terminal}><span className="mono">{terminal}</span>: {pads.length > 1 ? 'pads' : 'pad'} <span className="mono">{pads.join(', ')}</span></li>
          })}</ul></dd>
          {!!Object.keys(device.control_pins ?? {}).length && <><dt>Control pins</dt><dd><ul className="lab-pin-map" data-device-controls={ref}>
            {Object.entries(device.control_pins ?? {}).map(([name, info]) => <li key={name} data-device-control={name}><span className="mono">{name}</span>{info.pad ? <> (pad <span className="mono">{info.pad}</span>{info.net ? <>, <span className="mono">{info.net}</span></> : null})</> : null}: {info.note}</li>)}
          </ul></dd></>}
        </dl>
      </div>)}
    </section>}
  </section>
}

/** The result of the page: its line, then, in full, what concerns this run, then the run's details when there is a report. */
export function LabResultHeader({ line, report, models, notes, limitations, comparison, differences, faultCase, stimulus, onReuse, detailsOpen, onToggleDetails, revisionMeta }: LabResultHeaderProps) {
  const probedPorts = report?.coverage?.port_only?.on_probed_rails ?? 0
  const aboveContinuous = (report?.device_loading ?? []).filter(item => item.regime === 'above_continuous')
  // A device-loading note is in the Device loading section of the checks while that section shows.
  const diagnostics = notes.run.filter(item => item.code !== 'DEVICE_LOADING' || aboveContinuous.length === 0)
  return <section id="lab-result-header" className="panel" hidden={!line && !diagnostics.length}>
    <div className="lab-result-line">
      {/* It also stands here while it is empty: a live region tells only of what changes after it was added. */}
      <div id="lab-run-summary" className="lab-run-summary" aria-live="polite">{line && <LineSummary line={line} />}{probedPorts > 0 && <span className="badge" data-status="warning">{probedPorts} {probedPorts === 1 ? 'port' : 'ports'} without behavior</span>}{aboveContinuous.length > 0 && <span className="badge" data-status="warning">{aboveContinuous.length} above rating</span>}</div>
      {line?.source && <span className="muted"><MetaRow items={[line.source, line.age].filter(Boolean)} /></span>}
      {report && <DetailsToggle corrections={notes.corrections.length} open={detailsOpen} onToggle={onToggleDetails} />}
    </div>
    {line?.benchPurpose === 'diagnostic' && <div className="banner" data-tone="info" data-lab-purpose-notice="diagnostic">Companion diagnostic suite. Does not gate manufacturing sign-off.</div>}
    {faultCase && <div id="lab-fault-replay" className="banner" data-tone="warning">{faultReplayNotice(faultCase)}</div>}
    {differences.length > 0 && <div className="banner" data-tone="info">Server adjusted: {differences.join(', ')}</div>}
    <LabDiagnostics diagnostics={diagnostics} />
    {report && <LabGeneratorResult report={report} onReuse={onReuse} />}
    {stimulus && <LabStimulusLine stimulus={stimulus.view} load={stimulus.load} onShowTrace={stimulus.onShowTrace} />}
    {report && <RunDetails report={report} models={models} notes={notes} limitations={limitations} comparison={comparison} open={detailsOpen} revisionMeta={revisionMeta} />}
  </section>
}
