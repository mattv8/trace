import { Fragment, useId, useState } from 'react'
import { amountText } from './LabChecks'
import { MetaRow } from './MetaRow'
import { formatFirmwarePinSpeech } from './firmwarePins'
import type { ConverterSlopeVisual, FirmwareChecksVisual, ParameterRangeVisual, ReleaseDecisionValueOrigin, ReleaseDecisionVisual as Visual, SolverStepVisual } from './types'

const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const optionalNumber = (value: unknown) => value === null || finite(value)
const positive = (value: unknown): value is number => finite(value) && value > 0
const validOrigins = (origins: unknown, allowDefault = false): boolean => Array.isArray(origins) && origins.every(origin =>
  origin && (origin.kind === 'binding' || (allowDefault && origin.kind === 'default') || (origin.kind === 'corner' && typeof origin.bench === 'string' && typeof origin.corner === 'string')))

export function canRenderReleaseDecisionVisual(visual?: Visual): boolean {
  if (!visual || typeof visual !== 'object' || typeof visual.ref !== 'string') return false
  switch (visual.type) {
    case 'parameter_range':
      return typeof visual.parameter === 'string' && typeof visual.unit === 'string' && typeof visual.part_label === 'string'
        && (visual.basis === 'fact' || visual.basis === 'assumption')
        && optionalNumber(visual.low) && optionalNumber(visual.high) && optionalNumber(visual.typical)
        && (visual.low !== null || visual.high !== null)
        && (visual.low === null || visual.high === null || visual.low <= visual.high)
        && Array.isArray(visual.points) && visual.points.every(point => point && finite(point.value)
          && ['below', 'inside', 'above'].includes(point.position) && validOrigins(point.origins))
    case 'converter_slope':
      return typeof visual.part_label === 'string' && positive(visual.switching_frequency_hz) && positive(visual.period_s)
        && positive(visual.peak_limit_a) && optionalNumber(visual.valley_limit_a)
        && finite(visual.reference_slope_a_per_period) && finite(visual.model_upper_slope_a_per_period)
        && Array.isArray(visual.configured_slopes) && visual.configured_slopes.every(point => point && finite(point.slope_a_per_s)
          && finite(point.slope_a_per_period) && validOrigins(point.origins, true))
    case 'solver_step':
      return typeof visual.part_label === 'string' && (visual.glitch_immunity_s === null || positive(visual.glitch_immunity_s))
        && positive(visual.assertion_delay_s) && positive(visual.guide_step_s) && Array.isArray(visual.benches)
        && visual.benches.every(bench => bench && typeof bench.bench === 'string' && positive(bench.step_s)
          && (bench.max_step_s === null || positive(bench.max_step_s)))
    case 'firmware_checks':
      return typeof visual.scenario === 'string' && positive(visual.end_ns) && finite(visual.observe_from_ns)
        && Array.isArray(visual.checks) && visual.checks.every(check => check && ['pulse', 'quiet', 'level', 'serial'].includes(check.kind)
          && ['pass', 'fail', 'unknown'].includes(check.status) && typeof check.detail === 'string'
          && (check.kind === 'serial' ? check.gpio === null : finite(check.gpio)) && finite(check.observe_from_ns) && optionalNumber(check.after_ns)
          && optionalNumber(check.min_ns) && optionalNumber(check.max_ns)
          && (check.serial_match === null || (typeof check.serial_match === 'object'
            && ['contains', 'excludes'].includes(check.serial_match.mode) && typeof check.serial_match.text === 'string')))
    default:
      return false
  }
}

function originLabel(origin: ReleaseDecisionValueOrigin | { kind: 'default' }): string {
  return origin.kind === 'corner' ? `${origin.bench}, ${origin.corner}` : origin.kind === 'binding' ? 'Design binding' : 'Default'
}

function Header({ label, refName, name, warning, monoName, titleId }: { label: string; refName: string; name: string; warning?: string; monoName?: boolean; titleId: string }) {
  return <div className="release-decision-visual-head"><span className="badge" data-status="neutral" data-variant="tag">{label}</span>
    <span id={titleId} className="release-decision-visual-title"><span className="mono">{refName}</span> <span className={monoName ? 'mono' : undefined}>{name}</span></span>
    {warning && <span className="badge" data-status="warning" data-variant="tag">{warning}</span>}
  </div>
}

