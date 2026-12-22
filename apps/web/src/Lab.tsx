import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError } from './api'
import type { createApi } from './api'
import { LabFields } from './LabFields.tsx'
import { garageNumbers, ledNumbers, passiveNumbers, retainGeneralSettings, validSettings } from './labFields'
import { LabScope } from './LabScope.tsx'
import { LabFirmware, LabStimulusLine, stimulusSummary } from './LabFirmware.tsx'
import { CheckRows, LabCoverageSection, LabDiagnostics } from './LabReview.tsx'
import { MetaRow } from './MetaRow'
import type { LabInfo, LabReport, LabSettings } from './lab'
import { shortHash, type FirmwareLoad, type OpenTrace } from './labFirmware'
import { classifyStimulus } from './labFirmwareGuard'
import { FirmwareLive } from './FirmwareLivePanel'
import { isCurrentLabRevision } from './firmwareLive'
import type { Project } from './types'
import './Lab.css'

type LabProps = {
  project: Project
  api: ReturnType<typeof createApi>
  onError: (error: unknown) => void
  requestedRevision?: string
  canWrite?: boolean
}

function numberFields(info: LabInfo) {
  return info.profile === 'garage' ? garageNumbers : info.profile === 'passive' ? passiveNumbers : info.profile === 'led' ? ledNumbers : []
}

function retainedSettings(info: LabInfo, previous: LabSettings): LabSettings {
  return Object.fromEntries(Object.entries(info.defaults).map(([key, fallback]) => {
    let value = previous[key] ?? fallback
    const range = numberFields(info).find((field) => field.key === key)
    if (range && String(value).trim() && Number.isFinite(Number(value))) {
      value = Math.min(range.max, Math.max(range.min, Number(value)))
    }
    return [key, value]
  }))
}

function checkCounts(checks: LabReport['checks']) {
  const counts = { fail: 0, unknown: 0, pass: 0 }
  checks.forEach((check) => { counts[check.status]++ })
  return [`${counts.fail} fail`, `${counts.unknown} not verified`, `${counts.pass} pass`]
}

const modelFidelities = ['spice', 'analytical', 'behavioral', 'unsupported']
const modelCountLabels: Record<string, string> = { spice: 'SPICE', analytical: 'analytical', behavioral: 'behavioral', unsupported: 'not modeled' }
const fidelityLabels: Record<string, string> = { spice: 'SPICE', analytical: 'Analytical', behavioral: 'Behavioral' }
const statusLabels: Record<string, string> = { partial: 'Partial', simulated: 'Simulated', unavailable: 'Unavailable' }

function modelCounts(models: LabInfo['models']) {
  const unknown = [...new Set(models.map((model) => model.fidelity as string).filter((fidelity) => !modelFidelities.includes(fidelity)))]
  return [...modelFidelities, ...unknown].map((fidelity) => ({
    fidelity,
    count: models.filter((model) => model.fidelity === fidelity).length,
    label: modelCountLabels[fidelity] ?? fidelity,
  }))
}

