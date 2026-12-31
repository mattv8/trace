import { memo, useEffect, useMemo, useRef } from 'react'
import { boardHintProps, type BoardHint, type BoardHintStore } from './boardHint'
import type { FieldChannel } from './fieldApi'
import type { FieldClock } from './fieldClock'
import { signalValue, type ScopeSignal } from './labChannels'
import type { TraceDisplayMeta } from './lab'
import { hertz, position, quantity, withoutNoise, type ScopeUnits } from './labScope'
import type { TraceHintFn } from './LabScopeChannels.tsx'
import { ClockText } from './LabScopeChart.tsx'
import { cursorAt } from './scopeClock'
import type { ScopeView } from './scopeGeometry'
import { signalText } from './scopeReading'
import { measure, type ScopeWindow } from './scopeMath'

export function SignalName({ signal }: { signal: ScopeSignal }) {
  return <>{signal.number !== null && <><b style={{ color: signal.color }}>{signal.number}</b> </>}{signal.name}</>
}

type HintProps = { hintStore?: BoardHintStore | null; hintOf?: TraceHintFn }
type Props = { signals: ScopeSignal[]; clock: FieldClock; cursorB: number | null; view: ScopeView; units: ScopeUnits; hint: string; waiting: FieldChannel[]; traceMeta?: Record<string, TraceDisplayMeta> } & HintProps

export function ScopeReadout({ signals, clock, cursorB, view, units, hint, waiting, traceMeta, hintStore, hintOf }: Props) {
  const trackRef = useRef<BoardHint | null>(null)
  useEffect(() => () => hintStore?.clear(trackRef.current), [hintStore])
  const live = (read: (cursor: number) => string) => <ClockText clock={clock} read={() => read(cursorAt(clock, view.whole))} />
  const span = view.window[1] - view.window[0]
  const text = (signal: ScopeSignal, at: number) => {
    const value = signalValue(signal, at)
    if (value === null) return 'No value here'
    return signalText(signal, value, units, traceMeta)
  }
  const direction = (signal: ScopeSignal) => traceMeta?.[signal.name]?.direction && <span className="muted"> {traceMeta[signal.name].direction}</span>
  return <div id="lab-readout" className="lab-readout">
    <div className="lab-readout-header"><h3>Cursor readout</h3><span className="muted">{hint}</span><span className="muted lab-scope-key-hint">← → to step</span></div>
    {cursorB === null ? <dl id="lab-cursor-values" className="lab-cursor-values">
      <div className="lab-cursor-row" data-lab-position><dt>Position</dt><dd className="num">{live(cursor => position(cursor, span, units))}</dd></div>
      {signals.map(signal => {
        const boardHint = hintStore ? hintOf?.(signal.id, signal.number ?? undefined) ?? null : null
        return <div key={signal.id} className="lab-cursor-row" data-lab-signal={signal.id} data-board-linked={!!boardHint || undefined} data-has-direction={traceMeta?.[signal.name]?.direction ? 'true' : undefined} {...boardHintProps(hintStore, () => boardHint, { trackRef })}><dt>{signal.name}</dt><dd className="num">{live(cursor => text(signal, cursor))}{direction(signal)}</dd></div>
      })}
      {waiting.map(({ number, label, trace }) => {
        const boardHint = hintStore ? hintOf?.(trace, number) ?? null : null
        return <div key={number} className="lab-cursor-row" data-lab-signal={trace} data-board-linked={!!boardHint || undefined} {...boardHintProps(hintStore, () => boardHint, { trackRef })}><dt>{label}</dt><dd className="muted">Loading…</dd></div>
      })}
    </dl> : <div className="lab-scope-table"><table id="lab-cursor-values" className="data-table">
      <thead><tr><th scope="col">Signal</th><th scope="col">Cursor A</th><th scope="col">Cursor B</th><th scope="col">Difference</th></tr></thead>
      <tbody className="num">
        <tr><td>Position</td><td>{live(cursor => position(cursor, span, units))}</td><td>{position(cursorB, span, units)}</td><td>{live(cursor => position(cursorB - cursor, span, units))}</td></tr>
        {signals.map(signal => <tr key={signal.id} {...boardHintProps(hintStore, () => hintOf?.(signal.id, signal.number ?? undefined) ?? null, { trackRef })}><td><SignalName signal={signal} />{direction(signal)}</td><td>{live(cursor => text(signal, cursor))}</td><td>{text(signal, cursorB)}</td><td>{live(cursor => differenceText(signal, [cursor, cursorB], units))}</td></tr>)}
        <tr><td>1 / difference</td><td /><td /><td>{live(cursor => cursorB === cursor ? 'Same position' : hertz(1 / Math.abs(cursorB - cursor), units.axis))}</td></tr>
      </tbody>
    </table></div>}
  </div>
}

