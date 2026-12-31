import { Component, type ReactNode } from 'react'
import type { createApi } from './api'
import type { LabStimulus } from './lab'
import { LabPinTrace } from './LabPinTrace.tsx'
import { MetaRow } from './MetaRow'
import { format } from './labScope'
import type { StimulusView } from './labFirmwareGuard'
import {
  GATE_NAMES, INTERVENTION_KIND_WORDS, METHOD_COPY, MOCK_BLOCKER, NOT_RECOGNIZED_REASON, NS_PER_MS, PROFILE_IMAGE_SENTENCE, SCENARIO_REPEAT_NOTE, STEERED_HEADER_SENTENCE, STEERED_WORD, UNKNOWN_STIMULUS_SENTENCE,
  checkBadge, findStimulusScenario, gateBadge, gateReproducibilityLine, guestStateSentence, interventionConsequence,
  isFaultGate, isSteered, milliseconds, mockPassReason, physicalBadge, recordHeadingLead, scenarioBadge, scenarioRunsLine, shortHash, unreadableSentence, unrecognizedSentence,
  type EvidenceRule, type EvidenceScenario, type FaultClosure, type FirmwareEvidenceRecordView, type FirmwareEvidenceView, type FirmwareGateView,
  type FirmwareLoad, type OpenTrace, type PhysicalDesignItem,
} from './labFirmware'

export type LabFirmwareProps = {
  load: FirmwareLoad | null
  api: ReturnType<typeof createApi>
  projectName: string
  onError: (error: unknown) => void
  onRetry: () => void
  openTrace: OpenTrace | null
  openCount: number
  onShowTrace: (trace: OpenTrace, opener: HTMLElement) => void
  onCloseTrace: () => void
}

// Read-only. Nothing here starts, re-runs, deletes, copies or uploads evidence.
export function LabFirmware({ load, api, projectName, onError, onRetry, openTrace, openCount, onShowTrace, onCloseTrace }: LabFirmwareProps) {
  // No section while the request is in flight, and none for a project without firmware evidence.
  if (!load || (load.status === 'loaded' && load.view === null)) return null
  const view = load.status === 'loaded' ? load.view : null
  return <section id="lab-firmware" aria-labelledby="lab-firmware-title">
    <h2 id="lab-firmware-title" className="section-title sr-only">
      Firmware evidence{' '}
      {!!view?.records.length && <span className="muted"><MetaRow items={[`${view.records.length} ${view.records.length === 1 ? 'record' : 'records'}`]} /></span>}
    </h2>
    {load.status === 'error' && <FirmwareFailure message={load.message} onRetry={onRetry} />}
    {view && <FirmwareBoundary resetKey={load} onRetry={onRetry}>
      <FirmwareBody view={view} api={api} projectName={projectName} onError={onError} openTrace={openTrace} openCount={openCount} onShowTrace={onShowTrace} onCloseTrace={onCloseTrace} />
    </FirmwareBoundary>}
  </section>
}

export function FirmwareFailure({ message, onRetry }: { message?: string; onRetry: () => void }) {
  return <div id="lab-firmware-error" className="banner" data-tone="error" role="alert">
    Couldn't check for firmware evidence.{message ? ` ${message}` : ''} <button className="btn" data-variant="ghost" type="button" onClick={onRetry}>Retry</button>
  </div>
}

// Backstop: an unexpected render error shows the section's error state, not a blank page. The rest of the Lab keeps working.
class FirmwareBoundary extends Component<{ children: ReactNode; resetKey: unknown; onRetry: () => void }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  componentDidUpdate(previous: { resetKey: unknown }) {
    if (this.state.failed && previous.resetKey !== this.props.resetKey) this.setState({ failed: false })
  }

  render() {
    if (!this.state.failed) return this.props.children
    return <FirmwareFailure onRetry={() => { this.setState({ failed: false }); this.props.onRetry() }} />
  }
}

type FirmwareBodyProps = Omit<LabFirmwareProps, 'load' | 'onRetry'> & { view: FirmwareEvidenceView }

// The empty state names the reason no record is shown: an unreadable file wins over a record this version does not recognize.
function emptyTitle(view: FirmwareEvidenceView): string {
  if (view.unreadable.length > 0) return 'No readable firmware evidence'
  if (view.unrecognized.length > 0) return 'No records this version of the app can show'
  return 'No firmware evidence yet'
}

