import { useId, useRef, type ReactNode } from 'react'
import { AgentPrompt } from './AgentPrompt'
import { LabUpload } from './LabUpload.tsx'
import { MetaRow } from './MetaRow'
import { formatRevision, type RevisionMeta } from './RevisionSelect'
import type { FirmwareUpload, FirmwareUploadFormatProfile } from './firmwareLive'
import type { ScenarioRow } from './labFirmwareState'
import { chipSecondsText, endedBadge, relativeTime } from './labRuns'
import { emptyDeviceUploadPrompt, formatBytes, type UploadPayload } from './labUpload'
import './LabDevice.css'

export type LabDeviceProps = {
  revisionMeta?: RevisionMeta
  mcu: { ref: string; target: string; mpn?: string; issues: string[] }
  flashBytes: number
  uploadProfile?: FirmwareUploadFormatProfile
  assignment?: { target: string; image: string }
  upload?: FirmwareUpload
  scenarios: ScenarioRow[]
  controls?: ReactNode
  reusable?: { revision: string; image: string; uploaded: string | null; scenarios: string[] }
  unavailable: string
  canWrite: boolean
  current: boolean
  busy: '' | 'upload' | 'power' | 'run' | 'reuse'
  problem: string
  notice: string
  uploadProblem: string
  now: Date
  projectName: string
  uploadOpen: boolean
  onUploadOpen(open: boolean): void
  onUpload(payload: UploadPayload): void
  onRun(scenario: ScenarioRow): void
  onReuse(): void
}

export function LabDevice(props: LabDeviceProps) {
  const { mcu, flashBytes, uploadProfile, assignment, upload, scenarios, controls, reusable, unavailable, canWrite, current, busy, problem, notice, uploadProblem, now, projectName, uploadOpen, onUploadOpen, onUpload, onRun, onReuse, revisionMeta } = props
  const uploadRef = useRef<HTMLButtonElement>(null)
  const reasonId = useId()
  const prompt = `Write a firmware scenario for ${mcu.ref} in ${projectName} that checks what the board must do, then run it.`
  const metadata: ReactNode[] = []
  if (flashBytes) metadata.push(`${formatBytes(flashBytes)} flash`)
  if (assignment) metadata.push(<>Firmware <span className="mono" title={assignment.image}>{assignment.image.slice(0, 12)}</span></>)
  if (upload?.source_redacted) metadata.push('Reused from another project')
  else if (upload?.source_project) {
    metadata.push(`Reused from ${upload.source_project}${upload.source_ref ? ` (${upload.source_ref})` : ''}`)
  }
  else if (upload?.from_revision) metadata.push(`Reused from ${formatRevision(revisionMeta, upload.from_revision)}`)
  else if (upload?.uploaded) metadata.push(`Uploaded ${relativeTime(upload.uploaded, now)}`)
  const uploadDisabled = !canWrite || !current || !!mcu.issues.length || !flashBytes
  const reuseCount = reusable?.scenarios.length ?? 0
  const reuseWords = reuseCount ? ` and ${reuseCount} scenario${reuseCount === 1 ? '' : 's'}` : ''
  const runReason = !canWrite ? 'Only owners and editors can run scenarios.' : !current ? 'Runs work on the latest revision.' : unavailable || (!assignment ? 'Upload firmware first.' : mcu.issues.join(' '))

  return <section data-mcu-ref={mcu.ref} className="lab-device" aria-label={`Device ${mcu.ref}`}>
    <div className="lab-device-head">
      <div className="lab-device-heading">
        <h2 className="section-title"><span className="mono">{mcu.ref}</span> {mcu.mpn || mcu.target}</h2>
        <MetaRow items={metadata} />
      </div>
      <button ref={uploadRef} type="button" className="btn" data-variant={!assignment && !uploadDisabled ? 'primary' : 'secondary'} aria-expanded={uploadOpen} disabled={uploadDisabled} onClick={() => onUploadOpen(!uploadOpen)}>Upload firmware</button>
    </div>
    {controls}
    {problem && <p role="alert">{problem}</p>}
    {notice && <p role="status" className="muted">{notice}</p>}
    {uploadOpen && <LabUpload mcuRef={mcu.ref} target={mcu.target} flashBytes={flashBytes} uploadProfile={uploadProfile} busy={busy === 'upload'} error={uploadProblem} onUpload={onUpload} onCancel={() => { onUploadOpen(false); uploadRef.current?.focus() }} />}
    {!!mcu.issues.length && <div role="note" className="banner" data-tone="warning">{mcu.ref} can't run until this is fixed:<ul>{mcu.issues.map(issue => <li key={issue}>{issue}</li>)}</ul></div>}
    {!assignment && !mcu.issues.length && <>
      <p className="muted">{emptyDeviceUploadPrompt(uploadProfile)}</p>
      {reusable && canWrite && current && <button type="button" className="btn lab-device-reuse" data-variant="secondary" data-lab-reuse={mcu.ref} aria-disabled={busy === 'reuse'} onClick={() => { if (!busy) onReuse() }}>{busy === 'reuse' ? 'Copying…' : `Use firmware${reuseWords} from ${formatRevision(revisionMeta, reusable.revision)}`}</button>}
    </>}
    <section data-scenarios-for={mcu.ref}>
      <h3 className="section-title">Scenarios</h3>
      {scenarios.length > 0 && runReason && <p id={reasonId} className="muted">{runReason}</p>}
      {scenarios.length ? scenarios.map(scenario => {
        const badge = scenario.run && endedBadge(scenario.run, scenario.code)
        const disabled = !canWrite || !current || !!unavailable || !assignment || !!mcu.issues.length || !!busy || scenario.run?.status === 'queued' || scenario.run?.status === 'running'
        return <div className="record-row lab-device-scenario" data-firmware-scenario={scenario.id} key={scenario.id}>
          <span><span className="mono">{scenario.id}</span>{(scenario.title || scenario.summary) && <span className="muted lab-device-scenario-description">{scenario.title || scenario.summary}</span>}</span>
          {scenario.isTooLong && <span className="muted">{chipSecondsText(scenario.endNs)}, too long to qualify</span>}
          {badge && <span className="badge" data-status={badge.tone}>{badge.word}</span>}
          <button type="button" className="btn" data-variant="link" aria-disabled={disabled} aria-describedby={runReason ? reasonId : undefined} aria-label={`Run ${scenario.id}${scenario.isTooLong ? ' as an experiment' : ''}`} onClick={() => { if (!disabled) onRun(scenario) }}>{scenario.isTooLong ? 'Run as experiment' : 'Run'}</button>
        </div>
      }) : <div className="lab-device-empty"><p>No scenarios yet. Ask an agent to write one.</p></div>}
    </section>
    <AgentPrompt target={mcu.ref} name="firmware scenario prompt" text={prompt} promptKind="firmware" />
  </section>
}
