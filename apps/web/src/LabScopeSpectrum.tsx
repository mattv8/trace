import { memo, useEffect, useMemo, useRef } from 'react'
import { boardHintProps, type BoardHint, type BoardHintStore } from './boardHint'
import type { TraceHintFn } from './LabScopeChannels'
import { AUTOMATIC, groupLanes, type Lane, type ScopeSignal } from './labChannels'
import { decadesBetween, formatSi, hertz, quantity, tracePoints, type ScopeUnits } from './labScope'
import { DECADE_LABEL_WIDTH } from './LabScopeChart.tsx'
import { CHART_LEFT, chartHeight, LANE_HEIGHT, LANE_PITCH, LANE_TOP, plotColumns } from './scopeGeometry'
import { SignalName } from './LabScopeReadout.tsx'
import { outline, spectrum, strongestLines, type ScopeWindow, type Spectrum } from './scopeMath'

const SHOWN_DECADES = 4
const LISTED_LINES = 5

type Props = { signals: ScopeSignal[]; window: ScopeWindow; width: number; units: ScopeUnits; hintStore?: BoardHintStore | null; hintOf?: TraceHintFn }

export const ScopeSpectrum = memo(function ScopeSpectrum({ signals, window, width, units, hintStore, hintOf }: Props) {
  const trackRef = useRef<BoardHint | null>(null)
  useEffect(() => () => hintStore?.clear(trackRef.current), [hintStore])
  const spectra = useMemo(() => new Map(signals.map(signal => [signal.id, spectrum(signal.x, signal.values, window)])), [signals, window])
  const lines = signals.map(signal => ({ signal, found: strongestLines(spectra.get(signal.id) ?? NOTHING, LISTED_LINES) }))
  const lanes = groupLanes(signals.map(signal => ({ ...signal, settings: AUTOMATIC })))
  const present = [...spectra.values()].filter(item => item !== null)
  if (!present.length) return <p className="empty-state" data-inline>Too few samples in view for a spectrum.</p>
  const perUnit = units.axis === 'ms' ? 1000 : 1
  const from = Math.log10(present[0].spacing)
  const to = Math.max(from + 1, ...present.map(item => Math.log10(item.spacing * (item.amplitudes.length - 1))))
  const plotWidth = plotColumns(width)
  const place = (exponent: number) => CHART_LEFT + (exponent - from) / (to - from) * plotWidth
  const shift = Math.log10(perUnit)
  const decades = decadesBetween(from + shift, to + shift)
  const every = Math.max(1, Math.ceil(DECADE_LABEL_WIDTH / (plotWidth / (to - from))))
  const summary = lines.map(({ signal, found }) => `${signal.name}: ${found.length ? `strongest line ${hertz(found[0].frequency, units.axis)}, ${quantity(found[0].amplitude, signal.unit, units)}` : 'no lines'}`).join('. ')
  return <>
    <svg id="lab-spectrum-chart" className="lab-scope-chart lab-scope-screen" viewBox={`0 0 ${width} ${chartHeight(lanes.length)}`} role="img" aria-label={`Spectrum. ${summary}.`}>
      {lanes.map((lane, index) => <SpectrumLane key={lane.key} lane={lane} spectra={spectra} top={LANE_TOP + index * LANE_PITCH} width={width} range={[from, to]} decades={decades.map(decade => place(decade - shift))} units={units} />)}
      {decades.filter((_, index) => index % every === 0).map(decade => <text key={decade} x={Math.min(width - DECADE_LABEL_WIDTH / 2, place(decade - shift))} y={chartHeight(lanes.length) - 7} textAnchor="middle">{formatSi(10 ** decade, 'Hz')}</text>)}
    </svg>
    <p id="lab-spectrum-note" className="muted">From a {quantity(window[1] - window[0], units.axis, units)} record: lines are {hertz(1 / (window[1] - window[0]), units.axis)} apart.</p>
    <div className="lab-scope-table"><table id="lab-spectrum-lines" className="data-table">
      <thead><tr><th scope="col">Signal</th><th scope="col" colSpan={LISTED_LINES}>Strongest lines, peak value</th></tr></thead>
      <tbody className="num">{lines.map(({ signal, found }) => <tr key={signal.id} data-spectrum-row={signal.id} {...boardHintProps(hintStore, () => hintOf?.(signal.id, signal.number ?? undefined) ?? null, { trackRef })}><td><SignalName signal={signal} /></td>
        {found.length ? Array.from({ length: LISTED_LINES }, (_, index) => <td key={index}>{found[index] && <>{hertz(found[index].frequency, units.axis)}<br /><span className="muted">{quantity(found[index].amplitude, signal.unit, units)}</span></>}</td>)
          : <td colSpan={LISTED_LINES}>No lines in the visible part.</td>}
      </tr>)}</tbody>
    </table></div>
  </>
})

