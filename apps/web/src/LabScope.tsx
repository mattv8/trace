import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { createPortal } from 'react-dom'
import { createFieldClock } from './fieldClock'
import type { LabReport } from './lab'
import type { FieldChannel } from './fieldApi'
import { channelOf, differenceOf, differences, firstOfEachUnit, freeNumber, groupLanes, initialSetup, isSameSignal, shownSignals, toggleOther, toggleUnnumbered, tracesOfOtherUnits, withoutBrokenDifferences, type ScopeSetup } from './labChannels'
import { ascendingRecord, groupTraces, initialTraceNames, nearestIndex, partWith, perDivision, quantity, scopeUnits, shortestSpan, shownPart, type Shown, type Trigger } from './labScope'
import { ScopeChannels } from './LabScopeChannels.tsx'
import { ScopeChart, type ScopeLimit, type ScopeView } from './LabScopeChart.tsx'
import { TimeBase, TRIGGER_PLACES, TriggerControl } from './LabScopeControls.tsx'
import { clockInUnit, isFieldOf, useFieldRecords } from './LabScopeField'
import { ScopeMeasurements, ScopeReadout } from './LabScopeReadout.tsx'
import { ScopeSpectrum } from './LabScopeSpectrum.tsx'
import type { ScopeWindow, Series } from './scopeMath'
import { channelFor, MOST_FIRST_CHANNELS, type FieldView } from './useFieldView'
import { ResizeHandle } from './ResizeHandle'
import { labEventsBounds, labEventsStackBounds } from './panelSizes'
import { useResizablePane } from './useResizablePane'
import './LabScope.css'

const LEAST_WIDTH = 240
const FIRST_WIDTH = 800
const NO_CHANNELS: FieldChannel[] = []
const NO_LIMITS: ScopeLimit[] = []

/** What belongs to one report and starts anew with the next. `besidePads` are its traces shown beside those of pads, null until the person chooses. */
type Bench = { report: LabReport; general: boolean; setup: ScopeSetup; shown: Shown; trigger: Trigger | null; isPinned: boolean; cursorB: number | null; besidePads: string[] | null }

function readReport(report: LabReport) {
  const { groups, omitted } = groupTraces(report.x, report.traces)
  const isValid = report.x.length > 0 && report.x.every(Number.isFinite)
  const traces = groups.flatMap(group => group.traces)
  const record = isValid ? ascendingRecord(report.x, traces) : { x: [], traces }
  const whole: ScopeWindow = isValid ? [record.x[0], record.x[record.x.length - 1]] : [0, 0]
  return { ...record, omitted, whole }
}

type LabScopeProps = {
  report: LabReport
  /** The board beside the scope: one moment, one set of channels, one visible part. */
  field?: FieldView
  general?: boolean
  /** Where the events go when they do not stand beside the scope. */
  eventsHost?: HTMLElement | null
}

