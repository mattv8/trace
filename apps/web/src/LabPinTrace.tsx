import { useEffect, useMemo, useRef, useState, type ReactNode, type Ref } from 'react'
import { ApiError } from './api'
import type { createApi } from './api'
import { MetaRow } from './MetaRow'
import { format } from './labScope'
import { INJECTED_BY_WORDS, PIN_LANE_HEIGHT, PIN_LEVEL, PIN_TOP, DRIVE_WORDS, PULL_WORDS, TIMED_BY_WORDS, auditSentence, driveRuns, pinChartHeight, pinIntervals, pinLaneTop, pinsLabel, resetKey, resetScopeWord, traceFailure, type DriveRun, type PinInterval } from './labPinTrace'
import { METHOD_COPY, NS_PER_MS, STEERED_WORD, milliseconds, shortHash, type EvidenceMethod, type PinTraceView } from './labFirmware'
import './LabScope.css'

// Plot margins and the minimum width match LabScope, so the two charts line up on the page.
const LEFT = 64
const RIGHT = 40
const MIN_WIDTH = 240

// Static legend: every pin is always drawn, so the legend is a key, not a set of toggles.
const LEGEND: { word: string; sample: ReactNode }[] = [
  { word: 'High', sample: <line x1="0" x2="22" y1="2" y2="2" strokeWidth="2" style={{ stroke: 'var(--scope-1)' }} /> },
  { word: 'Low', sample: <line x1="0" x2="22" y1="8" y2="8" strokeWidth="2" style={{ stroke: 'var(--scope-1)' }} /> },
  { word: 'High impedance', sample: <line x1="0" x2="22" y1="5" y2="5" strokeWidth="1" strokeDasharray="4 3" style={{ stroke: 'var(--scope-1)' }} /> },
  { word: 'Unknown', sample: <rect x="0" y="0" width="22" height="10" fill="url(#lab-pin-unknown)" /> },
  { word: 'Reset', sample: <line x1="11" x2="11" y1="0" y2="10" strokeWidth="1" strokeDasharray="2 2" style={{ stroke: 'var(--color-warning)' }} /> },
]

export type TraceState =
  | { status: 'loading' }
  | { status: 'missing' }
  | { status: 'unreadable'; message: string }
  | { status: 'error'; message: string }
  | { status: 'loaded'; trace: PinTraceView }

export type PinTracePanelProps = {
  state: TraceState
  sha256: string
  scenario: { id: string; title: string }
  method: EvidenceMethod
  steered: boolean
  width?: number
  titleRef?: Ref<HTMLHeadingElement>
  sectionRef?: Ref<HTMLElement>
  onRetry: () => void
  onClose: () => void
}

