import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError } from './api'
import type { createApi } from './api'
import { LabFields } from './LabFields.tsx'
import { garageNumbers, ledNumbers, passiveNumbers, validSettings } from './labFields'
import { LabScope } from './LabScope.tsx'
import { LabFirmware, LabStimulusLine, stimulusSummary } from './LabFirmware.tsx'
import { MetaRow } from './MetaRow'
import type { LabInfo, LabReport, LabSettings } from './lab'
import { shortHash, type FirmwareLoad, type OpenTrace } from './labFirmware'
import { classifyStimulus } from './labFirmwareGuard'
import type { Project } from './types'
import './Lab.css'

type LabProps = {
  project: Project
  api: ReturnType<typeof createApi>
  onError: (error: unknown) => void
  requestedRevision?: string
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

function modelCounts(models: LabInfo['models']) {
  return (['spice', 'analytical', 'behavioral', 'unsupported'] as const).map((fidelity) => ({
    fidelity,
    count: models.filter((model) => model.fidelity === fidelity).length,
    label: { spice: 'SPICE', analytical: 'analytical', behavioral: 'behavioral', unsupported: 'not modeled' }[fidelity],
  }))
}

export function Lab({ project, api, onError, requestedRevision }: LabProps) {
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
      const nextSettings = previous.current?.profile === next.profile
        ? retainedSettings(next, previous.current.settings)
        : { ...next.defaults }
      previous.current = { profile: next.profile, settings: nextSettings }
      setSettings(nextSettings)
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
    setRunError('')
    if (info) previous.current = { profile: info.profile, settings: next }
  }

  async function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!info || running || revision !== project.revision || !validSettings(info, settings, nets)) return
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
  const statusLabel = report && { partial: 'Partial', simulated: 'Simulated', unavailable: 'Unavailable' }[report.status]
  const labels = { garage: 'Garage', passive: 'Passive', led: 'LED', unsupported: 'Unsupported' }

  return <section id="lab-panel" className="page">
    <div className="page-header">
      <div><h2 className="page-title">Lab</h2><p className="page-subtitle"><MetaRow items={[`Virtual instruments for ${revision.slice(0, 12)}`, ...(info ? [labels[info.profile]] : [])]} /></p></div>
    </div>
    <div id="lab-run-summary" aria-live="polite">
      {running ? 'Running…' : report ? <><div className="toolbar"><span className="badge" data-status={report.status === 'simulated' ? 'pass' : report.status === 'partial' ? 'warning' : 'neutral'}>{statusLabel}</span><span>{report.engine}</span><span className="mono">{report.revision.slice(0, 12)}</span>{checkCounts(report.checks).map(count => <span key={count}>{count}</span>)}</div><div className="toolbar muted"><span>Models:</span>{modelCounts(info?.models ?? []).map(({ fidelity, count, label }) => <span key={fidelity} className={fidelity === 'unsupported' && count ? 'lab-warning' : undefined}>{count} {label}</span>)}</div>{!!differences?.length && <div className="toolbar muted"><span>Server adjusted:</span>{differences.map(difference => <span key={difference}>{difference}</span>)}</div>}<span className="sr-only">{`Run complete: ${statusLabel}, ${checkCounts(report.checks).join(', ')}${stimulus ? `, stimulus ${stimulusSummary(stimulus)}` : ''}.`}</span></> : null}
    </div>
    {inspectError ? <div role="alert" className="banner lab-error" data-tone="error">{inspectError} <button className="btn" data-variant="ghost" type="button" onClick={() => setRetry((value) => value + 1)}>Retry</button></div> : !info ? <div className="empty-state" data-inline>Loading lab models…</div> : <>
      {info.profile === 'unsupported' && <p>This revision has no supported lab profile.</p>}
      <div id="lab-layout" className="lab-layout">
        {info.profile !== 'unsupported' && <form id="lab-settings" noValidate onSubmit={(event) => void run(event)}><fieldset disabled={running}><legend>Settings</legend><LabFields info={info} settings={settings} nets={nets} onChange={updateSettings} /></fieldset><button className="btn lab-run" data-variant="primary" type="submit" disabled={running || revision !== project.revision || !validSettings(info, settings, nets)}>{running ? 'Running…' : info.profile === 'garage' ? 'Run scenario' : 'Run analysis'}</button></form>}
        <div id="lab-results" ref={resultsRef} aria-busy={running}>
          {runError && <div role="alert" className="banner lab-error" data-tone="error">{runError} <button className="btn" data-variant="ghost" type="button" onClick={() => setRunError('')}>Dismiss</button></div>}
          <div id="lab-result-content" className={running ? 'lab-previous' : undefined}>
            {report ? <>
              {report.status === 'partial' && <div className="banner" data-tone="warning">Partial result. Some parts use simplified or no models; passing checks cover only the modeled behavior. <button type="button" className="btn" data-variant="link" onClick={() => document.getElementById('lab-models')?.scrollIntoView({ block: 'start' })}>View models</button></div>}
              {!!report.limitations.length && <section id="lab-limitations"><h2 className="section-title">Limitations</h2><ul>{report.limitations.map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}</ul></section>}
              {stimulus && <LabStimulusLine stimulus={stimulus} load={firmware} onShowTrace={showTrace} />}
              {report.status !== 'unavailable' && <LabScope report={report} />}
              <section id="lab-checks"><h2 className="section-title">Lab checks <span className="muted"><MetaRow items={checkCounts(report.checks)} /></span></h2>{[...report.checks].sort((a, b) => ({ fail: 0, unknown: 1, pass: 2 }[a.status] - { fail: 0, unknown: 1, pass: 2 }[b.status])).map((check, index) => <div className="record-row" data-check-name={check.name} key={`${check.name}-${index}`}><span><span className="badge" data-status={check.status === 'unknown' ? 'warning' : check.status}>{check.status === 'unknown' ? 'Not verified' : check.status === 'fail' ? 'Fail' : 'Pass'}</span></span><div><strong>{check.name}</strong><p>{check.detail}</p></div></div>)}</section>
            </> : info.profile !== 'unsupported' && <div className="empty-state" data-inline>Set inputs and run. Results apply to revision {revision.slice(0, 12)}.</div>}
            {info.profile === 'garage' && <LabFirmware load={firmware} api={api} projectName={project.name} onError={onError} onRetry={() => setFirmwareRetry((value) => value + 1)}
              openTrace={openTrace} openCount={traceOpens} onShowTrace={showTrace} onCloseTrace={closeTrace} />}
            <section id="lab-models"><h2 className="section-title">Models</h2><div id="lab-models-scroll" className="lab-table"><table id="lab-models-table" className="data-table"><thead><tr><th>Ref</th><th>Model</th><th>Fidelity</th><th>Source</th></tr></thead><tbody>{info.models.map((model, index) => <tr data-model-ref={model.ref} key={`${model.ref}-${index}`}><td className="mono lab-model-ref">{model.ref}</td><td className="lab-model-detail">{model.model}</td><td className="lab-model-fidelity">{model.fidelity === 'unsupported' ? <span className="badge" data-status="neutral">Not modeled</span> : { spice: 'SPICE', analytical: 'Analytical', behavioral: 'Behavioral' }[model.fidelity]}</td><td className="lab-model-detail">{model.source}</td></tr>)}</tbody></table></div></section>
            <section id="lab-backends"><h2 className="section-title">Backends</h2>{info.backends.map((backend, index) => <div className="record-row lab-backend" data-backend-name={backend.name} key={`${backend.name}-${index}`}><strong>{backend.name}</strong><span><span className="badge" data-status={backend.available ? 'pass' : 'neutral'}>{backend.available ? 'Available' : 'Missing'}</span></span><span className="muted">{backend.detail}{/qemu|renode/i.test(backend.name) && ' Local CLI only.'}{/picsimlab/i.test(backend.name) && ' Discovery only.'}</span></div>)}</section>
          </div>
        </div>
      </div>
    </>}
  </section>
}
