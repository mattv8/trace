import { useMemo } from 'react'
import type { FieldClock } from './fieldClock'
import type { ScopeSignal } from './labChannels'
import { format, formatSi, likelyTrigger, matches, nextSpan, perDivision, quantity, zoomed, type ScopeUnits, type Shown, type Trigger } from './labScope'
import { NumberField } from './LabScopeChannels.tsx'
import { ClockText } from './LabScopeChart.tsx'
import { cursorAt } from './scopeClock'
import type { ScopeView } from './scopeGeometry'
import { lowerBound, upperBound, type ScopeWindow } from './scopeMath'

export function TimeBase({ view, units, clock, onView }: { view: ScopeView; units: ScopeUnits; clock: FieldClock; onView: (next: (window: ScopeWindow) => Shown) => void }) {
  const { window, whole, isZoomed } = view
  const longer = nextSpan(window, 'longer', view)
  const shorter = nextSpan(window, 'shorter', view)
  const zoomTo = (span: number | null) => { if (span !== null) onView(current => zoomed(current, span, clock.get().value, whole)) }
  const step = perDivision(window)
  return <div id="lab-timebase" className="lab-scope-timebase" role="group" aria-label="Time per division">
    <span className="lab-scope-stepper">
      <button type="button" className="lab-scope-step-btn" aria-label="More time per division" title="More time per division" aria-disabled={longer === null} onClick={() => zoomTo(longer)}>−</button>
      <span className="num lab-scope-step-value lab-scope-division-value">{units.si ? formatSi(step, units.axis, 3) : `${format(step, 3)} ${units.axis}`}/div</span>
      <button type="button" className="lab-scope-step-btn" aria-label="Less time per division" title="Less time per division" aria-disabled={shorter === null} onClick={() => zoomTo(shorter)}>+</button>
    </span>
    <button type="button" className="btn" data-variant="ghost" aria-disabled={!isZoomed} onClick={() => onView(() => null)}>Whole run</button>
  </div>
}

export const TRIGGER_PLACES = [0.1, 0.5]

type TriggerProps = {
  signals: ScopeSignal[]
  /** Null while the scope chooses. */
  chosen: Trigger | null
  place: number
  units: ScopeUnits
  clock: FieldClock
  whole: ScopeWindow
  onTrigger: (trigger: Trigger) => void
  onPlace: (place: number) => void
  onMatch: (at: number) => void
}

export function TriggerControl({ signals, chosen, place, units, clock, whole, onTrigger, onPlace, onMatch }: TriggerProps) {
  const likely = useMemo(() => likelyTrigger(signals), [signals])
  const trigger = chosen && signals.some(signal => signal.id === chosen.source) ? chosen : likely
  const source = signals.find(signal => signal.id === trigger?.source)
  const { edge, level } = trigger ?? {}
  const hits = useMemo(() => source && edge && level !== undefined ? matches(source.x, source.values, { edge, level }) : [], [source, edge, level])
  const text = trigger && source ? `Trigger: ${source.name} ${trigger.edge}, ${quantity(trigger.level, source.unit, units)}` : 'Trigger: no edge'
  return <div className="lab-scope-trigger">
    <button id="lab-trigger" type="button" className="btn lab-scope-trigger-btn" data-variant="secondary" popoverTarget="lab-trigger-settings" title={text}>{trigger && source ? <span><span className="lab-trigger-prefix">Trigger: </span>{`${source.name} ${trigger.edge}, ${quantity(trigger.level, source.unit, units)}`}</span> : <span>Trigger: no edge</span>}</button>
    <Matches hits={hits} clock={clock} whole={whole} onMatch={onMatch} />
    <div id="lab-trigger-settings" popover="auto" role="dialog" aria-label="Trigger settings" className="popover lab-scope-popover">
      <p className="muted">This run is one record, so the trigger finds matching edges in it.</p>
      {trigger && source ? <>
        <label className="field-label">Source<select className="field-control" value={source.id} onChange={event => {
          const next = signals.find(signal => signal.id === event.target.value)!
          onTrigger(likelyTrigger([next]) ?? { source: next.id, edge: trigger.edge, level: next.values[0] })
        }}>{signals.map(signal => <option key={signal.id} value={signal.id}>{signal.number === null ? signal.name : `${signal.number} ${signal.name}`}</option>)}</select></label>
        <Choice label="Edge" options={[['rising', 'Rising'], ['falling', 'Falling']]} value={trigger.edge} onChange={next => onTrigger({ ...trigger, edge: next })} />
        <NumberField key={source.id} label={`Level (${source.unit})`} unit={source.unit} value={trigger.level} onChange={next => onTrigger({ ...trigger, level: next })} />
        <Choice label="Position" options={TRIGGER_PLACES.map(item => [item, `${item * 100} %`])} value={place} onChange={onPlace} />
      </> : <p>The shown signals never change.</p>}
    </div>
  </div>
}

function Choice<Value extends string | number>({ label, options, value, onChange }: { label: string; options: [Value, string][]; value: Value; onChange: (value: Value) => void }) {
  return <div className="field-label" role="group" aria-label={label}><span>{label}</span>
    <div className="segmented">{options.map(([option, text]) => <button key={option} type="button" aria-pressed={option === value} onClick={() => onChange(option)}>{text}</button>)}</div>
  </div>
}

function Matches({ hits, clock, whole, onMatch }: { hits: number[]; clock: FieldClock; whole: ScopeWindow; onMatch: (at: number) => void }) {
  if (!hits.length) return <span className="muted" role="status">No match in this run.</span>
  const count = () => {
    const at = cursorAt(clock, whole)
    const current = lowerBound(hits, at)
    return hits[current] === at ? `${current + 1} of ${hits.length}` : hits.length === 1 ? '1 match' : `${hits.length} matches`
  }
  const next = () => hits[upperBound(hits, cursorAt(clock, whole)) % hits.length]
  const previous = () => hits.at(lowerBound(hits, cursorAt(clock, whole)) - 1)!
  return <span className="lab-scope-stepper" role="group" aria-label="Matches">
    <button type="button" className="lab-scope-step-btn" aria-label="Previous match" title="Previous match" onClick={() => onMatch(previous())}>‹</button>
    <ClockText clock={clock} read={count} className="num lab-scope-step-value lab-scope-matches" role="status" />
    <button type="button" className="lab-scope-step-btn" aria-label="Next match" title="Next match" onClick={() => onMatch(next())}>›</button>
  </span>
}
