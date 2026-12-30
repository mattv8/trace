import { Fragment } from 'react'
import { Icon } from './EditorShell'
import { RevisionText, type RevisionMeta } from './RevisionSelect'
import { parameterRangeBadge } from './LabReview'
import type { LabDiagnostic, LabReport } from './lab'
import './LabCircuitRunDetails.css'

export type Tone = 'pass' | 'fail' | 'warning' | 'info' | 'neutral'
export type ModelLine = { label: string; count: number; missing: boolean }
export type ResultNotes = { corrections: LabDiagnostic[]; unverified: LabDiagnostic[]; parameterNotes: LabDiagnostic[]; run: LabDiagnostic[] }
export const EMPTY_NOTES: ResultNotes = { corrections: [], unverified: [], parameterNotes: [], run: [] }
export type LabCircuitInspectorData = {
  title?: string
  pending?: boolean
  report?: LabReport
  models: ModelLine[]
  notes: ResultNotes
  limitations: string[]
  comparison: string
  revisionMeta?: RevisionMeta
  onTouch?: () => void
}

const SHORT_DIGEST = 12

export function correctionParts({ ref, message }: LabDiagnostic): { part?: string; text: string } {
  const prefix = ref ? `${ref}: ` : ''
  return { part: ref, text: prefix && message.startsWith(prefix) ? message.slice(prefix.length) : message }
}

export function parameterNoteWords(count: number): string {
  return `${count} parameter ${count === 1 ? 'note' : 'notes'}`
}

export function LabLimitations({ items, openly }: { items: string[]; openly: boolean }) {
  const list = <ul id="lab-limitations-list">{items.map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}</ul>
  if (openly) return <section id="lab-limitations" className="lab-limitations" aria-labelledby="lab-limitations-title">
    <h3 id="lab-limitations-title" className="section-title">Limitations</h3>{list}
  </section>
  return <details id="lab-limitations" className="lab-limitations"><summary>All limitations ({items.length}) <Icon name="Chevron" /></summary>{list}</details>
}

function sameItems<T>(a: T[], b: T[]): boolean {
  return a === b || (a.length === b.length && a.every((item, index) => item === b[index]))
}

export function sameInspectorData(a: LabCircuitInspectorData | null, b: LabCircuitInspectorData | null): boolean {
  if (a === b) return true
  if (!a || !b) return false
  return a.title === b.title && a.pending === b.pending && a.report === b.report &&
    a.comparison === b.comparison && a.revisionMeta === b.revisionMeta && a.onTouch === b.onTouch &&
    (a.models === b.models || (a.models.length === b.models.length && a.models.every((model, index) =>
      model.label === b.models[index].label && model.count === b.models[index].count && model.missing === b.models[index].missing))) &&
    sameItems(a.limitations, b.limitations) && sameItems(a.notes.corrections, b.notes.corrections) &&
    sameItems(a.notes.unverified, b.notes.unverified) && sameItems(a.notes.parameterNotes, b.notes.parameterNotes) &&
    sameItems(a.notes.run, b.notes.run)
}

function ParameterNotes({ items }: { items: LabDiagnostic[] }) {
  if (!items.length) return null
  const groups = new Map<string, LabDiagnostic[]>()
  for (const item of items) {
    const word = parameterRangeBadge(item.basis)?.word ?? item.code
    groups.set(word, [...(groups.get(word) ?? []), item])
  }
  return <section id="lab-parameter-notes">
    <h3 className="section-title">Parameter notes</h3>
    {[...groups].map(([word, notes]) => <div className="lab-parameter-group" key={word}>
      <strong>{word} ({notes.length})</strong>
      <ul>{notes.map((item, index) => <li key={`${item.code}-${item.ref ?? ''}-${index}`} data-diagnostic-code={item.code} data-diagnostic-ref={item.ref} data-parameter={item.parameter} data-range-basis={item.basis}>
        {item.message}{item.ref && !item.message.includes(item.ref) && <> <span className="mono">{item.ref}</span></>}
      </li>)}</ul>
    </div>)}
  </section>
}

export function LabCircuitRunDetails({ pending, report, models, notes, limitations, comparison, revisionMeta, onTouch }: LabCircuitInspectorData) {
  const otherModels = report?.coverage?.port_only ? models.filter(model => model.label !== 'pin map only') : models
  return <div id="lab-run-details" className="lab-run-details" onKeyDownCapture={onTouch} onPointerDownCapture={onTouch}>
    {pending && !report ? <p className="muted">Loading run details…</p> : <>
      {report && <dl className="kv">
        <dt>Engine</dt><dd>{[report.engine, report.version].filter(Boolean).join(' ')}</dd>
        <dt>Revision</dt><dd><RevisionText meta={revisionMeta} revision={report.revision} /></dd>
        {report.purpose === 'diagnostic' && <><dt>Suite</dt><dd>Diagnostic{report.diagnostic_suite_digest && <> <span className="mono" title={report.diagnostic_suite_digest}>{report.diagnostic_suite_digest.slice(0, SHORT_DIGEST)}</span></>}</dd></>}
        {report.waveform_sha256 && <><dt>Waveform</dt><dd className="mono" title={report.waveform_sha256}>{report.waveform_sha256.slice(0, SHORT_DIGEST)}</dd></>}
        {(otherModels.length > 0 || !!report.coverage?.port_only?.total) && <><dt>Models</dt><dd>{otherModels.map((model, index) => <Fragment key={model.label}>
          {index > 0 && ', '}<span className={model.missing ? 'lab-warning' : undefined}>{model.count} {model.label}</span>
        </Fragment>)}{(report.coverage?.port_only?.total ?? 0) > 0 && <>{otherModels.length > 0 && ', '}{report.coverage?.port_only?.total} port-only</>}</dd></>}
      </dl>}
      {notes.corrections.length > 0 && <section id="lab-model-corrections">
        <h3 className="section-title">Model corrections</h3>
        <ul>{notes.corrections.map((item, index) => {
          const { part, text } = correctionParts(item)
          return <li key={`${item.message}-${index}`}>{part && <><span className="mono">{part}</span> </>}{text}</li>
        })}</ul>
      </section>}
      {notes.unverified.map((item, index) => <p key={`${item.message}-${index}`}>{item.message}</p>)}
      {report && comparison && <p id="lab-comparison" className="muted">{comparison}</p>}
      <ParameterNotes items={notes.parameterNotes} />
      {report && report.status !== 'unavailable' && limitations.length > 0 && <LabLimitations items={limitations} openly={false} />}
      {!!Object.keys(report?.device_provenance ?? {}).length && <section id="lab-device-provenance">
        <h3 className="section-title">Packaged device models</h3>
        {Object.entries(report?.device_provenance ?? {}).map(([ref, device]) => <div data-device-provenance={ref} key={ref}>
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
    </>}
  </div>
}
