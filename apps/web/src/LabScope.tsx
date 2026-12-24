import { Fragment, useEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type MouseEvent, type PointerEvent } from 'react'
import type { LabReport } from './lab'
import { format, formatSi, groupTraces, initialTraceNames, nearestIndex, SI_UNITS, tracePoints } from './labScope'
import { ResizeHandle } from './ResizeHandle'
import { labEventsBounds, labEventsStackBounds } from './panelSizes'
import { useResizablePane } from './useResizablePane'
import './LabScope.css'

const TRACE_COLORS = ['var(--scope-1)', 'var(--scope-2)', 'var(--scope-3)', 'var(--scope-4)']
const LEFT = 72
const RIGHT = 40
const LANE_HEIGHT = 160
const snapZero = (value: number, span: number) => Math.abs(value) < (span || 1) * 1e-6 ? 0 : value

export function LabScope({ report, general = false }: { report: LabReport; general?: boolean }) {
  const { x, traces, axis, events } = report
  const si = general && axis !== 'ms'
  const eventsOnAxis = axis === 'ms' || (general && axis === 's')
  const eventX = (timeMs: number) => axis === 's' ? timeMs / 1000 : timeMs
  const display = (value: number, unit: string) => si && SI_UNITS.includes(unit) ? formatSi(value, unit) : `${format(value)} ${unit}`
  const { groups, omitted } = useMemo(() => groupTraces(x, traces), [x, traces])
  const validTraces = useMemo(() => groups.flatMap(group => group.traces), [groups])
  const [visible, setVisible] = useState(() => initialTraceNames(validTraces, report.featured, general))
  const [cursor, setCursor] = useState(0)
  const [pinned, setPinned] = useState(false)
  const scope = useRef<HTMLElement>(null)
  const gridRef = useRef<HTMLDivElement>(null)
  const eventsSplit = useResizablePane({
    id: 'lab-events-resize', unit: 'pixels', invert: true, enabled: true, containerRef: gridRef,
    measureBounds: () => labEventsBounds({ containerWidth: gridRef.current?.clientWidth ?? 0 }),
  })
  const eventsStackSplit = useResizablePane({
    id: 'lab-events-stack-resize', unit: 'pixels', invert: true, enabled: true, containerRef: gridRef,
    measureCurrent: () => gridRef.current?.querySelector('#lab-events')?.getBoundingClientRect().height ?? 0,
    measureBounds: () => labEventsStackBounds({ containerWidth: gridRef.current?.clientWidth ?? 0, viewportWidth: window.innerWidth }),
  })
  const [width, setWidth] = useState(800)
  const plotWidth = width - LEFT - RIGHT
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(240, entry.contentRect.width)))
    observer.observe(scope.current!)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    setVisible(initialTraceNames(validTraces, report.featured, general))
    setCursor(0)
    setPinned(false)
  }, [report, validTraces, general])

  const validAxis = x.length > 0 && x.every(Number.isFinite)
  const safeCursor = Math.min(cursor, Math.max(0, x.length - 1))
  const xMin = validAxis ? Math.min(...x) : 0
  const xMax = validAxis ? Math.max(...x) : 0
  const xPosition = (value: number) => LEFT + (xMax === xMin ? 0.5 : (value - xMin) / (xMax - xMin)) * plotWidth
  const ticks = xMax === xMin ? [xMin] : Array.from({ length: width < 460 ? 3 : 5 },
    (_, index) => xMin + (xMax - xMin) * index / (width < 460 ? 2 : 4))
  const visibleGroups = groups.map(group => ({
    ...group, traces: group.traces.filter(trace => visible.includes(trace.name)),
  })).filter(group => group.traces.length > 0)
  const chartHeight = visibleGroups.length * LANE_HEIGHT + 35

  function movePointer(event: PointerEvent<SVGSVGElement> | MouseEvent<SVGSVGElement>) {
    if (!validAxis) return
    const bounds = event.currentTarget.getBoundingClientRect()
    if (!bounds.width) return
    const chartX = (event.clientX - bounds.left) / bounds.width * width
    const fraction = Math.max(0, Math.min(1, (chartX - LEFT) / plotWidth))
    setCursor(nearestIndex(x, xMin + fraction * (xMax - xMin)))
  }

  function onKeyDown(event: KeyboardEvent<SVGSVGElement>) {
    let next = safeCursor
    const step = event.shiftKey ? Math.max(1, Math.round((x.length - 1) * 0.1)) : 1
    if (event.key === 'ArrowLeft') next -= step
    else if (event.key === 'ArrowRight') next += step
    else if (event.key === 'Home') next = 0
    else if (event.key === 'End') next = x.length - 1
    else return
    event.preventDefault()
    setCursor(Math.max(0, Math.min(x.length - 1, next)))
    setPinned(true)
  }

  function traceStyle(name: string) {
    const index = validTraces.findIndex(trace => trace.name === name)
    return { color: TRACE_COLORS[index % TRACE_COLORS.length], dash: index >= TRACE_COLORS.length ? `${4 + Math.floor(index / TRACE_COLORS.length) * 2} 4` : undefined }
  }

  return <div id="lab-scope-grid" className="lab-scope-grid" ref={gridRef}
    data-resizable={eventsSplit.active || undefined}
    data-stack-resizable={eventsStackSplit.active || undefined}
    data-stack-resized={eventsStackSplit.hasCustomSize || undefined}
    style={eventsSplit.hasCustomSize || eventsStackSplit.hasCustomSize ? {
      ...(eventsSplit.hasCustomSize && { '--lab-events-size': `${eventsSplit.value}px` }),
      ...(eventsStackSplit.hasCustomSize && { '--lab-events-stack-height': `${eventsStackSplit.value}px` }),
    } as CSSProperties : undefined}>
    <section id="lab-scope" className="panel" ref={scope} aria-label="Waveform scope">
      <h2 className="section-title">Scope</h2>
      <div className="toolbar muted"><span>{visible.length} of {validTraces.length} traces</span><span>{pinned ? 'Cursor pinned' : 'Click to pin the cursor'}</span>{pinned && <span>click to release</span>}<span>← → to step</span></div>
      {omitted.map((item, index) => <p className="muted" key={`${item.name}-${index}`}>Omitted {item.name}: {item.reason}.</p>)}
      {!validAxis ? <p className="empty-state" data-inline>{x.length ? 'Invalid waveform axis.' : 'No waveform for this run.'}</p> : general && x.length === 1 ? <table id="lab-op-values" className="data-table">
        <thead><tr><th>Trace</th><th>Value</th></tr></thead>
        <tbody>{validTraces.map(trace => <tr key={trace.name} data-lab-trace={trace.name}><td>{trace.name}</td><td className="num">{display(trace.values[0], trace.unit)}</td></tr>)}</tbody>
      </table> : <>
        <div id="lab-legend" className="toolbar" aria-label="Trace visibility">
          {validTraces.map(trace => {
            const style = traceStyle(trace.name)
            const selected = visible.includes(trace.name)
            return <button className="btn lab-legend-button" data-variant="secondary" key={trace.name} type="button" aria-pressed={selected}
              onClick={() => setVisible(selected ? visible.filter(name => name !== trace.name) : [...visible, trace.name])}>
              <svg aria-hidden="true" width="22" height="10"><line x1="0" x2="22" y1="5" y2="5" style={{ stroke: style.color }} strokeWidth="2" strokeDasharray={style.dash} /></svg>
              {trace.name}
            </button>
          })}
        </div>
        {visibleGroups.length === 0 ? <p className="empty-state" data-inline>All traces hidden.</p> : <>
          <svg id="lab-waveforms" className="lab-scope-chart" viewBox={`0 0 ${width} ${chartHeight}`}
            role="group" tabIndex={0}
            aria-label={`Scope, ${visible.length} traces, cursor at ${display(x[safeCursor], axis)}`}
            onKeyDown={onKeyDown} onPointerMove={event => { if (!pinned || event.pointerType === 'touch') movePointer(event) }}
            onClick={event => { movePointer(event); setPinned(!pinned) }}>
            {visibleGroups.map((group, lane) => {
              const values = group.traces.flatMap(trace => trace.values)
              const min = Math.min(...values)
              const max = Math.max(...values)
              const tickLabel = (value: number) => {
                const snapped = snapZero(value, max - min)
                return si && SI_UNITS.includes(group.unit) ? formatSi(snapped, group.unit) : format(snapped)
              }
              const top = lane * LANE_HEIGHT + 12
              return <g key={group.unit}>
                <text x={LEFT - 8} y={top + 7} textAnchor="end">{tickLabel(max)}</text>
                <text x={LEFT - 8} y={top + 133} textAnchor="end">{tickLabel(min)}</text>
                <text x={LEFT - 8} y={top + 70} textAnchor="end">{group.unit}</text>
                <rect x={LEFT} y={top} width={plotWidth} height="130" className="lab-scope-lane" />
                <svg x={LEFT} y={top} width={plotWidth} height="130" viewBox="0 0 100 100" preserveAspectRatio="none" overflow="hidden">
                  {group.traces.map(trace => {
                    const style = traceStyle(trace.name)
                    return <polyline key={trace.name} data-lab-trace={trace.name} points={tracePoints(x, trace.values, [xMin, xMax], [min, max])}
                      fill="none" style={{ stroke: style.color }} strokeWidth="2" strokeDasharray={style.dash} vectorEffect="non-scaling-stroke" />
                  })}
                </svg>
              </g>
            })}
            <line x1={xPosition(x[safeCursor])} x2={xPosition(x[safeCursor])} y1="12" y2={visibleGroups.length * LANE_HEIGHT - 18} className="lab-scope-cursor" data-pinned={pinned} />
            {ticks.map((value, index) => <text key={index} x={xPosition(value)} y={chartHeight - 8}
              textAnchor="middle">{si ? formatSi(value, axis) : `${format(value)}${index === ticks.length - 1 ? ` ${axis}` : ''}`}</text>)}
            {eventsOnAxis && events.filter(event => Number.isFinite(event.time_ms) && eventX(event.time_ms) >= xMin && eventX(event.time_ms) <= xMax).map((event, index) =>
              <line key={index} x1={xPosition(eventX(event.time_ms))} x2={xPosition(eventX(event.time_ms))}
                y1={chartHeight - 32} y2={chartHeight - 23} className="lab-scope-event"><title>{event.message}</title></line>)}
          </svg>
          <div id="lab-readout">
            <h3>Cursor readout</h3>
            <dl id="lab-cursor-values" className="kv">
              <dt>Position</dt><dd className="num">{display(x[safeCursor], axis)}</dd>
              {validTraces.filter(trace => visible.includes(trace.name)).map(trace =>
                <Fragment key={trace.name}><dt>{trace.name}</dt><dd className="num">{display(trace.values[safeCursor], trace.unit)}</dd></Fragment>)}
            </dl>
          </div>
        </>}
      </>}
    </section>
    {eventsSplit.active && <ResizeHandle id="lab-events-resize" controls="lab-events" direction="horizontal" ariaLabel="Resize scope and events" value={eventsSplit.value} defaultValue={eventsSplit.defaultValue} min={eventsSplit.min} max={eventsSplit.max} valueUnit="pixels" onResize={eventsSplit.onResize} onResizeTo={eventsSplit.onResizeTo} onResizeEnd={eventsSplit.onResizeEnd} onResizeCancel={eventsSplit.onResizeCancel} onResizeReset={eventsSplit.onResizeReset} stickyGrip />}
    {eventsStackSplit.active && <ResizeHandle id="lab-events-stack-resize" controls="lab-events" direction="vertical" ariaLabel="Resize scope and events" value={eventsStackSplit.value} defaultValue={eventsStackSplit.defaultValue} min={eventsStackSplit.min} max={eventsStackSplit.max} valueUnit="pixels" onResize={eventsStackSplit.onResize} onResizeTo={eventsStackSplit.onResizeTo} onResizeEnd={eventsStackSplit.onResizeEnd} onResizeCancel={eventsStackSplit.onResizeCancel} onResizeReset={eventsStackSplit.onResizeReset} />}
    <section id="lab-events" className="panel" aria-label="Events">
      <h2 className="section-title">Events</h2>
      {events.length === 0 ? <p className="empty-state" data-inline>No events.</p> : <ul id="lab-event-list">
        {events.map((event, index) => <li key={index} data-event-time={event.time_ms}>
          <button className="list-row" type="button" disabled={!validAxis || !eventsOnAxis || !Number.isFinite(event.time_ms)}
            onClick={() => {
              setCursor(nearestIndex(x, eventX(event.time_ms)))
              setPinned(true)
              scope.current?.querySelector('svg[role="group"]')?.scrollIntoView({ block: 'center' })
            }}>
            {event.time_ms.toFixed(1)} ms: {event.message}
          </button>
        </li>)}
      </ul>}
    </section>
  </div>
}