function NoRecords({ view }: { view: FirmwareEvidenceView }) {
  return <div id="lab-firmware-empty" className="empty-state" data-inline>
    <p className="empty-state-title">{emptyTitle(view)}</p>
    {view.record_command !== null && <p>Use this command template on your computer, replacing the placeholders with your values: <span className="mono">{view.record_command}{' --fixture-build <dir> --fixture-sources <dir>/sources --source-commit <commit> --image <image>'}</span>. Records appear here when it finishes. The browser cannot run firmware.</p>}
  </div>
}

function FirmwareBody({ view, api, projectName, onError, openTrace, openCount, onShowTrace, onCloseTrace }: FirmwareBodyProps) {
  const physicalIds = new Set(view.physical_items.map((item) => item.id))
  const hiddenCount = view.unreadable.length + view.unrecognized.length
  const current = view.current_firmware
  if (!view.records.length && !view.physical_items.length && !hiddenCount) return <NoRecords view={view} />
  return <>
    <p id="lab-firmware-intro" className="muted">Stored records of firmware run in an emulator, a mock or a calculation. They describe the firmware in a model of the ESP32, not this board. The page shows what each record states and does not check who wrote it.</p>
    <dl id="lab-firmware-current" className="kv">
      <dt>Current build</dt>
      <dd>{current
        ? <><span className="mono">{shortHash(current.sha256)}</span> <span className="muted">from {current.source}</span></>
        : 'Unknown. Trace does not know which firmware build is current, so records are not checked against one.'}</dd>
    </dl>
    {hiddenCount > 0 && <div id="lab-firmware-unreadable" className="banner" data-tone="warning">
      {view.unreadable.length > 0 && <span>{unreadableSentence(view.unreadable.length)}</span>}
      {view.unrecognized.length > 0 && <span>{unrecognizedSentence(view.unrecognized.length)}</span>}
      <details data-firmware-unreadable-files><summary>Show files</summary>
        <ul>
          {view.unreadable.map((item) => <li key={`${item.file}|${item.reason}`}>{item.file}: {item.reason}</li>)}
          {view.unrecognized.map((item, index) => <li key={item.sha256 ?? `no-digest-${index}`}>
            {item.sha256 === null ? 'A record without a readable digest' : `${item.sha256}.json`}: {NOT_RECOGNIZED_REASON}
          </li>)}
        </ul>
      </details>
    </div>}
    <section id="lab-firmware-physical" aria-labelledby="lab-firmware-physical-title">
      <h3 id="lab-firmware-physical-title" className="lab-evidence-subtitle">Needs a measurement on a real board</h3>
      {view.physical_items.length > 0
        ? <p className="muted">These items resolve only from a measurement a person enters. No emulation, mock or calculation record changes them.</p>
        : <p className="muted">This revision's design lists none of the items that only a measurement can resolve. Each record's "Not evidence for" list still applies.</p>}
      {view.physical_items.map((item) => <PhysicalRow key={item.id} item={item} />)}
    </section>
    {view.records.length > 0
      ? <div id="lab-firmware-records">
        {view.records.map((record) => <EvidenceRecord key={record.sha256} record={record} physicalIds={physicalIds} onShowTrace={onShowTrace} />)}
      </div>
      : <NoRecords view={view} />}
    {openTrace && <LabPinTrace key={openTrace.sha256} api={api} projectName={projectName} revision={view.revision} onError={onError}
      sha256={openTrace.sha256} scenario={openTrace.scenario} method={openTrace.record.method} steered={isSteered(openTrace.record)}
      openCount={openCount} onClose={onCloseTrace} />}
  </>
}

function PhysicalRow({ item }: { item: PhysicalDesignItem }) {
  const badge = physicalBadge(item)
  return <div className="record-row" data-design-item={item.id}>
    <span><span className="badge" data-status={badge.status}>{badge.word}</span></span>
    <div><strong className="mono">{item.id}</strong><p>{item.summary}</p></div>
  </div>
}

function SteeredBadge() {
  return <span className="badge" data-status="warning" data-steered="true">{STEERED_WORD}</span>
}