export function LabScope({ report, field, general = false, eventsHost }: LabScopeProps) {
  const { axis, events } = report
  const units = useMemo(() => scopeUnits(axis, general), [axis, general])
  const { x, traces, omitted, whole } = useMemo(() => readReport(report), [report])
  const firstNames = () => {
    const names = initialTraceNames(traces, report.featured, general)
    return field ? firstOfEachUnit(traces, names, MOST_FIRST_CHANNELS) : names
  }
  const fresh = (): Bench => ({ report, general, setup: initialSetup(traces, firstNames()), shown: null, trigger: null, isPinned: !!field, cursorB: null, besidePads: null })
  const [stored, setBench] = useState(fresh)
  const isCurrent = stored.report === report && stored.general === general
  const bench = isCurrent ? stored : fresh()
  if (!isCurrent) setBench(bench)
  const { trigger, isPinned, cursorB } = bench
  const change = useCallback((next: Partial<Bench>) => setBench(current => ({ ...current, ...next })), [])

  const perUnit = axis === 'ms' ? 1000 : 1
  const linked = field && isFieldOf(field, report, whole, perUnit) ? field : undefined
  const pads = linked?.traces.length ? linked : undefined
  const canSubtract = useCallback(({ trace }: FieldChannel) => axis !== 'Hz' || !!pads?.traces.some(item => item.id === trace && item.complex), [axis, pads?.traces])
  const padChannels = useMemo(() => pads ? withoutBrokenDifferences(pads.channels, canSubtract) : NO_CHANNELS, [pads?.channels, !pads, canSubtract])
  const records = useFieldRecords(pads, padChannels, perUnit)
  const { settings } = bench.setup
  const besidePads = useMemo(() => bench.besidePads ?? tracesOfOtherUnits(bench.setup.channels, padChannels), [bench.besidePads, bench.setup.channels, padChannels])
  const setup = useMemo((): ScopeSetup => pads ? { channels: padChannels, settings, others: besidePads } : bench.setup, [!pads, padChannels, settings, besidePads, bench.setup])
  function onSetup(next: ScopeSetup) {
    if (!pads) return change({ setup: next })
    if (next.channels !== setup.channels) pads.setChannels(next.channels)
    change({ setup: { ...bench.setup, settings: next.settings }, besidePads: next.others })
  }

  const [ownClock] = useState(() => {
    const own = createFieldClock()
    own.reset(whole[0])
    return own
  })
  useEffect(() => ownClock.reset(whole[0]), [ownClock, whole])
  const sharedClock = linked?.clock
  const clock = useMemo(() => sharedClock ? clockInUnit(sharedClock, perUnit) : ownClock, [sharedClock, ownClock, perUnit])

  const [mode, setMode] = useState<'time' | 'spectrum'>('time')
  const [isMeasuring, setMeasuring] = useState(false)
  const [triggerPlace, setTriggerPlace] = useState(TRIGGER_PLACES[0])
  const scope = useRef<HTMLElement>(null)
  // A bench shows its events below, and has the divider to them itself.
  const hasEvents = events.length > 0 && eventsHost === undefined
  const gridRef = useRef<HTMLDivElement>(null)
  const eventsSplit = useResizablePane({
    id: 'lab-events-resize', unit: 'pixels', invert: true, enabled: hasEvents, containerRef: gridRef,
    measureBounds: () => labEventsBounds({ containerWidth: gridRef.current?.clientWidth ?? 0 }),
  })
  const eventsStackSplit = useResizablePane({
    id: 'lab-events-stack-resize', unit: 'pixels', invert: true, enabled: hasEvents, containerRef: gridRef,
    measureCurrent: () => gridRef.current?.querySelector('#lab-events')?.getBoundingClientRect().height ?? 0,
    measureBounds: () => labEventsStackBounds({ containerWidth: gridRef.current?.clientWidth ?? 0, viewportWidth: window.innerWidth }),
  })
  const [width, setWidth] = useState(FIRST_WIDTH)
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(LEAST_WIDTH, entry.contentRect.width)))
    observer.observe(scope.current!)
    return () => observer.disconnect()
  }, [])

  const reportNames = useMemo(() => new Map(pads?.traces.map(trace => [trace.id, trace.report_name])), [pads?.traces])
  const recordOf = useMemo(() => pads && ((id: string) => {
    const state = records.stateOf(id)
    if (state.status === 'ready') return state.record
    const coarse = traces.find(trace => trace.name === reportNames.get(id))
    return coarse ? { x, values: coarse.values } : null
  }), [!pads, records, reportNames, traces, x])
  const signals = useMemo(() => shownSignals(setup, { x, traces, axis, recordOf }), [setup, x, traces, axis, recordOf])
  const waiting = useMemo(() => !pads ? NO_CHANNELS : setup.channels.filter(({ shown, trace, number }) =>
    shown && !differenceOf(trace) && records.stateOf(trace).status === 'pending' && !signals.some(signal => signal.number === number)), [!pads, setup, records, signals])
  const lanes = useMemo(() => groupLanes(signals, waiting.map(channel => channel.unit)), [signals, waiting])
  // The keys step through the simulator's own samples once a full record is here.
  const samples = useMemo(() => signals.reduce((most, signal) => signal.x.length > most.length ? signal.x : most, x as Series), [signals, x])
  const shortest = useMemo(() => shortestSpan(samples), [samples])
  const limits = useMemo(() => pads?.moments.map(({ trace, limit }) => ({ trace, value: limit })) ?? NO_LIMITS, [pads?.moments])

  const sharedWindow = linked?.window
  const shown = useMemo((): Shown => {
    if (!linked) return bench.shown
    return sharedWindow ? [sharedWindow[0] * perUnit, sharedWindow[1] * perUnit] : null
  }, [!linked, bench.shown, sharedWindow, perUnit])
  const view = useMemo((): ScopeView => ({ window: shown ?? whole, whole, shortest, isZoomed: shown !== null }), [shown, whole, shortest])
  // Several moves may come before the next render, so each starts from the last one.
  const latest = useRef(shown)
  latest.current = shown
  const setSharedWindow = linked?.setWindow
  const onView = useCallback((next: (window: ScopeWindow) => Shown) => {
    const part = next(latest.current ?? whole)
    latest.current = part
    if (setSharedWindow) setSharedWindow(part && [part[0] / perUnit, part[1] / perUnit])
    else change({ shown: part })
  }, [whole, setSharedWindow, perUnit, change])
  // Whoever moves the cursor out of a zoomed chart takes the chart along: a key, a place, the slider.
  useEffect(() => clock.subscribe(() => {
    const { value, playing } = clock.get()
    const window = latest.current
    if (!playing && window && value >= whole[0] && value <= whole[1] && (value < window[0] || value > window[1])) onView(current => partWith(value, current, whole))
  }), [clock, onView, whole])
  // Measurements and spectra of long records may follow a fast zoom a little later.
  const measured = useDeferredValue(view.window)

  const eventAt = (timeMs: number) => axis === 's' ? timeMs / 1000 : timeMs
  const eventsOnAxis = axis === 'ms' || (general && axis === 's')
  const placed = eventsOnAxis ? events.filter(event => Number.isFinite(event.time_ms)).map(event => ({ at: eventAt(event.time_ms), event })) : []

  function goTo(at: number) {
    clock.set(at)
    change({ isPinned: true })
  }
  function place(at: number, part: number) {
    onView(([from, to]) => shownPart(at - part * (to - from), to - from, whole))
  }
  function toggleCursorB() {
    if (cursorB !== null) return change({ cursorB: null })
    const at = clock.get().value
    const distance = 2 * perDivision(view.window)
    change({ isPinned: true, cursorB: samples[nearestIndex(samples, at + distance <= view.window[1] ? at + distance : at - distance)] })
  }

  const offersFor = (number: FieldChannel['number']) => [
    ...(pads ? pads.traces.map(trace => channelFor(number, trace.id, pads.traces, [])) : traces.map(trace => channelOf(trace, number))),
    ...differences(setup.channels, number, canSubtract),
  ]
  const reported = new Set(reportNames.values())
  const isShownByPad = useMemo(() => {
    const currents = pads ? padChannels.flatMap(({ trace }) => trace.startsWith('i:') ? [records.stateOf(trace)] : []) : []
    return new Set(traces.filter(trace => trace.unit === 'A' && currents.some(state => state.status === 'ready' && isSameSignal({ x, values: trace.values }, state.record))).map(trace => trace.name))
  }, [!pads, padChannels, records, traces, x])
  const others = traces.filter(trace => pads ? !reported.has(trace.name) && (!isShownByPad.has(trace.name) || besidePads.includes(trace.name)) : !setup.channels.some(channel => channel.trace === trace.name))
  const stateOf = ({ trace }: FieldChannel) => pads && !differenceOf(trace) ? records.stateOf(trace).status : 'ready'

  const isTable = general && x.length === 1
  const hasChart = x.length > 0 && !isTable
  const hasTimeControls = hasChart && units.isTime && whole[1] > whole[0]
  const isSpectrum = hasTimeControls && mode === 'spectrum'
  const eventList = events.length > 0 && <section id="lab-events" className="panel" aria-label="Events">
    <h2 className="section-title">Events</h2>
    <ul id="lab-event-list">
      {events.map((event, index) => <li key={index} data-event-time={event.time_ms}>
        <button className="list-row" type="button" disabled={!x.length || !eventsOnAxis || !Number.isFinite(event.time_ms)}
          onClick={() => {
            const at = x[nearestIndex(x, eventAt(event.time_ms))]
            goTo(at)
            scope.current?.querySelector('svg[role="group"]')?.scrollIntoView({ block: 'center' })
          }}>
          {event.time_ms.toFixed(1)} ms: {event.message}
        </button>
      </li>)}
    </ul>
  </section>

  return <div id="lab-scope-grid" className="lab-scope-grid" ref={gridRef}
    data-with-events={hasEvents || undefined}
    data-resizable={eventsSplit.active || undefined}
    data-stack-resizable={eventsStackSplit.active || undefined}
    data-stack-resized={eventsStackSplit.hasCustomSize || undefined}
    style={eventsSplit.hasCustomSize || eventsStackSplit.hasCustomSize ? {
      ...(eventsSplit.hasCustomSize && { '--lab-events-size': `${eventsSplit.value}px` }),
      ...(eventsStackSplit.hasCustomSize && { '--lab-events-stack-height': `${eventsStackSplit.value}px` }),
    } as CSSProperties : undefined}>
    <section id="lab-scope" className="panel" ref={scope} aria-label="Waveform scope">
      <div id="lab-scope-header" className="lab-scope-header">
        <h2 className="section-title">Scope</h2>
        {hasTimeControls && <>
          <TimeBase view={view} units={units} clock={clock} onView={onView} />
          {!isSpectrum && <button id="lab-cursor-b" type="button" className="btn lab-scope-toggle" data-variant="secondary" aria-pressed={cursorB !== null} onClick={toggleCursorB}>Cursor B</button>}
          <div className="lab-scope-actions">
            <TriggerControl signals={signals} chosen={trigger} place={triggerPlace} units={units} clock={clock} whole={whole}
              onTrigger={next => change({ trigger: next })}
              onPlace={next => { setTriggerPlace(next); place(clock.get().value, next) }}
              onMatch={at => { goTo(at); place(at, triggerPlace) }} />
            <button id="lab-measure" type="button" className="btn lab-scope-toggle" data-variant="secondary" aria-pressed={isMeasuring} onClick={() => setMeasuring(!isMeasuring)}>Measure</button>
            <button id="lab-spectrum" type="button" className="btn lab-scope-toggle" data-variant="secondary" aria-pressed={isSpectrum} onClick={() => setMode(isSpectrum ? 'time' : 'spectrum')}>Spectrum</button>
          </div>
        </>}
      </div>
      {omitted.map((item, index) => <p className="muted" key={`${item.name}-${index}`}>Omitted {item.name}: {item.reason}.</p>)}
      {!x.length ? <p className="empty-state" data-inline>{report.x.length ? 'Invalid waveform axis.' : 'No waveform for this run.'}</p> : isTable ? <table id="lab-op-values" className="data-table">
        <thead><tr><th>Trace</th><th>Value</th></tr></thead>
        <tbody>{traces.map(trace => <tr key={trace.name} data-lab-trace={trace.name}><td>{trace.name}</td><td className="num">{quantity(trace.values[0], trace.unit, units)}</td></tr>)}</tbody>
      </table> : <>
        <ScopeChannels setup={setup} onSetup={onSetup} offersFor={offersFor} others={others} traces={traces} signals={signals} clock={clock} whole={whole} units={units}
          onOther={trace => onSetup(pads ? toggleUnnumbered(setup, trace.name) : toggleOther(setup, trace))}
          pads={linked ?? null} isBesideBoard={!!field} stateOf={stateOf} onRetry={records.retry} hint={pads && freeNumber(setup.channels) ? 'Click a pad on the board to add a channel' : ''} />
        {!lanes.length ? <p className="empty-state" data-inline>{setup.channels.some(channel => channel.shown) ? 'No samples to show.' : 'All traces hidden.'}</p> : <>
          {isSpectrum ? <ScopeSpectrum signals={signals} window={measured} width={width} units={units} />
            : <ScopeChart x={samples} lanes={lanes} limits={limits} followsMouse={!field} view={view} width={width} units={units} clock={clock} isPinned={isPinned} cursorB={cursorB} events={placed}
              onView={onView} onPin={next => change({ isPinned: next })} onCursorB={at => change({ cursorB: at })} />}
          {hasTimeControls && isMeasuring && <ScopeMeasurements signals={signals} window={measured} units={units} />}
          {!isSpectrum && <ScopeReadout signals={signals} clock={clock} cursorB={cursorB} view={view} units={units} waiting={waiting} hint={field ? 'Click or drag to move the cursor' : isPinned ? 'Cursor pinned, click to release' : 'Click to pin the cursor'} />}
        </>}
      </>}
    </section>
    {eventsSplit.active && <ResizeHandle id="lab-events-resize" controls="lab-events" direction="horizontal" ariaLabel="Resize scope and events" value={eventsSplit.value} defaultValue={eventsSplit.defaultValue} min={eventsSplit.min} max={eventsSplit.max} valueUnit="pixels" onResize={eventsSplit.onResize} onResizeTo={eventsSplit.onResizeTo} onResizeEnd={eventsSplit.onResizeEnd} onResizeCancel={eventsSplit.onResizeCancel} onResizeReset={eventsSplit.onResizeReset} stickyGrip />}
    {eventsStackSplit.active && <ResizeHandle id="lab-events-stack-resize" controls="lab-events" direction="vertical" ariaLabel="Resize scope and events" value={eventsStackSplit.value} defaultValue={eventsStackSplit.defaultValue} min={eventsStackSplit.min} max={eventsStackSplit.max} valueUnit="pixels" onResize={eventsStackSplit.onResize} onResizeTo={eventsStackSplit.onResizeTo} onResizeEnd={eventsStackSplit.onResizeEnd} onResizeCancel={eventsStackSplit.onResizeCancel} onResizeReset={eventsStackSplit.onResizeReset} />}
    {eventsHost ? createPortal(eventList, eventsHost) : eventList}
  </div>
}