function differenceText(signal: ScopeSignal, [a, b]: ScopeWindow, units: ScopeUnits): string {
  const first = signalValue(signal, a)
  const second = signalValue(signal, b)
  if (first === null || second === null) return 'No value here'
  return quantity(withoutNoise(second - first, Math.max(Math.abs(first), Math.abs(second))), signal.unit, units)
}

export const ScopeMeasurements = memo(function ScopeMeasurements({ signals, window, units, hintStore, hintOf }: { signals: ScopeSignal[]; window: ScopeWindow; units: ScopeUnits } & HintProps) {
  const trackRef = useRef<BoardHint | null>(null)
  useEffect(() => () => hintStore?.clear(trackRef.current), [hintStore])
  return <div className="lab-scope-table"><table id="lab-measurements" className="data-table">
    <thead><tr><th scope="col">Over the visible {quantity(window[1] - window[0], units.axis, units)}</th>{COLUMNS.map(name => <th key={name} scope="col">{name}</th>)}</tr></thead>
    <tbody className="num">{signals.map(signal => <MeasurementRow key={signal.id} signal={signal} window={window} units={units} hintStore={hintStore} hintOf={hintOf} trackRef={trackRef} />)}</tbody>
  </table></div>
})

const COLUMNS = ['Peak to peak', 'Lowest', 'Highest', 'Mean', 'RMS', 'Frequency', 'Rise time', 'Overshoot']

function MeasurementRow({ signal, window, units, hintStore, hintOf, trackRef }: { signal: ScopeSignal; window: ScopeWindow; units: ScopeUnits; trackRef: React.MutableRefObject<BoardHint | null> } & HintProps) {
  const values = useMemo(() => measurementTexts(signal, window, units), [signal, window, units])
  return <tr data-lab-measured={signal.name} {...boardHintProps(hintStore, () => hintOf?.(signal.id, signal.number ?? undefined) ?? null, { trackRef })}>
    <td><SignalName signal={signal} /></td>
    {COLUMNS.map((name, index) => <td key={name}>{values[index]}</td>)}
  </tr>
}

/** In the order of the columns. A cell without a value says why. */
export function measurementTexts(signal: Pick<ScopeSignal, 'x' | 'values' | 'unit'>, window: ScopeWindow, units: ScopeUnits): string[] {
  const result = measure(signal.x, signal.values, window)
  if (!result) return COLUMNS.map(() => 'No samples')
  const { peakToPeak, low, high, mean, rms, frequency, riseTime, fallTime, overshoot } = result
  return [
    ...[peakToPeak, low, high, mean, rms].map(value => quantity(withoutNoise(value, Math.max(Math.abs(low), Math.abs(high))), signal.unit, units)),
    frequency === null ? 'No full period' : hertz(frequency, units.axis),
    riseTime !== null ? quantity(riseTime, units.axis, units) : fallTime === null ? 'No edge' : 'No rising edge',
    overshoot === null ? 'No edge' : `${Number((overshoot * 100).toPrecision(3))} %`,
  ]
}
