import { useEffect, useRef, useState } from 'react'
import type { createApi } from './api'
import type { FirmwareCapabilities, FirmwareEvent, FirmwareRun } from './firmwareLive'
import { firmwareUnavailableReason, groupVisibleEvents, injectablePins, isSelectedRun, waveformPath } from './firmwareLive'

type Props = { api: ReturnType<typeof createApi>; name: string; revision: string; current: boolean; canWrite: boolean }
const ACTIVE = new Set(['queued', 'running'])
const EVENT_LIMIT = 10000

export function FirmwareLive({ api, name, revision, current, canWrite }: Props) {
  const root = useRef<HTMLElement>(null)
  const [capabilities, setCapabilities] = useState<FirmwareCapabilities | null>(null)
  const [selected, setSelected] = useState('')
  const [storedRun, setRun] = useState<FirmwareRun | null>(null)
  const selectionEpoch = useRef(0)
  const [events, setEvents] = useState<FirmwareEvent[]>([])
  const [paused, setPaused] = useState(false)
  const [position, setPosition] = useState<number | null>(null)
  const [connection, setConnection] = useState('Connecting')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [pin, setPin] = useState('')
  const [retry, setRetry] = useState(0)
  const [injectionNotice, setInjectionNotice] = useState('')
  const run = isSelectedRun(selected, storedRun) ? storedRun : null

  function selectRun(id: string) {
    selectionEpoch.current++
    setSelected(id); setRun(null); setEvents([]); setPosition(null); setPaused(false); setPin(''); setBusy(false); setInjectionNotice(''); setError('')
  }

  useEffect(() => {
    let active = true
    let failed = false
    let timer: ReturnType<typeof setTimeout> | undefined
    selectionEpoch.current++
    setCapabilities(null); setSelected(''); setRun(null); setEvents([]); setError(''); setConnection('Connecting')
    async function refresh() {
      if (document.hidden || document.getElementById('lab-view')?.closest('[hidden]')) {
        timer = setTimeout(refresh, 3000); return
      }
      try {
        const data = await api.firmwareCapabilities(name, revision)
        if (!active) return
        if (data.revision !== revision) throw new Error('Firmware data returned for a different revision.')
        setCapabilities(data); setConnection('Connected')
        if (failed) setError('')
        failed = false
      } catch (failure) {
        if (active) { failed = true; setConnection('Disconnected'); setError(String(failure)) }
      }
      if (active) timer = setTimeout(refresh, 3000)
    }
    void refresh()
    return () => { active = false; selectionEpoch.current++; if (timer) clearTimeout(timer) }
  }, [api, name, revision, retry])

  useEffect(() => {
    if (!selected) return
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    let cursor = 0
    let observed = 0
    let failed = false
    const requestEpoch = selectionEpoch.current
    setRun(null); setEvents([]); setPosition(null); setPaused(false); setError('')
    async function poll() {
      if (document.hidden || root.current?.closest('[hidden]')) {
        timer = setTimeout(poll, 1000); return
      }
      try {
        const status = await api.firmwareRunStatus(name, selected)
        if (!active || requestEpoch !== selectionEpoch.current) return
        if (status.revision !== revision || status.id !== selected) throw new Error('Run does not match the selection or revision.')
        const trace = await api.firmwareTrace(name, selected, cursor)
        if (!active || requestEpoch !== selectionEpoch.current) return
        if (trace.next < cursor || (trace.more && trace.next === cursor)) throw new Error('Invalid trace cursor.')
        cursor = trace.next
        observed += trace.events.length
        setRun(status)
        setEvents(previous => [...previous, ...trace.events].sort((a, b) => a.at_ns - b.at_ns).slice(-EVENT_LIMIT))
        setConnection('Connected')
        if (failed) setError('')
        failed = false
        if (trace.more || ACTIVE.has(status.status)) timer = setTimeout(poll, trace.more ? 0 : 1000)
        if (observed > EVENT_LIMIT) setError('Trace display is limited to the most recent 10000 events.')
      } catch (failure) {
        if (!active || requestEpoch !== selectionEpoch.current) return
        failed = true
        setConnection('Disconnected'); setError(String(failure))
        timer = setTimeout(poll, 3000)
      }
    }
    void poll()
    return () => { active = false; if (timer) clearTimeout(timer) }
  }, [api, name, revision, selected, retry])

  const unavailable = firmwareUnavailableReason(capabilities)
  async function experiment() {
    if (!run || !current || !canWrite || busy || unavailable) return
    const requestEpoch = selectionEpoch.current
    setBusy(true); setError('')
    try {
      const created = await api.firmwareExperiment(name, { expected: revision, ref: run.ref, scenario_id: run.scenario.id, kind: 'experiment', source_run: run.id })
      if (requestEpoch !== selectionEpoch.current) return
      if (created.revision !== revision) throw new Error('Experiment belongs to a different revision.')
      setCapabilities(previous => previous ? { ...previous, runs: [created, ...previous.runs] } : previous)
      selectRun(created.id)
    } catch (failure) { if (requestEpoch === selectionEpoch.current) setError(String(failure)) } finally { if (requestEpoch === selectionEpoch.current) setBusy(false) }
  }

  const mcu = capabilities?.mcus.find(item => item.ref === run?.ref)
  const freePins = run ? injectablePins(run).map(String) : []
  async function inject(level: number) {
    if (!run || run.kind !== 'experiment' || run.status !== 'running' || !freePins.includes(pin) || !current || !canWrite || busy) return
    const requestEpoch = selectionEpoch.current
    setBusy(true); setError('')
    try { await api.firmwareInject(name, { expected: revision, run_id: run.id, gpio: Number(pin), level }); if (requestEpoch === selectionEpoch.current) setInjectionNotice(`GPIO ${pin} ${level ? 'high' : 'low'} queued.`) }
    catch (failure) { if (requestEpoch === selectionEpoch.current) setError(String(failure)) } finally { if (requestEpoch === selectionEpoch.current) setBusy(false) }
  }
  const lastTime = events.reduce((max, event) => Math.max(max, event.at_ns), 0)
  const shownTime = position ?? lastTime
  const endTime = Math.max(1, run?.scenario.end_ns ?? 0)
  const grouped = groupVisibleEvents(events, endTime)
  const channels = grouped.channels.sort((a, b) => a.gpio - b.gpio || a.kind.localeCompare(b.kind))
  const times = [...new Set(events.map(event => event.at_ns))].filter(time => time <= endTime)
  const movePlayhead = (time: number) => { setPaused(true); setPosition(time) }
  const previousTime = [...times].reverse().find(time => time < shownTime) ?? 0
  const nextTime = times.find(time => time > shownTime) ?? endTime
  const ms = (time: number) => `${Number((time / 1_000_000).toFixed(6))} ms`
  const statusTone = run?.status === 'pass' ? 'pass' : run?.status === 'fail' || run?.status === 'error' ? 'fail' : 'neutral'
  const statusLabel = run?.status === 'fail' ? 'Failed' : run?.status === 'error' ? 'Error' : run?.status
  const injectionReason = !canWrite ? 'Write access is required.' : !current ? 'Switch to the latest revision.' : run?.status !== 'running' ? 'The experiment must be running.' : !freePins.length ? 'No injectable pins are available.' : !freePins.includes(pin) ? 'Select an injectable pin.' : busy ? 'A request is in progress.' : ''
  const pausedPosition = () => { if (!paused) setPosition(lastTime); else setPosition(null); setPaused(!paused) }
  if (capabilities && !capabilities.mcus.length) return null
  return <section id="firmware-live" ref={root}>
    <h2 className="section-title">Firmware runs</h2>
    <p className="muted">Instruction emulation, not a physical measurement. Experiments never qualify manufacturing.</p>
    <p>{connection !== 'Connected' && <span className="badge" data-status="warning">{connection}</span>}{capabilities && <> Origin: {capabilities.origin}</>}</p>
    {error && <div role="alert" className="banner" data-tone="error">{error} <button className="btn" type="button" onClick={() => setRetry(value => value + 1)}>Retry</button></div>}
    {!capabilities && !error && <p className="empty-state" data-inline>Loading firmware runs…</p>}
    {capabilities && <div id="firmware-run-selection">
      <label>Run <select className="field-quiet" value={selected} onChange={event => selectRun(event.target.value)}><option value="">Select a run</option>{capabilities.runs.map(item => <option key={item.id} value={item.id}>{item.ref} {item.scenario.id} {item.kind} {item.status} {item.id.slice(0, 8)}</option>)}</select></label>
      {!capabilities.runs.length && <p className="empty-state" data-inline>No firmware runs for this revision.</p>}
    </div>}
    {selected && !run && <p className="empty-state" data-inline>Loading selected run…</p>}
    {run && <div id="firmware-run-detail">
      <p><span className="badge" data-status={statusTone}>{statusLabel}</span> {run.ref} {run.kind} from {run.origin}{run.kind === 'experiment' && ' — ineligible for qualification'}</p>
      <div id="firmware-run-toolbar" className="toolbar"><button className="btn" type="button" onClick={pausedPosition}>{paused ? 'Resume view' : 'Pause view'}</button><span className="muted">View only; execution continues.</span><button className="btn" type="button" disabled={!canWrite || !current || busy || !!unavailable} aria-describedby={unavailable ? 'firmware-unavailable' : undefined} onClick={() => void experiment()}>Start experiment from this run</button></div>{unavailable && <p id="firmware-unavailable" className="muted">{unavailable}</p>}
      <div id="firmware-playhead-toolbar" className="toolbar"><button className="btn" type="button" onClick={() => movePlayhead(previousTime)}>Previous event</button><label>Replay time <input type="range" min="0" max={endTime} value={Math.min(shownTime, endTime)} onChange={event => movePlayhead(Number(event.target.value))} /> {ms(shownTime)} / {ms(endTime)}</label><button className="btn" type="button" onClick={() => movePlayhead(nextTime)}>Next event</button></div>
      <section id="firmware-gpio-lanes"><h3>GPIO events at emulator time</h3>{channels.length ? <><p className="muted">0–{ms(endTime)}. High, Z, X and low are shown top to bottom. Steps connect observations only; the vertical marker is the playhead.</p>{channels.map(channel => {
        const visible = channel.events.filter(event => event.at_ns <= shownTime)
        const label = channel.kind === 'input' ? 'Scripted input' : channel.kind === 'feedback' ? 'Simulated contact feedback' : channel.kind === 'gpio' ? 'Output' : channel.kind
        const last = visible.at(-1)
        const lastY = last?.level === 1 ? 4 : last?.level === 0 ? 28 : last?.level === 'Z' ? 12 : 20
        return <div className="record-row" data-firmware-gpio={`${channel.gpio}-${channel.kind}`} key={`${channel.gpio}-${channel.kind}`}><strong>GPIO {channel.gpio} {mcu?.pins[String(channel.gpio)]} {label}</strong><svg viewBox="0 0 1000 32" width="100%" height="32" role="img" aria-label={`GPIO ${channel.gpio} ${label}, 0 to ${ms(endTime)}`} preserveAspectRatio="none"><path d={waveformPath(visible, endTime)} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" strokeDasharray={channel.kind === 'feedback' ? '5 3' : channel.kind === 'input' ? '2 3' : undefined} />{last && <circle cx={1000 * last.at_ns / endTime} cy={lastY} r="3" fill="currentColor" />}<line x1={1000 * Math.min(shownTime, endTime) / endTime} x2={1000 * Math.min(shownTime, endTime) / endTime} y1="0" y2="32" stroke="currentColor" strokeWidth="1" vectorEffect="non-scaling-stroke" /></svg></div>
      })}</> : <p className="empty-state" data-inline>No GPIO observations at this time.</p>}</section>
      <section id="firmware-uart"><h3>UART and resets</h3>{grouped.messages.filter(event => event.at_ns <= shownTime).slice(-30).map((event, index) => <div key={`${event.at_ns}-${index}`}>{ms(event.at_ns)} {event.kind}: {event.detail}</div>)}</section>
      <section id="firmware-checks"><h3>Checks</h3>{run.checks.length ? run.checks.map((check, index) => <div className="record-row" data-firmware-check={check.detail} key={`${check.detail}-${index}`}><span className="badge" data-status={check.status === 'pass' ? 'pass' : check.status === 'fail' || check.status === 'error' ? 'fail' : 'warning'}>{check.status === 'fail' ? 'Failed' : check.status === 'error' ? 'Error' : check.status}</span> {check.detail}</div>) : <p>No checks reported.</p>}</section>
      {run.kind === 'experiment' && <section id="firmware-injection"><h3>Experiment input</h3><label>Injectable GPIO <select className="field-quiet" value={pin} onChange={event => setPin(event.target.value)}><option value="">Select pin</option>{freePins.map(value => <option key={value} value={value}>{value} {mcu?.pins[value]}</option>)}</select></label><div id="firmware-injection-toolbar" className="toolbar"><button className="btn" type="button" disabled={!!injectionReason} onClick={() => void inject(1)}>Inject high</button><button className="btn" type="button" disabled={!!injectionReason} onClick={() => void inject(0)}>Inject low</button></div>{injectionReason && <p className="muted">{injectionReason}</p>}<p aria-live="polite">{injectionNotice}</p></section>}
    </div>}
  </section>
}