export function Lab({ project, api, onError, requestedRevision, canWrite = true }: LabProps) {
  const revision = requestedRevision || project.revision
  const identity = `${project.name}\0${revision}`
  const current = useRef(identity)
  const epoch = useRef(0)
  if (current.current !== identity) {
    current.current = identity
    epoch.current++
  }
  const previous = useRef<{ profile: LabInfo['profile']; settings: LabSettings } | null>(null)
  const [infoState, setInfoState] = useState<{ identity: string; info: LabInfo } | null>(null)
  const [settings, setSettings] = useState<LabSettings>({})
  const [resultState, setResultState] = useState<{ identity: string; report: LabReport; sent: LabSettings } | null>(null)
  const [noticeState, setNoticeState] = useState<{ identity: string; text: string } | null>(null)
  const [inspectError, setInspectError] = useState('')
  const [runError, setRunError] = useState('')
  const [running, setRunning] = useState(false)
  const [retry, setRetry] = useState(0)
  const [firmwareState, setFirmwareState] = useState<{ identity: string; load: FirmwareLoad } | null>(null)
  const [firmwareRetry, setFirmwareRetry] = useState(0)
  const [openTrace, setOpenTrace] = useState<OpenTrace | null>(null)
  const [traceOpens, setTraceOpens] = useState(0)
  const traceOpener = useRef<HTMLElement | null>(null)
  const resultsRef = useRef<HTMLDivElement>(null)
  const focusAfterRun = useRef<HTMLElement | null>(null)
  const info = infoState?.identity === identity ? infoState.info : null
  const result = resultState?.identity === identity ? resultState : null
  const firmware = firmwareState?.identity === identity ? firmwareState.load : null

  useEffect(() => {
    let active = true
    current.current = identity
    setInfoState(null)
    setResultState(null)
    setInspectError('')
    setRunError('')
    setRunning(false)
    api.labInspect(project.name, revision).then((next) => {
      if (!active || current.current !== identity) return
      if (next.revision !== revision) throw new Error('Lab models returned for a different revision.')
      let nextSettings: LabSettings = { ...next.defaults }
      let nextNotice = ''
      if (next.profile === 'general') {
        const retained = retainGeneralSettings(next, previous.current?.profile === next.profile ? previous.current.settings : {})
        nextSettings = retained.settings
        nextNotice = retained.notice ?? ''
      } else if (previous.current?.profile === next.profile) {
        nextSettings = retainedSettings(next, previous.current.settings)
      }
      previous.current = { profile: next.profile, settings: nextSettings }
      setSettings(nextSettings)
      setNoticeState(nextNotice ? { identity, text: nextNotice } : null)
      setInfoState({ identity, info: next })
    }).catch((error: unknown) => {
      if (!active || current.current !== identity) return
      if (error instanceof ApiError && error.status === 401) onError(error)
      else setInspectError(error instanceof Error ? error.message : 'Request failed')
    })
    return () => {
      active = false
      if (current.current === identity) { current.current = ''; epoch.current++ }
    }
  }, [api, project.name, revision, identity, onError, retry])

  // Firmware evidence has its own request and state, so its failure never hides the models. Only the garage
  // profile has firmware evidence, so other profiles make no request.
  const firmwareEnabled = info?.profile === 'garage'
  useEffect(() => {
    if (!firmwareEnabled) return
    let active = true
    setFirmwareState(null)
    setOpenTrace(null)
    api.labFirmware(project.name, revision).then((view) => {
      if (!active) return
      if (view && view.revision !== revision) throw new Error('Firmware evidence returned for a different revision.')
      setFirmwareState({ identity, load: { status: 'loaded', view } })
    }).catch((error: unknown) => {
      if (!active) return
      if (error instanceof ApiError && error.status === 401) onError(error)
      else setFirmwareState({ identity, load: { status: 'error', message: error instanceof Error ? error.message : 'Request failed' } })
    })
    return () => { active = false }
  }, [api, project.name, revision, identity, onError, firmwareRetry, firmwareEnabled])

  useEffect(() => {
    if (running || !focusAfterRun.current) return
    const target = focusAfterRun.current
    focusAfterRun.current = null
    if (target.isConnected && !target.closest('[hidden]')) target.focus({ preventScroll: true })
  }, [running])

  const nets = [...new Set(project.design.components.flatMap((component) => Object.values(component.pins ?? {})))].sort()
  const updateSettings = (next: LabSettings) => {
    setSettings(next)
    setResultState(null)
    setNoticeState(null)
    setRunError('')
    if (info) previous.current = { profile: info.profile, settings: next }
  }

  async function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canWrite || !info || running || !isCurrentLabRevision(revision, project.revision, project.history) || !validSettings(info, settings, nets)) return
    const sent = { ...settings }
    numberFields(info).forEach(({ key }) => { sent[key] = Number(sent[key]) })
    const requestIdentity = identity
    const requestEpoch = ++epoch.current
    const isCurrent = () => current.current === requestIdentity && epoch.current === requestEpoch
    focusAfterRun.current = event.currentTarget.contains(document.activeElement) ? document.activeElement as HTMLElement : null
    setRunning(true)
    setRunError('')
    try {
      const report = await api.labRun(project.name, revision, sent)
      if (!isCurrent()) return
      if (report.revision !== revision) throw new Error('Lab result returned for a different revision.')
      setResultState({ identity: requestIdentity, report, sent })
      if (window.matchMedia('(max-width: 719px)').matches && !resultsRef.current?.closest('[hidden]')) resultsRef.current?.scrollIntoView({ block: 'start' })
    } catch (error) {
      if (!isCurrent()) return
      if (info.profile === 'general') setResultState(null)
      if (error instanceof ApiError && error.status === 401) onError(error)
      else setRunError(error instanceof Error ? error.message : 'Request failed')
    } finally {
      if (isCurrent()) setRunning(false)
    }
  }

  // Close returns focus to the control that opened the trace, or to its record heading if that control is gone.
  function showTrace(trace: OpenTrace, opener: HTMLElement) {
    traceOpener.current = opener
    setOpenTrace(trace)
    setTraceOpens((count) => count + 1)
  }

  // A control inside a collapsed details, or a hidden one, cannot take focus: fall back to the record heading.
  function closeTrace() {
    const opener = traceOpener.current
    const heading = openTrace ? document.getElementById(`lab-evidence-${shortHash(openTrace.record.sha256)}`) : null
    setOpenTrace(null)
    const reachable = opener?.isConnected && !opener.closest('details:not([open]), [hidden]')
    const target = reachable ? opener : heading
    target?.focus({ preventScroll: true })
  }

  const report = result?.report
  const stimulus = report ? classifyStimulus(report.stimulus, report.status) : null
  const differences = result && Object.entries(report!.settings)
    .filter(([key, value]) => result.sent[key] !== value)
    .map(([key, value]) => `${key} ${result.sent[key]} → ${value}`)
  const labels = { garage: 'Garage', passive: 'Passive', led: 'LED', general: 'General', unsupported: 'Unsupported' }
  const general = info?.profile === 'general'
  const noBenches = general && !info.benches?.length
  const staleRevision = !isCurrentLabRevision(revision, project.revision, project.history)
  const notice = noticeState?.identity === identity ? noticeState.text : ''
  const coverage = report?.coverage ?? info?.coverage
  const unverifiedCount = Array.isArray(coverage?.unverified) ? coverage.unverified.length : 0
  const unverifiedModels = !!info?.models.some(model => model.verified === false) || unverifiedCount > 0
  const statusLabel = report && (report.status === 'simulated' && general && unverifiedModels ? 'Simulated (unverified models)' : statusLabels[report.status] ?? report.status)
  const statusTone = report && (report.status === 'simulated' ? (general ? 'warning' : 'pass') : report.status === 'partial' ? 'warning' : 'neutral')
  const shown = (key: string) => String(report?.settings[key] ?? result?.sent[key] ?? '—')
  const diagnostics = (running ? info?.diagnostics : (report?.diagnostics ?? info?.diagnostics ?? [])) ?? []
  const shownDiagnostics = diagnostics.filter(item => !(noBenches && item.code === 'NO_BENCH'))
  const shownLimitations = !report ? [] : general && report.status === 'unavailable' ? report.limitations.filter(item => !shownDiagnostics.some(diagnostic => diagnostic.message === item)) : report.limitations
  const runDescribedBy = [noBenches && 'lab-no-benches', staleRevision && 'lab-run-reason', !canWrite && 'lab-viewer-reason'].filter(Boolean).join(' ') || undefined

  return <section id="lab-panel" className="page">
    <div className="page-header">
      <div><h2 className="page-title">Lab</h2><p className="page-subtitle"><MetaRow items={[`Virtual instruments for ${revision.slice(0, 12)}`, ...(info ? [labels[info.profile]] : [])]} /></p></div>
    </div>
    <div id="lab-run-summary" aria-live="polite">
      {running ? 'Running…' : report ? <><div className="toolbar"><span className="badge" data-status={statusTone}>{statusLabel}</span><span>{report.engine}{report.version ? ` ${report.version}` : ''}</span>{general && <><span>bench <span className="mono">{shown('bench')}</span></span><span data-lab-meta="corner" className="lab-meta-corner">corner <span className="mono">{shown('corner')}</span></span></>}<span className="mono">{report.revision.slice(0, 12)}</span>{report.waveform_sha256 && <span>wave <span className="mono" title={report.waveform_sha256}>{report.waveform_sha256.slice(0, 12)}</span></span>}{checkCounts(report.checks).map(count => <span key={count}>{count}</span>)}</div><div className="toolbar muted"><span>Models:</span>{modelCounts(info?.models ?? []).map(({ fidelity, count, label }) => <span key={fidelity} className={fidelity === 'unsupported' && count ? 'lab-warning' : undefined}>{count} {label}</span>)}</div>{!!differences?.length && <div className="toolbar muted"><span>Server adjusted:</span>{differences.map(difference => <span key={difference}>{difference}</span>)}</div>}<span className="sr-only">{`Run complete: ${statusLabel}, ${checkCounts(report.checks).join(', ')}${stimulus ? `, stimulus ${stimulusSummary(stimulus)}` : ''}.`}</span></> : null}
    </div>
    <FirmwareLive key={identity} api={api} name={project.name} revision={revision} current={!staleRevision} canWrite={canWrite} />
    {inspectError ? <div role="alert" className="banner lab-error" data-tone="error">{inspectError} <button className="btn" data-variant="ghost" type="button" onClick={() => setRetry((value) => value + 1)}>Retry</button></div> : !info ? <div className="empty-state" data-inline>Loading lab models…</div> : <>
      {info.profile === 'unsupported' && <p>This revision has no supported lab profile.</p>}
      <div id="lab-layout" className="lab-layout">
        {info.profile !== 'unsupported' && <form id="lab-settings" noValidate onSubmit={(event) => void run(event)}><fieldset disabled={running}><legend>Settings</legend><LabFields info={info} settings={settings} nets={nets} onChange={updateSettings} />{noBenches && <p className="empty-state" data-inline id="lab-no-benches">This design has no testbenches. Add one to the simulation spec to run the Lab.</p>}{general && <p className="muted" id="lab-settings-notice" aria-live="polite">{notice}</p>}</fieldset><button className="btn lab-run" data-variant="primary" type="submit" disabled={!canWrite || running || staleRevision || !validSettings(info, settings, nets)} aria-describedby={runDescribedBy}>{running ? 'Running…' : general ? 'Run bench' : info.profile === 'garage' ? 'Run scenario' : 'Run analysis'}</button>{!canWrite && <p id="lab-viewer-reason" className="muted">Viewers cannot run simulations.</p>}{staleRevision && <p id="lab-run-reason" className="muted">Lab runs only on the current revision. Switch to latest to run.</p>}</form>}
        <div id="lab-results" ref={resultsRef} aria-busy={running}>
          {runError && <div role="alert" className="banner lab-error" data-tone="error">{runError} <button className="btn" data-variant="ghost" type="button" onClick={() => setRunError('')}>Dismiss</button></div>}
          <LabDiagnostics diagnostics={shownDiagnostics} />
          <div id="lab-result-content" className={running ? 'lab-previous' : undefined}>
            {report ? <>
              {report.status === 'partial' && <div className="banner" data-tone="warning">Partial result. Some parts use simplified or no models; passing checks cover only the modeled behavior. <button type="button" className="btn" data-variant="link" onClick={() => document.getElementById('lab-models')?.scrollIntoView({ block: 'start' })}>View models</button></div>}
              {!!shownLimitations.length && <section id="lab-limitations"><h2 className="section-title">Limitations</h2><ul>{shownLimitations.map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}</ul></section>}
              {stimulus && <LabStimulusLine stimulus={stimulus} load={firmware} onShowTrace={showTrace} />}
              {report.status !== 'unavailable' && <LabScope report={report} general={general} />}
              <section id="lab-checks"><h2 className="section-title">Lab checks <span className="muted"><MetaRow items={checkCounts(report.checks)} /></span></h2><CheckRows checks={report.checks} general={general} empty={report.status !== 'unavailable'} /></section>
            </> : info.profile !== 'unsupported' && <div className="empty-state" data-inline>Set inputs and run. Results apply to revision {revision.slice(0, 12)}.</div>}
            {info.profile === 'garage' && <LabFirmware load={firmware} api={api} projectName={project.name} onError={onError} onRetry={() => setFirmwareRetry((value) => value + 1)}
              openTrace={openTrace} openCount={traceOpens} onShowTrace={showTrace} onCloseTrace={closeTrace} />}
            <LabCoverageSection coverage={report?.coverage ?? info.coverage} />
            <section id="lab-models"><h2 className="section-title">Models</h2><div id="lab-models-scroll" className="lab-table"><table id="lab-models-table" className="data-table"><thead><tr><th>Ref</th><th>Model</th><th>Fidelity</th><th>Source</th></tr></thead><tbody>{info.models.map((model, index) => <tr data-model-ref={model.ref} key={`${model.ref}-${index}`}><td className="mono lab-model-ref">{model.ref}</td><td className="lab-model-detail">{model.model}{model.private && <> <span className="badge" data-status="neutral" title="Private model; not run natively">Private</span></>}{model.verified === false && <> <span className="badge" data-status="warning">Unverified</span></>}</td><td className="lab-model-fidelity">{model.fidelity === 'unsupported' ? <span className="badge" data-status="neutral">Not modeled</span> : fidelityLabels[model.fidelity] ?? model.fidelity}</td><td className="lab-model-detail">{model.source}</td></tr>)}</tbody></table></div></section>
            <section id="lab-backends"><h2 className="section-title">Backends</h2>{info.backends.map((backend, index) => <div className="record-row lab-backend" data-backend-name={backend.name} key={`${backend.name}-${index}`}><strong>{backend.name}</strong><span><span className="badge" data-status={backend.available ? 'pass' : 'neutral'}>{backend.available ? 'Available' : 'Missing'}</span></span><span className="muted">{backend.detail}{/qemu|renode/i.test(backend.name) && ' Local CLI only.'}{/picsimlab/i.test(backend.name) && ' Discovery only.'}</span></div>)}</section>
          </div>
        </div>
      </div>
    </>}
  </section>
}