// What the panel shows in each state. It holds no state of its own, so every state can be rendered and tested.
export function PinTracePanel({ state, sha256, scenario, method, steered, width = 800, titleRef, sectionRef, onRetry, onClose }: PinTracePanelProps) {
  const loaded = state.status === 'loaded' ? state.trace : null
  return <section id="lab-pin-trace" ref={sectionRef} aria-labelledby="lab-pin-trace-title">
    <div className="toolbar" data-pin-trace-toolbar>
      <h3 id="lab-pin-trace-title" ref={titleRef} tabIndex={-1}>{`${METHOD_COPY[method].heading} pin trace, ${scenario.id} ${scenario.title}`}</h3>
      <button className="btn" data-variant="ghost" type="button" onClick={onClose}>Close pin trace</button>
    </div>
    <div className="toolbar muted">
      <MetaRow items={[...(loaded ? [`${format(loaded.duration_ns / NS_PER_MS)} ms of emulator time from power-on`] : []), `trace ${shortHash(sha256)}`]} />
      {steered && <span className="badge" data-status="warning" data-steered="true">{STEERED_WORD}</span>}
    </div>
    <p className="muted">Emulator time and modeled pin states. Not a capture from this board.</p>
    {state.status === 'loading' && <div className="empty-state" data-inline>Loading pin trace…</div>}
    {state.status === 'missing' && <div className="empty-state" data-inline>This pin trace file is no longer in the project. Run the command again to record it.</div>}
    {state.status === 'unreadable' && <div role="alert" className="banner" data-tone="error">Couldn't load the pin trace. {state.message}</div>}
    {state.status === 'error' && <div role="alert" className="banner" data-tone="error">Couldn't load the pin trace. {state.message} <button className="btn" data-variant="ghost" type="button" onClick={onRetry}>Retry</button></div>}
    {loaded && <LoadedTrace trace={loaded} width={width} />}
  </section>
}

function LoadedTrace({ trace, width }: { trace: PinTraceView; width: number }) {
  const intervals = useMemo(() => pinIntervals(trace), [trace])
  return <>
    <div id="lab-pin-legend" className="toolbar">{LEGEND.map((item) => <span key={item.word}><svg aria-hidden="true" width="22" height="10">{item.sample}</svg>{item.word}</span>)}</div>
    <PinChart trace={trace} intervals={intervals} width={width} />
    <p id="lab-pin-audits">{trace.pins.map((gpio) => <span key={gpio} className="lab-pin-audit" data-pin={gpio}>{auditSentence(gpio, trace)}</span>)}</p>
    {trace.resets.length > 0 && <div id="lab-pin-resets">
      <h4 className="lab-evidence-subtitle">Resets</h4>
      <div className="lab-evidence-table"><table id="lab-pin-resets-table" className="data-table">
        <thead><tr><th>Time (ms)</th><th>Scope</th><th>Cause</th><th>Injected by</th></tr></thead>
        <tbody>{trace.resets.map((reset) => <tr key={resetKey(reset)} data-reset-time={reset.t_ns}>
          <td className="num">{milliseconds(reset.t_ns)}</td><td>{resetScopeWord(reset.scope)}</td><td>{reset.cause}</td><td>{INJECTED_BY_WORDS[reset.injected_by]}</td>
        </tr>)}</tbody>
      </table></div>
    </div>}
    <div id="lab-pin-intervals">
      <h4 className="lab-evidence-subtitle">Intervals</h4>
      <div className="lab-evidence-table"><table id="lab-pin-intervals-table" className="data-table">
        <caption className="muted">Every state of each pin, from power-on to the end of the run.</caption>
        <thead><tr><th>Pin</th><th>From (ms)</th><th>To (ms)</th><th>Duration (ms)</th><th>Drive</th><th>Pull</th><th>Source</th><th>Timed by</th></tr></thead>
        <tbody>{intervals.map((interval) => <IntervalRow key={`${interval.gpio}:${interval.startNs}`} interval={interval} />)}</tbody>
      </table></div>
    </div>
    {trace.limitations.length > 0 && <ul id="lab-pin-limitations" className="lab-pin-limitations">{trace.limitations.map((item) => <li key={item}>{item}</li>)}</ul>}
  </>
}

// The panel owns the fetch. A reopened trace moves focus again (openCount changes), and focus never goes
// to a hidden control: the heading takes focus, and on a phone the section scrolls to the top of the view.
export function LabPinTrace({ api, projectName, revision, onError, sha256, scenario, method, steered, openCount, onClose }: {
  api: ReturnType<typeof createApi>
  projectName: string
  revision?: string
  onError: (error: unknown) => void
  sha256: string
  scenario: { id: string; title: string }
  method: EvidenceMethod
  steered: boolean
  openCount: number
  onClose: () => void
}) {
  const [state, setState] = useState<TraceState>({ status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  const [width, setWidth] = useState(800)
  const section = useRef<HTMLElement>(null)
  const title = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    title.current?.focus({ preventScroll: true })
    const phone = window.matchMedia('(max-width: 719px)').matches
    section.current?.scrollIntoView({ block: phone ? 'start' : 'nearest' })
  }, [openCount])

  useEffect(() => {
    const element = section.current
    if (!element) return
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(MIN_WIDTH, entry.contentRect.width)))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    let active = true
    setState({ status: 'loading' })
    api.labPinTrace(projectName, sha256, revision).then((trace) => {
      if (!active) return
      if (trace.sha256 !== sha256) throw new Error('Pin trace returned for a different file.')
      setState({ status: 'loaded', trace })
    }).catch((error: unknown) => {
      if (!active) return
      if (error instanceof ApiError && error.status === 401) onError(error)
      else setState(traceFailure(error))
    })
    return () => { active = false }
  }, [api, projectName, revision, sha256, onError, attempt])

  return <PinTracePanel state={state} sha256={sha256} scenario={scenario} method={method} steered={steered} width={width}
    titleRef={title} sectionRef={section} onRetry={() => setAttempt((value) => value + 1)} onClose={onClose} />
}

function IntervalRow({ interval }: { interval: PinInterval }) {
  return <tr data-pin={interval.gpio} data-t-ns={interval.startNs}>
    <td className="mono">GPIO{interval.gpio}</td>
    <td className="num">{milliseconds(interval.startNs)}</td>
    <td className="num">{milliseconds(interval.endNs)}</td>
    <td className="num">{milliseconds(interval.endNs - interval.startNs)}</td>
    <td>{DRIVE_WORDS[interval.drive]}</td>
    <td>{PULL_WORDS[interval.pull]}</td>
    <td>{interval.source ?? 'Initial'}</td>
    <td>{interval.timedBy ? TIMED_BY_WORDS[interval.timedBy] : <><span aria-hidden="true">—</span><span className="sr-only">not applicable</span></>}</td>
  </tr>
}