const NOTHING: Spectrum = { spacing: 1, amplitudes: new Float64Array() }

type SpectrumLaneProps = { lane: Lane; spectra: Map<string, Spectrum | null>; top: number; width: number; range: ScopeWindow; decades: number[]; units: ScopeUnits }

/** Both axes are logarithmic: four divisions of a factor of ten each, down from the strongest line. */
function SpectrumLane({ lane, spectra, top, width, range, decades, units }: SpectrumLaneProps) {
  const plotWidth = plotColumns(width)
  const drawn = lane.signals.flatMap(signal => {
    const found = spectra.get(signal.id)
    return found ? [{ signal, found, highest: found.amplitudes.reduce((most, value, index) => index ? Math.max(most, value) : most, 0) }] : []
  })
  const highest = Math.max(...drawn.map(item => item.highest), 0)
  const upper = highest ? Math.log10(highest) + 0.1 : 0
  const right = CHART_LEFT + plotWidth
  return <g data-lab-lane={lane.key}>
    <path className="lab-scope-division" d={[
      `M${CHART_LEFT} ${top}v${LANE_HEIGHT}M${right} ${top}v${LANE_HEIGHT}`,
      ...decades.map(at => `M${at} ${top}v${LANE_HEIGHT}`),
      ...Array.from({ length: SHOWN_DECADES + 1 }, (_, index) => `M${CHART_LEFT} ${top + LANE_HEIGHT * index / SHOWN_DECADES}H${right}`),
    ].join('')} />
    {highest > 0 && <>
      <text x={CHART_LEFT - 6} y={top + 9} textAnchor="end">{quantity(Number((10 ** upper).toPrecision(3)), lane.unit, units)}</text>
      <text x={CHART_LEFT - 6} y={top + LANE_HEIGHT - 1} textAnchor="end">{quantity(Number((10 ** (upper - SHOWN_DECADES)).toPrecision(3)), lane.unit, units)}</text>
      <svg x={CHART_LEFT} y={top} width={plotWidth} height={LANE_HEIGHT} viewBox="0 0 100 100" preserveAspectRatio="none" overflow="hidden">
        {drawn.map(({ signal, found }) => <polyline key={signal.id} points={spectrumPoints(found, range, [upper - SHOWN_DECADES, upper], plotWidth)}
          fill="none" style={{ stroke: signal.color }} strokeWidth="1.5" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />)}
      </svg>
    </>}
  </g>
}

function spectrumPoints({ spacing, amplitudes }: Spectrum, range: ScopeWindow, [bottom, top]: ScopeWindow, columns: number): string {
  const x = Float64Array.from({ length: amplitudes.length - 1 }, (_, index) => Math.log10((index + 1) * spacing))
  const y = Float64Array.from(x, (_, index) => Math.max(bottom - 1, Math.log10(amplitudes[index + 1])))
  const line = outline(x, y, range, columns)
  return tracePoints(line.x, line.y, range, [bottom, top])
}