function RangeVisual({ visual, captionId }: { visual: ParameterRangeVisual; captionId: string }) {
  const patternId = useId()
  const [expanded, setExpanded] = useState(false)
  const points = visual.points.reduce<ParameterRangeVisual['points']>((grouped, point) => {
    const existing = grouped.find(entry => entry.value === point.value && entry.position === point.position)
    if (existing) existing.origins.push(...point.origins)
    else grouped.push({ ...point, origins: [...point.origins] })
    return grouped
  }, [])
  const { low, high, typical, unit } = visual
  const bound = low ?? high!
  const fallback = Math.max(Math.abs(bound) * 0.2, 1)
  const distance = Math.max(fallback, ...points.map(point => Math.abs(point.value - bound)))
  const rangeLow = low ?? bound - distance
  const rangeHigh = high ?? bound + distance
  const width = rangeHigh - rangeLow
  const span = width || fallback
  const values = [rangeLow, rangeHigh, ...points.map(point => point.value), ...(typical === null ? [] : [typical])]
  const min = Math.min(...values)
  const max = Math.max(...values)
  const shortened = low !== null && high !== null && high > low && max - min > 6 * (high - low)
  const hasLeft = min < rangeLow
  const hasRight = max > rangeHigh
  const pad = (max - min || span) * 0.08
  const domainMin = min - pad
  const domainMax = max + pad
  const bandStart = shortened ? (hasLeft ? 88 : 24) : 24 + 272 * (rangeLow - domainMin) / (domainMax - domainMin)
  const bandEnd = shortened ? (hasRight ? 232 : 296) : 24 + 272 * (rangeHigh - domainMin) / (domainMax - domainMin)
  const x = (value: number) => {
    if (!shortened) return 24 + 272 * (value - domainMin) / (domainMax - domainMin)
    if (value < rangeLow) return 24 + (bandStart - 46) * (value - min) / (rangeLow - min)
    if (value > rangeHigh) return bandEnd + 22 + (296 - bandEnd - 22) * (value - rangeHigh) / (max - rangeHigh)
    return bandStart + (bandEnd - bandStart) * (value - rangeLow) / (rangeHigh - rangeLow)
  }
  const position = (point: ParameterRangeVisual['points'][number]) => {
    const raw = x(point.value)
    if (point.position === 'below') return Math.min(raw, bandStart - 5)
    if (point.position === 'above') return Math.max(raw, bandEnd + 5)
    return raw
  }
  const nearEdge = points.some(point => point.position !== 'inside' && position(point) !== x(point.value))
  const outside = points.filter(point => point.position !== 'inside')
  const offset = (point: ParameterRangeVisual['points'][number]) => Math.abs(point.value - (point.position === 'below' ? low ?? rangeLow : high ?? rangeHigh))
  const offsetText = (point: ParameterRangeVisual['points'][number]) => {
    const amount = amountText(offset(point), unit)
    return low !== null && high !== null && high > low ? `${amount}, ${amountText(offset(point) / (high - low) * 100, '%')} of range` : amount
  }
  const offsetNode = (point: ParameterRangeVisual['points'][number]) => <>
    <span>{point.position} by </span><span className="num">{amountText(offset(point), unit)}</span>{low !== null && high !== null && high > low && <> (<span className="num">{amountText(offset(point) / (high - low) * 100, '%')}</span> of range)</>}
  </>
  const exact = low !== null && high !== null && low === high
  const allowed = low === null ? `at most ${amountText(high!, unit)}` : high === null ? `at least ${amountText(low, unit)}` : exact ? `exactly ${amountText(low, unit)}` : `${amountText(low, unit)} to ${amountText(high, unit)}`
  const lanes: number[] = typical === null ? [] : [x(typical)]
  const place = (at: number, anchor: 'start' | 'middle' | 'end') => ({ x: at, anchor })
  const narrow = low !== null && high !== null && bandEnd - bandStart < 56
  const centre = (bandStart + bandEnd) / 2
  const exactAt = centre < 48 ? place(centre, 'start') : centre > 272 ? place(centre, 'end') : place(centre, 'middle')
  const lowAt = narrow && bandStart >= 56 ? place(bandStart - 4, 'end') : bandStart < 52 ? place(bandStart, 'start') : bandStart > 268 ? place(bandStart, 'end') : place(bandStart, 'middle')
  const highAt = narrow && bandEnd <= 264 ? place(bandEnd + 4, 'start') : bandEnd > 268 ? place(bandEnd, 'end') : bandEnd < 52 ? place(bandEnd, 'start') : place(bandEnd, 'middle')
  return <figure className="release-decision-visual" data-risk-visual="parameter-range" data-risk-basis={visual.basis} aria-labelledby={`${captionId}-title`} aria-describedby={captionId}>
    <Header titleId={`${captionId}-title`} label={visual.basis === 'fact' ? 'Datasheet limit' : 'Model assumption'} refName={visual.ref} name={visual.parameter} monoName warning={nearEdge ? 'Near edge' : undefined} />
    <svg className="release-decision-svg" aria-hidden="true" height={58} viewBox="0 0 320 58">
      <defs><pattern id={patternId} width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line className="risk-hatch" x1="0" y1="0" x2="0" y2="6" /></pattern></defs>
      <line className="risk-axis" x1="20" y1="27" x2="300" y2="27" />
      <rect className="risk-band" x={bandStart} y="17" width={Math.max(1, bandEnd - bandStart)} height="20" />
      {visual.basis === 'assumption' && <rect x={bandStart} y="17" width={Math.max(1, bandEnd - bandStart)} height="20" fill={`url(#${patternId})`} />}
      {low !== null ? <line className={visual.basis === 'assumption' ? 'risk-tick risk-dashed' : 'risk-tick'} x1={bandStart} x2={bandStart} y1="12" y2="42" /> : <path className="risk-tick" d={`M ${bandStart + 6} 20 l -6 7 l 6 7`} />}
      {high !== null ? <line className={visual.basis === 'assumption' ? 'risk-tick risk-dashed' : 'risk-tick'} x1={bandEnd} x2={bandEnd} y1="12" y2="42" /> : <path className="risk-tick" d={`M ${bandEnd - 6} 20 l 6 7 l -6 7`} />}
      {typical !== null && <path className="risk-marker" d={`M ${x(typical)} 21 l 5 6 l -5 6 l -5 -6 Z`} />}
      {points.map(point => {
        const pos = position(point)
        const lane = lanes.filter(previous => Math.abs(previous - pos) < 6).length % 3
        lanes.push(pos)
        const cy = [27, 19, 35][lane]
        return point.position === 'inside'
          ? <circle key={`${point.value}-${point.position}`} className="risk-marker" cx={pos} cy={cy} r="4" />
          : <path key={`${point.value}-${point.position}`} className="risk-warning" d={point.position === 'below' ? `M ${pos - 6} ${cy} l 6 -5 v 10 Z` : `M ${pos + 6} ${cy} l -6 -5 v 10 Z`} />
      })}
      {shortened && <g data-axis-break="true" className="risk-axis">{hasLeft && <path d={`M ${bandStart - 16} 23 l 3 8 l 3 -8 l 3 8`} />}{hasRight && <path d={`M ${bandEnd + 7} 23 l 3 8 l 3 -8 l 3 8`} />}</g>}
      {exact ? <text x={exactAt.x} y="54" textAnchor={exactAt.anchor}>{amountText(low, unit)}</text> : <>
        {low !== null && <text x={lowAt.x} y="54" textAnchor={lowAt.anchor}>{amountText(low, unit)}</text>}
        {high !== null && <text x={highAt.x} y="54" textAnchor={highAt.anchor}>{amountText(high, unit)}</text>}
      </>}
    </svg>
    <p className="release-decision-caption" id={captionId}>{outside.length} {outside.length === 1 ? 'value is' : 'values are'} outside the limit{outside.length > 0 ? `: ${outside.map(offsetText).join('; ')}.` : '.'}{shortened && ' Axis shortened.'}</p>
    <dl className="kv release-decision-kv">
      <dt>Allowed</dt><dd><MetaRow items={[<span className="num">{allowed}</span>, ...(typical !== null && !(exact && typical === low) ? [<>typical <span className="num">{amountText(typical, unit)}</span></>] : []), ...(low === null ? ['no documented minimum'] : []), ...(high === null ? ['no documented maximum'] : [])]} /></dd>
      {(expanded ? points : points.slice(0, 4)).map(point => <Fragment key={`${point.value}-${point.position}`}><dt>Value</dt><dd data-range-value={String(point.value)} data-range-position={point.position}><MetaRow items={[<><span className="num">{amountText(point.value, unit)}</span>{point.origins.length > 1 && <> <span className="num">×{point.origins.length}</span></>}</>, ...(point.position !== 'inside' ? [offsetNode(point)] : []), ...point.origins.map(originLabel)]} /></dd></Fragment>)}
    </dl>
    {points.length > 4 && <button type="button" className="btn" data-variant="link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? 'Show fewer' : `Show ${points.length - 4} more`}</button>}
  </figure>
}

function formatSlopeCurrent(value: number, useAmps: boolean): string {
  return useAmps && (value === 0 || Math.abs(value) >= 0.01) ? `${Number(value.toPrecision(3)).toString().replace('-', '−')} A` : amountText(value, 'A')
}

function SlopeVisual({ visual, captionId }: { visual: ConverterSlopeVisual; captionId: string }) {
  const [expanded, setExpanded] = useState(false)
  const slopes = visual.configured_slopes.reduce<ConverterSlopeVisual['configured_slopes']>((grouped, point) => {
    const existing = grouped.find(entry => entry.slope_a_per_period === point.slope_a_per_period)
    if (existing) existing.origins.push(...point.origins)
    else grouped.push({ ...point, origins: [...point.origins] })
    return grouped
  }, [])
  const peak = visual.peak_limit_a
  const allSlopes = [visual.reference_slope_a_per_period, visual.model_upper_slope_a_per_period, ...slopes.map(point => point.slope_a_per_period)]
  const bottom = Math.min(0, peak - Math.max(...allSlopes), visual.valley_limit_a ?? 0)
  const top = Math.max(peak * 1.1, peak - Math.min(...allSlopes), visual.valley_limit_a ?? 0)
  const y = (value: number) => 12 + 56 * (top - value) / (top - bottom)
  const peakY = y(peak)
  const refY = y(peak - visual.reference_slope_a_per_period)
  const upperY = y(peak - visual.model_upper_slope_a_per_period)
  const useAmps = Math.max(peak, visual.model_upper_slope_a_per_period, visual.reference_slope_a_per_period) >= 0.1
  const labels = [{ y: refY, text: 'Ref.' }, { y: upperY, text: 'Upper' }, ...(visual.valley_limit_a === null ? [] : [{ y: y(visual.valley_limit_a), text: 'Valley' }])].sort((a, b) => a.y - b.y)
  labels.forEach((label, index) => { label.y = Math.max(12 + index * 12, Math.min(74 - (labels.length - 1 - index) * 12, label.y)); if (index) label.y = Math.max(label.y, labels[index - 1].y + 12) })
  return <figure className="release-decision-visual" data-risk-visual="converter-slope" aria-labelledby={`${captionId}-title`} aria-describedby={captionId}>
    <Header titleId={`${captionId}-title`} label="Unrecovered ramp droop" refName={visual.ref} name={visual.part_label} warning={slopes.some(point => point.slope_a_per_period > visual.reference_slope_a_per_period) ? 'Above reference' : undefined} />
    <svg className="release-decision-svg" aria-hidden="true" height={94} viewBox="0 0 360 94">
      <path className="risk-axis" d="M 48 10 V 69 H 300" />
      <line className="risk-tick" x1="48" x2="300" y1={peakY} y2={peakY} />
      {visual.valley_limit_a !== null && <line className="risk-dotted risk-tick" x1="48" x2="300" y1={y(visual.valley_limit_a)} y2={y(visual.valley_limit_a)} />}
      <path className="risk-shade" d={`M 48 ${peakY} L 300 ${refY} L 300 ${upperY} Z`} />
      <line className="risk-ref-line risk-dashed" x1="48" y1={peakY} x2="300" y2={refY} />
      <line className="risk-warning-line" x1="48" y1={peakY} x2="300" y2={upperY} />
      {slopes.filter(point => point.slope_a_per_period !== visual.reference_slope_a_per_period && point.slope_a_per_period !== visual.model_upper_slope_a_per_period).map(point => <line key={point.slope_a_per_period} className="risk-configured" x1="48" y1={peakY} x2="300" y2={y(peak - point.slope_a_per_period)} />)}
      {labels.map(label => <text key={label.text} x="305" y={label.y}>{label.text}</text>)}
      <text x="48" y="86">0</text><text x="300" y="86" textAnchor="end">T = {amountText(visual.period_s, 's')}</text><text x="43" y={Math.max(12, peakY + 4)} textAnchor="end">{formatSlopeCurrent(peak, useAmps)}</text>
    </svg>
    <p className="release-decision-caption" id={captionId}>Over one period the model upper droop is {formatSlopeCurrent(visual.model_upper_slope_a_per_period, useAmps)}, compared with the nominal reference of {formatSlopeCurrent(visual.reference_slope_a_per_period, useAmps)}.</p>
    <dl className="kv release-decision-kv"><dt>Reference</dt><dd><MetaRow items={[`${formatSlopeCurrent(visual.reference_slope_a_per_period, useAmps)} per period`, 'dashed']} /></dd><dt>Model upper</dt><dd><MetaRow items={[`${formatSlopeCurrent(visual.model_upper_slope_a_per_period, useAmps)} per period`, 'solid']} /></dd>
      <dt>Peak limit</dt><dd className="num">{formatSlopeCurrent(peak, useAmps)}</dd>
      {visual.valley_limit_a !== null && <><dt>Valley limit</dt><dd className="num">{formatSlopeCurrent(visual.valley_limit_a, useAmps)}</dd></>}
      <dt>Period</dt><dd><MetaRow items={[amountText(visual.period_s, 's'), amountText(visual.switching_frequency_hz, 'Hz')]} /></dd>
      {(expanded ? slopes : slopes.slice(0, 4)).map(point => <Fragment key={point.slope_a_per_period}><dt>Configured</dt><dd><MetaRow items={[`${formatSlopeCurrent(point.slope_a_per_period, useAmps)} per period`, ...point.origins.map(originLabel)]} /></dd></Fragment>)}
    </dl>
    {slopes.length > 4 && <button type="button" className="btn" data-variant="link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? 'Show fewer' : `Show ${slopes.length - 4} more`}</button>}
  </figure>
}

function SolverVisual({ visual, captionId }: { visual: SolverStepVisual; captionId: string }) {
  const [expanded, setExpanded] = useState(false)
  const shortest = Math.min(visual.assertion_delay_s, ...(visual.glitch_immunity_s === null ? [] : [visual.glitch_immunity_s]))
  const values = [visual.guide_step_s, visual.assertion_delay_s, ...(visual.glitch_immunity_s === null ? [] : [visual.glitch_immunity_s]), ...visual.benches.map(bench => bench.max_step_s ?? bench.step_s)]
  const low = Math.min(...values.map(Math.log10)) - 0.3
  const high = Math.max(...values.map(Math.log10)) + 0.3
  const x = (value: number) => 20 + 280 * (Math.log10(value) - low) / (high - low)
  const unset = visual.benches.filter(bench => bench.max_step_s === null).length
  const coarse = visual.benches.filter(bench => bench.max_step_s !== null && bench.max_step_s > visual.guide_step_s).length
  const warning = [unset && `${unset} unset`, coarse && `${coarse} coarse`].filter(Boolean).join(', ')
  const isResolvedFine = (bench: SolverStepVisual['benches'][number]) => bench.max_step_s !== null && bench.max_step_s <= visual.guide_step_s
  const sortedBenches = [...visual.benches].sort((a, b) => Number(isResolvedFine(a)) - Number(isResolvedFine(b)))
  const labelSlots = [{ text: '1/10', x: x(visual.guide_step_s) }, ...(visual.glitch_immunity_s === null ? [] : [{ text: 'Glitch', x: x(visual.glitch_immunity_s) }]), { text: 'Assert', x: x(visual.assertion_delay_s) }].sort((a, b) => a.x - b.x)
  const labels = labelSlots.reduce<{ text: string; x: number }[]>((placed, label, index) => {
    const clamped = Math.max(40 + index * 38, Math.min(280 - (labelSlots.length - 1 - index) * 38, label.x))
    return [...placed, { text: label.text, x: index ? Math.max(clamped, placed[index - 1].x + 38) : clamped }]
  }, [])
  const markerPositions: number[] = []
  return <figure className="release-decision-visual" data-risk-visual="solver-step" aria-labelledby={`${captionId}-title`} aria-describedby={captionId}>
    <Header titleId={`${captionId}-title`} label="Solver step resolution" refName={visual.ref} name={visual.part_label} warning={warning || undefined} />
    <svg className="release-decision-svg" aria-hidden="true" height={80} viewBox="0 0 320 80">
      <rect className="risk-band" x="20" y="22" width={x(visual.guide_step_s) - 20} height="26" />
      <line className="risk-axis" x1="20" x2="300" y1="48" y2="48" />
      <line className="risk-tick" x1={x(visual.guide_step_s)} x2={x(visual.guide_step_s)} y1="22" y2="53" />
      {visual.glitch_immunity_s !== null && <line className="risk-tick" x1={x(visual.glitch_immunity_s)} x2={x(visual.glitch_immunity_s)} y1="22" y2="53" />}
      <line className="risk-tick risk-dashed" x1={x(visual.assertion_delay_s)} x2={x(visual.assertion_delay_s)} y1="22" y2="53" />
      {labels.map(label => <text key={label.text} x={label.x} y="14" textAnchor="middle">{label.text}</text>)}
      {[...new Set(visual.benches.map(bench => bench.max_step_s ?? bench.step_s))].map(step => {
        const pos = x(step)
        const lane = markerPositions.filter(previous => Math.abs(previous - pos) < 6).length % 3
        markerPositions.push(pos)
        const cy = [37, 29, 45][lane]
        return step > visual.guide_step_s
          ? <path key={step} className="risk-warning" d={`M ${pos} ${cy - 5} l -5 10 h 10 Z`} />
          : <circle key={step} className="risk-marker" cx={pos} cy={cy} r="4" />
      })}
      <text x="20" y="70">1/10 guide: {amountText(visual.guide_step_s, 's')}</text>
    </svg>
    <p className="release-decision-caption" id={captionId}>Shortest reference window: {amountText(shortest, 's')}. A step within the guide is not a timing verdict. Refine <span className="mono">max_step_s</span> and compare threshold timing.</p>
    <dl className="kv release-decision-kv">
      <dt>1/10 guide</dt><dd className="num">{amountText(visual.guide_step_s, 's')}</dd>
      {visual.glitch_immunity_s !== null && <><dt>Glitch immunity</dt><dd className="num">{amountText(visual.glitch_immunity_s, 's')}</dd></>}
      <dt>Assertion delay</dt><dd className="num">{amountText(visual.assertion_delay_s, 's')}</dd>
      {(expanded ? sortedBenches : sortedBenches.slice(0, 4)).map(bench => {
        const effectiveStep = bench.max_step_s ?? bench.step_s
        const steps = Math.floor(shortest / effectiveStep + 1e-9)
        const stepsText = steps < 1 ? 'fewer than 1 step' : <>approximately <span className="num">{steps}</span> {steps === 1 ? 'step' : 'steps'}</>
        return <Fragment key={bench.bench}><dt className="mono">{bench.bench}</dt><dd data-solver-bench={bench.bench}>{bench.max_step_s === null ? <><span className="mono">max_step_s</span> not set (uses <span className="num">{amountText(bench.step_s, 's')}</span> bench step)</> : <span className="num">{amountText(bench.max_step_s, 's')}</span>}, {stepsText} across the shortest window, {effectiveStep <= visual.guide_step_s ? 'finer' : 'coarser'} than the 1/10 guide</dd></Fragment>
      })}
    </dl>
    <span className="muted">Ripple period not checked.</span>
    {sortedBenches.length > 4 && <button type="button" className="btn" data-variant="link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? 'Show fewer' : `Show ${sortedBenches.length - 4} more`}</button>}
  </figure>
}

function FirmwareVisual({ visual, captionId, onOpenFirmwareLab }: { visual: FirmwareChecksVisual; captionId: string; onOpenFirmwareLab?: () => void }) {
  const [expanded, setExpanded] = useState(false)
  const pinTarget = visual.target ?? ''
  const rank = { fail: 0, unknown: 1, pass: 2 }
  const checks = [...visual.checks].sort((a, b) => rank[a.status] - rank[b.status])
  const failed = checks.filter(check => check.status === 'fail').length
  const time = (ns: number) => amountText(ns / 1e9, 's')
  const occurrences = new Map<string, number>()
  return <figure className="release-decision-visual" data-risk-visual="firmware-checks" aria-labelledby={`${captionId}-title`} aria-describedby={captionId}>
    <Header titleId={`${captionId}-title`} label="Emulated qualification" refName={visual.ref} name={visual.scenario} monoName />
    <p className="release-decision-caption" id={captionId}>Emulated run: {checks.length} {checks.length === 1 ? 'check' : 'checks'}, {failed} failed.</p>
    <ul data-release-firmware-checks className="release-decision-fw-checks" role="list">{(expanded ? checks : checks.slice(0, 6)).map(check => {
      const identity = JSON.stringify(check)
      const occurrence = occurrences.get(identity) ?? 0
      occurrences.set(identity, occurrence + 1)
      const window = check.kind === 'serial'
        ? [check.after_ns === null ? 'since power-on' : `after ${time(check.after_ns)} chip time`, ...(check.serial_match === null ? [] : [`${check.serial_match.mode} "${check.serial_match.text}"`])]
        : [`after ${time(check.observe_from_ns)} to ${time(visual.end_ns)} chip time`, ...(check.min_ns === null ? [] : [`min ${time(check.min_ns)}`]), ...(check.max_ns === null ? [] : [`max ${time(check.max_ns)}`])]
      return <li className="release-decision-fw-check" data-firmware-check key={`${identity}-${occurrence}`}>
        <span className="badge" data-status={check.status === 'unknown' ? 'warning' : check.status}>{check.status === 'fail' ? 'Fail' : check.status === 'unknown' ? 'Not verified' : 'Pass'}</span>
        <span className="mono">{check.kind === 'serial' ? 'UART' : check.gpio === null ? 'GPIO null' : formatFirmwarePinSpeech(pinTarget, check.gpio)} ({check.kind})</span>
        <MetaRow items={window} /><span>{check.detail}</span>
      </li>
    })}</ul>
    {checks.length > 6 && <button type="button" className="btn" data-variant="link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? 'Show fewer' : `Show ${checks.length - 6} more`}</button>}
    {onOpenFirmwareLab && <button type="button" className="btn" data-variant="link" onClick={onOpenFirmwareLab}>Open Firmware Lab →</button>}
  </figure>
}

export function ReleaseDecisionVisual({ visual, captionId, onOpenFirmwareLab }: { visual?: Visual; captionId: string; onOpenFirmwareLab?: () => void }) {
  if (!visual || !canRenderReleaseDecisionVisual(visual)) return null
  switch (visual.type) {
    case 'parameter_range': return <RangeVisual visual={visual} captionId={captionId} />
    case 'converter_slope': return <SlopeVisual visual={visual} captionId={captionId} />
    case 'solver_step': return <SolverVisual visual={visual} captionId={captionId} />
    case 'firmware_checks': return <FirmwareVisual visual={visual} captionId={captionId} onOpenFirmwareLab={onOpenFirmwareLab} />
  }
}