function EvidenceRecord({ record, physicalIds, onShowTrace }: {
  record: FirmwareEvidenceRecordView
  physicalIds: Set<string>
  onShowTrace: (trace: OpenTrace, opener: HTMLElement) => void
}) {
  const headingId = `lab-evidence-${shortHash(record.sha256)}`
  const steered = isSteered(record)
  const { subject, emulator } = record
  const controllerSources = Object.entries(subject.controller_sources_sha256 ?? {})
  return <article className="lab-evidence-record" data-evidence-sha256={record.sha256} aria-labelledby={headingId}>
    <header className="lab-evidence-head">
      <h3 id={headingId} tabIndex={-1}>{recordHeadingLead(record)}<span className="mono lab-evidence-target" translate="no">{subject.target}</span></h3>
      {steered && <span className="lab-evidence-badges"><SteeredBadge /></span>}
      {steered && <p className="muted lab-evidence-steered">{STEERED_HEADER_SENTENCE}</p>}
      <p className="muted lab-evidence-method">{record.acceptance_profile && record.method === 'emulated-peripheral'
        ? "Fixture firmware on Trace's patched QEMU emulator without network."
        : METHOD_COPY[record.method].sentence}</p>
      {subject.kind === 'profile-image' && <p className="muted lab-evidence-kind">{PROFILE_IMAGE_SENTENCE}</p>}
    </header>
    <dl className="kv" data-evidence-part="build">
      <dt>Firmware</dt>
      <dd><span className="mono" title={subject.firmware_sha256}>{shortHash(subject.firmware_sha256)}</span></dd>
      {record.acceptance_profile && <>
        <dt>Acceptance profile</dt>
        <dd data-lab-field="acceptance-profile">Digest <span className="mono" title={record.acceptance_profile.sha256}>{shortHash(record.acceptance_profile.sha256)}</span>, format {record.acceptance_profile.version}</dd>
      </>}
      <dt>Source</dt>
      <dd><span className="mono">{subject.source_commit.slice(0, 7)}</span> <span className="muted">{subject.source_commit_verified ? 'per the image\'s build record' : 'build record does not confirm this commit'}</span></dd>
      {subject.kind === 'fixture' && controllerSources.length > 0 && <>
        <dt>Controller sources</dt>
        <dd><MetaRow items={controllerSources.map(([file, sha256]) => <><span>{file}</span> <span className="mono">{shortHash(sha256, 8)}</span></>)} /></dd>
      </>}
      <dt>Toolchain</dt>
      <dd><MetaRow items={Object.entries(subject.toolchain).map(([key, value]) => `${key} ${value}`)} /></dd>
      <dt>Emulator</dt>
      <dd><MetaRow items={[
        <>base <span className="mono">{emulator.base_commit.slice(0, 7)}</span></>,
        <>Trace patches <span className="mono">{shortHash(emulator.patch_series_sha256, 8)}</span></>,
        `seed ${emulator.seed}`,
      ]} /></dd>
      <dt>Chip models</dt>
      <dd>{record.models.map((model) => <div key={`${model.name}|${model.version}|${model.validation}`}>
        <MetaRow items={[
          `${model.name} ${model.version}`,
          model.validation === 'silicon-correlated' ? 'correlated with silicon' : 'self-authored, not compared with silicon',
          ...countWords(model.rules, 'documented'),
          ...countWords(model.rules, 'observed-on-silicon'),
          `${model.rules.filter((rule) => rule.basis === 'assumed').length} assumed`,
        ]} />
      </div>)}</dd>
      <dt>Recorded</dt>
      <dd>{formatRecorded(record.created_at)}</dd>
    </dl>
    <div data-evidence-part="gates">
      <h4 className="lab-evidence-subtitle">Gate results in this record</h4>
      {record.gates.length === 0
        ? <p className="muted">No firmware gate covers these scenarios.</p>
        : record.gates.map((gate) => <GateRow key={gate.gate} gate={gate} record={record} />)}
    </div>
    <div data-evidence-part="interventions">
      <h4 className="lab-evidence-subtitle">Interventions</h4>
      {record.interventions.length === 0
        ? <p className="muted">This record declares none.</p>
        : record.interventions.map((intervention) => <div className="record-row" data-intervention-id={intervention.id} key={`${intervention.kind}|${intervention.id}`}>
          <span><span className="badge" data-status="neutral">{INTERVENTION_KIND_WORDS[intervention.kind]}</span></span>
          <div>
            <strong className="mono">{intervention.id}</strong>
            <p>{intervention.description}</p>
            {intervention.kind === 'guest-state' && <p>{guestStateSentence(intervention)}</p>}
            <p className="muted">{interventionConsequence(intervention.kind)}</p>
          </div>
        </div>)}
    </div>
    {/* Always visible: never inside a details element. */}
    <div data-evidence-part="not-evidence">
      <h4 className="lab-evidence-subtitle">Not evidence for</h4>
      <ul className="lab-evidence-not-list">
        {record.not_evidence_for.map((item) => <li key={item}>{physicalIds.has(item) ? <span className="mono">{item}</span> : item}</li>)}
      </ul>
    </div>
    {record.faults.length > 0 && <FaultTable faults={record.faults} />}
    <details data-evidence-part="scenarios">
      <summary>Scenarios and checks ({record.scenarios.length}){steered && <> <SteeredBadge /></>}</summary>
      {record.scenarios.some((scenario) => scenario.reproducibility === 'shape') && <p className="muted">{SCENARIO_REPEAT_NOTE}</p>}
      {record.scenarios.map((scenario) => <ScenarioRow key={scenario.id} scenario={scenario} record={record} onShowTrace={onShowTrace} />)}
    </details>
  </article>
}