function PinChart({ trace, intervals, width }: { trace: PinTraceView; intervals: PinInterval[]; width: number }) {
  const plotWidth = width - LEFT - RIGHT
  const durationNs = trace.duration_ns
  const xAt = (ns: number) => LEFT + (durationNs > 0 ? ns / durationNs : 0) * plotWidth
  const tickCount = width < 460 ? 3 : 5
  // A zero-length trace has no axis to label: every tick would be 0 ms with the same key.
  const ticks = durationNs > 0 ? Array.from({ length: tickCount }, (_, index) => durationNs * index / (tickCount - 1)) : []
  const height = pinChartHeight(trace.pins.length)
  const bottom = trace.pins.length ? pinLaneTop(trace.pins.length - 1) + PIN_LANE_HEIGHT : PIN_TOP
  const resetCount = trace.resets.length
  const description = `Pin timeline for ${pinsLabel(trace.pins)} over ${format(durationNs / NS_PER_MS)} ms, ${resetCount} ${resetCount === 1 ? 'reset' : 'resets'}. The intervals table below lists every state.`
  return <svg id="lab-pin-chart" className="lab-scope-chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label={description}>
    <defs>
      <pattern id="lab-pin-unknown" patternUnits="userSpaceOnUse" width="6" height="6" patternTransform="rotate(45)">
        <line x1="0" y1="0" x2="0" y2="6" strokeWidth="1" style={{ stroke: 'var(--color-text-secondary)' }} />
      </pattern>
    </defs>
    {trace.pins.map((gpio, lane) => <PinLane key={gpio} gpio={gpio} top={pinLaneTop(lane)} runs={driveRuns(intervals, gpio)} xAt={xAt} plotWidth={plotWidth} />)}
    {trace.resets.map((reset) => <g key={resetKey(reset)}>
      <line x1={xAt(reset.t_ns)} x2={xAt(reset.t_ns)} y1={PIN_TOP} y2={bottom} strokeWidth="1" strokeDasharray="2 2" style={{ stroke: 'var(--color-warning)' }} />
      <text x={xAt(reset.t_ns)} y={PIN_TOP - 6} textAnchor="middle">R</text>
      <title>{`Reset at ${format(reset.t_ns / NS_PER_MS)} ms, ${resetScopeWord(reset.scope)}, ${reset.cause}, injected by ${INJECTED_BY_WORDS[reset.injected_by]}`}</title>
    </g>)}
    {ticks.map((value) => <text key={value} x={xAt(value)} y={height - 8} textAnchor="middle">
      {format(value / NS_PER_MS)}{value === durationNs ? ' ms' : ''}
    </text>)}
  </svg>
}

function PinLane({ gpio, top, runs, xAt, plotWidth }: { gpio: number; top: number; runs: DriveRun[]; xAt: (ns: number) => number; plotWidth: number }) {
  const segments = runs.map((run) => {
    const x1 = xAt(run.startNs)
    return { ...run, x1, x2: Math.max(xAt(run.endNs), x1 + 1) }
  })
  const joins: ReactNode[] = []
  segments.slice(1).forEach((segment, index) => {
    const previous = segments[index]
    const pair = [previous.drive, segment.drive].sort().join(' ')
    if (pair === 'high low') {
      joins.push(<line key={segment.startNs} x1={segment.x1} x2={segment.x1} y1={top + PIN_LEVEL[previous.drive as 'high' | 'low']} y2={top + PIN_LEVEL[segment.drive as 'high' | 'low']} strokeWidth="2" style={{ stroke: 'var(--scope-1)' }} />)
    }
  })
  return <g data-pin-lane={gpio}>
    <text x={LEFT - 8} y={top + 22} textAnchor="end">GPIO{gpio}</text>
    <rect x={LEFT} y={top} width={plotWidth} height={PIN_LANE_HEIGHT} className="lab-scope-lane" />
    {segments.map((segment) => segment.drive === 'unknown'
      ? <rect key={segment.startNs} x={segment.x1} y={top + 4} width={segment.x2 - segment.x1} height="28" fill="url(#lab-pin-unknown)" data-drive="unknown" />
      : <line key={segment.startNs} x1={segment.x1} x2={segment.x2} y1={top + PIN_LEVEL[segment.drive]} y2={top + PIN_LEVEL[segment.drive]}
        data-drive={segment.drive} strokeWidth={segment.drive === 'hiz' ? 1 : 2} strokeDasharray={segment.drive === 'hiz' ? '4 3' : undefined}
        style={{ stroke: 'var(--scope-1)' }} />)}
    {joins}
  </g>
}