const BASIS_WORDS = { documented: 'documented', 'observed-on-silicon': 'observed on silicon' } as const

// A count for a basis, omitted when zero. "assumed" is always shown by the caller.
function countWords(rules: EvidenceRule[], basis: keyof typeof BASIS_WORDS): string[] {
  const count = rules.filter((rule) => rule.basis === basis).length
  return count > 0 ? [`${count} ${BASIS_WORDS[basis]}`] : []
}

function formatRecorded(createdAt: string): string {
  const date = new Date(createdAt)
  return Number.isNaN(date.getTime()) ? createdAt : date.toLocaleString()
}

function GateRow({ gate, record }: { gate: FirmwareGateView; record: FirmwareEvidenceRecordView }) {
  const badge = gateBadge(gate, record.method)
  const repeat = gateReproducibilityLine(gate, record.method)
  const reasons = [...gate.blockers, ...(mockPassReason(gate, record.method) ? [MOCK_BLOCKER] : [])]
  // A steered record labels every gate row, because the image was steered for the whole run.
  const steered = gate.steered || isSteered(record)
  return <div className="record-row lab-evidence-gate" data-gate-id={gate.gate}>
    <span className="lab-evidence-badges">
      <span className="badge" data-status={badge.status}>{badge.word}</span>
      {steered && <SteeredBadge />}
    </span>
    <div>
      <strong>{GATE_NAMES[gate.gate]}</strong>
      <p>{gate.claim}</p>
      {gate.gate === 'firmware-network' && record.network_suite && <p data-lab-field="network-suite">
        Suite {record.network_suite.title} (<span className="mono">{record.network_suite.id}</span>), digest <span className="mono" title={record.network_suite.sha256}>{shortHash(record.network_suite.sha256)}</span>
      </p>}
      {reasons.length > 0 && <ul className="lab-evidence-blockers">{reasons.map((reason) => <li key={`${gate.gate}|${reason}`}>{reason}</li>)}</ul>}
      {isFaultGate(gate.gate) && <p className="muted">No pass or fail on safety. See the closure durations below.</p>}
    </div>
    {repeat && <span className="muted">{repeat}</span>}
  </div>
}

function FaultTable({ faults }: { faults: FaultClosure[] }) {
  return <div data-evidence-part="faults">
    <h4 className="lab-evidence-subtitle">Closure durations</h4>
    <p className="muted">How long each output stayed closed in total, including any time before the fault, in emulator time. No limit is applied and nothing here passes or fails. The longest closure on a real board is the stuck-contact measurement.</p>
    <div className="lab-evidence-table"><table className="data-table" data-evidence-part="fault-table">
      <thead><tr><th>Fault</th><th>Scenario</th><th>GPIO</th><th>Closed for</th><th>Observed for</th></tr></thead>
      <tbody>{faults.map((fault) => <tr key={`${fault.id}|${fault.window_ns}`} data-fault-id={fault.id}>
        <td>{fault.fault}</td>
        <td>{fault.scenario}</td>
        <td className="mono">GPIO{fault.gpio}</td>
        <td>{fault.closure_ns === null
          ? <span className="lab-warning">Still closed at the end of the {format(fault.window_ns / NS_PER_MS)} ms window</span>
          : <span className="num">{`${milliseconds(fault.closure_ns)} ms`}</span>}</td>
        <td className="num">{`${format(fault.window_ns / NS_PER_MS)} ms`}</td>
      </tr>)}</tbody>
    </table></div>
  </div>
}

function ScenarioRow({ scenario, record, onShowTrace }: {
  scenario: EvidenceScenario
  record: FirmwareEvidenceRecordView
  onShowTrace: (trace: OpenTrace, opener: HTMLElement) => void
}) {
  const diagnostic = record.gates.some((gate) => gate.diagnostic_cases?.includes(scenario.id))
  const badge = diagnostic ? { status: 'neutral', word: 'Diagnostic only' } : scenarioBadge(scenario)
  const passing = scenario.checks.filter((check) => check.status === 'pass').length
  const traceSha = scenario.pin_trace_sha256
  return <div className="record-row" data-scenario-id={scenario.id}>
    <span><span className="badge" data-status={badge.status}>{badge.word}</span></span>
    <div>
      <strong>{scenario.id}{scenario.id !== scenario.title && ` ${scenario.title}`}</strong>
      {diagnostic && <p className="muted">The APP CPU keeps running during this reset; the outcome is not defined for this case.</p>}
      <p className="muted">{scenario.checks.length === 0 ? 'No checks recorded' : `${passing} of ${scenario.checks.length} checks pass`}</p>
      {scenario.checks.length > 0 && <ul className="lab-evidence-checks" data-evidence-part="checks">
        {scenario.checks.map((check) => {
          const word = checkBadge(check)
          return <li key={`${check.name}|${check.detail}`} data-check-name={check.name}>
            <span className="badge" data-status={word.status}>{word.word}</span> {check.name}: {check.detail}
          </li>
        })}
      </ul>}
    </div>
    <div>
      <p className="muted">{scenarioRunsLine(scenario)}</p>
      {traceSha && (scenario.pin_trace_available
        ? <button className="btn lab-evidence-trace-button" data-variant="link" type="button" data-pin-trace={traceSha}
          onClick={(event) => onShowTrace({ sha256: traceSha, record, scenario }, event.currentTarget)}>Show pin trace</button>
        : <p className="muted">Pin trace file missing</p>)}
    </div>
  </div>
}

// The stimulus as the screen-reader run summary says it. It agrees with the visible line for each case.
export function stimulusSummary(stimulus: StimulusView): string {
  switch (stimulus.kind) {
    case 'calculation': return 'calculated pulses'
    case 'pin-trace': return `${METHOD_COPY[stimulus.method].heading.toLowerCase()} pin trace`
    case 'refused': return 'pin trace refused, not used'
    case 'unknown': return 'unknown'
  }
}

// The stimulus of a run. A pin trace is always named by its method. Without firmware data loaded,
// the line makes no match verdict.
export function LabStimulusLine({ stimulus, load, onShowTrace }: {
  stimulus: StimulusView
  load: FirmwareLoad | null
  onShowTrace: (trace: OpenTrace, opener: HTMLElement) => void
}) {
  if (stimulus.kind === 'calculation') {
    return <p id="lab-stimulus" className="toolbar" data-stimulus-kind="calculation">
      <span>Stimulus:</span>
      <span>Calculated pulses from</span>
      <span className="mono">rmt_capture.json</span>
      <span className="mono muted">{shortHash(stimulus.sha256, 8)}</span>
    </p>
  }
  if (stimulus.kind === 'refused') {
    return <p id="lab-stimulus" className="toolbar" data-stimulus-kind="refused">
      <span>Stimulus:</span>
      <span>Pin trace</span>
      {stimulus.sha256 !== null && <span className="mono muted">{shortHash(stimulus.sha256, 8)}</span>}
      <span className="badge" data-status="warning">Refused</span>
      <span className="muted">Not used for this run.</span>
    </p>
  }
  if (stimulus.kind === 'unknown') {
    return <p id="lab-stimulus" className="toolbar" data-stimulus-kind="unknown">
      <span>Stimulus:</span>
      <span className="badge" data-status="warning">Unknown</span>
      <span>{UNKNOWN_STIMULUS_SENTENCE}</span>
    </p>
  }
  const match = load?.status === 'loaded' && load.view ? findStimulusScenario(load.view, stimulus.sha256) : null
  const method = `${METHOD_COPY[stimulus.method].heading} pin trace`
  const steered = stimulus.steered || (match !== null && isSteered(match.record))
  return <p id="lab-stimulus" className="toolbar" data-stimulus-kind="pin-trace">
    <span>Stimulus:</span>
    <span>{match ? `${method}, scenario ${match.scenario.id} ${match.scenario.title}` : method}</span>
    <span className="mono muted">{shortHash(stimulus.sha256, 8)}</span>
    {steered && <SteeredBadge />}
    {match && match.record.method !== stimulus.method && <span className="badge" data-status="warning">Method differs from record</span>}
    {!match && load?.status === 'loaded' && <span className="badge" data-status="warning">Not in any record</span>}
    {match && <button className="btn lab-evidence-trace-button" data-variant="link" type="button"
      onClick={(event) => onShowTrace(match, event.currentTarget)}>Show pin trace</button>}
  </p>
}
