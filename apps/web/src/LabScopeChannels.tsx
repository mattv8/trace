import { useEffect, useId, useRef, useState, type CSSProperties } from 'react'
import { boardHintProps, type BoardHint, type BoardHintStore } from './boardHint'
import { flushSync } from 'react-dom'
import { Icon } from './EditorShell'
import type { FieldChannel } from './fieldApi'
import type { FieldClock } from './fieldClock'
import type { TraceDisplayMeta } from './lab'
import {
  AUTOMATIC, changeSettings, channelColor, otherStyle, removeChannel, setChannel, signalValue, toggleChannel,
  type ChannelNumber, type ScopeSetup, type ScopeSignal,
} from './labChannels'
import { parseQuantity } from './labGenerator'
import { formatSi, quantity, type ScopeTrace, type ScopeUnits } from './labScope'
import { AddChannel, type PadSource } from './LabScopeAdd.tsx'
import { ClockText } from './LabScopeChart.tsx'
import type { RecordState } from './LabScopeField'
import { cursorAt } from './scopeClock'
import { stepAbove, stepBelow, valueRange, type ScopeWindow } from './scopeMath'
import { SignalMark } from './SignalMark'

const BANDWIDTHS = [20e6, 100e6, 500e6]
const SCALE_NAMES: Record<string, string> = { V: 'Volts per division', A: 'Amperes per division' }
export type TraceHintFn = (traceId: string, channelNumber?: ChannelNumber) => BoardHint | null

function CursorValue({ signal, clock, whole, units }: { signal: ScopeSignal; clock: FieldClock; whole: ScopeWindow; units: ScopeUnits }) {
  return <ClockText clock={clock} className="num lab-channel-value" read={() => {
    const value = signalValue(signal, cursorAt(clock, whole))
    return value === null ? 'No value here' : quantity(value, signal.unit, units)
  }} />
}

type Props = {
  traceMeta?: Record<string, TraceDisplayMeta>
  setup: ScopeSetup
  onSetup: (setup: ScopeSetup) => void
  /** What may become a channel, as channels with this number. */
  offersFor: (number: ChannelNumber) => FieldChannel[]
  /** Traces of the report beside the channels, in the order of the report. */
  others: ScopeTrace[]
  onOther: (trace: ScopeTrace) => void
  traces: ScopeTrace[]
  signals: ScopeSignal[]
  /** Null without a board. */
  pads: PadSource | null
  isBesideBoard: boolean
  stateOf: (channel: FieldChannel) => RecordState['status']
  onRetry: (trace: string) => void
  hint: string
  clock: FieldClock
  whole: ScopeWindow
  units: ScopeUnits
  hintStore?: BoardHintStore | null
  hintOf?: TraceHintFn
}

const focusAdd = () => document.getElementById('lab-channel-add')?.focus()

/** The signals with a button of their own, and the words of the button that folds the rest. It is there only while some signals are off. */
export function signalButtons(others: ScopeTrace[], shown: string[], isOpen: boolean) {
  const visible = others.filter(trace => shown.includes(trace.name))
  const hiddenCount = others.length - visible.length
  const moreLabel = `${hiddenCount} more ${hiddenCount === 1 ? 'signal' : 'signals'}`
  return {
    traces: isOpen ? others : visible,
    label: hiddenCount === 0 ? null : isOpen ? 'Fewer signals' : moreLabel,
  }
}

export function ScopeChannels({ traceMeta, setup, onSetup, offersFor, others, onOther, traces, signals, pads, isBesideBoard, stateOf, onRetry, hint, clock, whole, units, hintStore, hintOf }: Props) {
  const trackRef = useRef<BoardHint | null>(null)
  useEffect(() => () => hintStore?.clear(trackRef.current), [hintStore])
  const directionPrefix = useId()
  const [opened, setOpened] = useState<ChannelNumber | null>(null)
  const [moreSignals, setMoreSignals] = useState(false)
  const buttons = signalButtons(others, setup.others, moreSignals)
  const openedChannel = setup.channels.find(channel => channel.number === opened)
  function remove(number: ChannelNumber) {
    onSetup(removeChannel(setup, number))
    focusAdd()
  }
  /** The pressed button goes when its signal gets a number or is folded away. The focus then goes where the signal went. */
  function press(trace: ScopeTrace, button: HTMLElement) {
    flushSync(() => onOther(trace))
    if (button.isConnected) return
    const channel = document.querySelector<HTMLElement>(`#lab-legend [data-channel-trace="${CSS.escape(trace.name)}"]`)
    const heir = channel ?? document.getElementById('lab-more-signals')
    heir?.focus()
  }
  return <>
    <div id="lab-legend" className="lab-legend" role="group" aria-label="Trace visibility" data-beside-board={isBesideBoard || undefined}>
      <div id="lab-channel-grid" className="lab-channel-grid">
        {setup.channels.map(channel => {
          const { number, label, shown, trace } = channel
          const signal = signals.find(item => item.number === number)
          const bandwidth = setup.settings[trace]?.bandwidthHz
          const focusProps = boardHintProps(hintStore, () => hintOf?.(trace, number) ?? null, { focusable: true, trackRef })
          const onFocus = 'onFocus' in focusProps ? focusProps.onFocus : undefined
          const onBlur = 'onBlur' in focusProps ? focusProps.onBlur : undefined
          const direction = traceMeta?.[signal?.name ?? trace]?.direction
          const directionId = `${directionPrefix}-channel-${number}`
          const buttonLabel = `${shown ? 'Hide' : 'Show'} ${label}${direction ? `. ${direction}` : ''}`
          return <span key={number} className="lab-channel" data-lab-channel={number} {...boardHintProps(hintStore, () => hintOf?.(trace, number) ?? null, { trackRef })}>
            <button type="button" className="lab-channel-name" data-channel-trace={trace} aria-pressed={shown} title={buttonLabel} aria-describedby={direction ? directionId : undefined} onFocus={onFocus} onBlur={onBlur} onClick={() => onSetup(toggleChannel(setup, number))}>
              <b className="lab-channel-number" style={{ '--channel-color': channelColor(number) } as CSSProperties}>{number}</b>{' '}<span>{label}</span></button>
            {direction && <span id={directionId} className="sr-only">{direction}</span>}
            <span className="lab-channel-reading">
            {bandwidth && <span className="badge" data-status="neutral" data-variant="tag">{formatSi(bandwidth, 'Hz')}</span>}
            {shown ? <ChannelState status={stateOf(channel)} label={label} onRetry={() => onRetry(trace)} /> : <span className="muted lab-channel-value">Hidden</span>}
            {signal && <CursorValue signal={signal} clock={clock} whole={whole} units={units} />}
            </span>
            <button type="button" className="icon-btn lab-channel-settings" popoverTarget="lab-channel-settings" aria-label={`Settings for channel ${number}`} title={`Settings for channel ${number}`}
              onClick={() => flushSync(() => setOpened(number))}><Icon name="Chevron" /></button>
            <button type="button" className="icon-btn lab-channel-remove" aria-label={`Remove channel ${number}`} title={`Remove channel ${number}`} onClick={() => remove(number)}><Icon name="Close" /></button>
          </span>
        })}
        {hint && <span className="muted lab-channel-hint">{hint}</span>}
      </div>
      <div className="lab-legend-others" data-lab-signal-controls>
        <button id="lab-channel-add" type="button" className="btn lab-legend-action" data-variant="ghost" popoverTarget="lab-channel-list"><Icon name="Plus" />Add channel</button>
        {buttons.label && <button id="lab-more-signals" type="button" className="btn lab-legend-action lab-more-signals" data-variant="ghost" aria-expanded={moreSignals} aria-controls="lab-signal-group" onClick={() => setMoreSignals(!moreSignals)}>
          <Icon name="Chevron" /><span>{buttons.label}</span>
        </button>}
        <span id="lab-signal-group" className="lab-signal-group" data-open={moreSignals || undefined}>
        {buttons.traces.map(trace => {
          const isShown = setup.others.includes(trace.name)
          const { color, shape, letter } = otherStyle(traces, trace.name)
          const direction = traceMeta?.[trace.name]?.direction
          const label = direction ? `${trace.name}. ${direction}` : undefined
          const directionId = `${directionPrefix}-signal-${encodeURIComponent(trace.name)}`
          return <span key={trace.name}><button className="btn lab-legend-button" data-variant="ghost" type="button" aria-pressed={isShown} title={label} aria-describedby={direction ? directionId : undefined} onClick={event => press(trace, event.currentTarget)}>
            <svg aria-hidden="true" width="24" height="12"><line x1="0" x2="24" y1="6" y2="6" style={{ stroke: color }} strokeWidth="2" /><SignalMark signal={{ number: null, color, shape, letter }} x={12} y={6} /></svg>
            <span className="lab-signal-name">{trace.name}</span>
          </button>{direction && <span id={directionId} className="sr-only">{direction}</span>}</span>
        })}
        </span>
      </div>
    </div>
    <AddChannel setup={setup} offersFor={offersFor} pads={pads} onSetup={onSetup} hintStore={hintStore} hintOf={hintOf} />
    <ChannelPopover key={opened} setup={setup} channel={openedChannel} offersFor={offersFor} signal={signals.find(item => item.number === opened)} units={units} onSetup={onSetup} onRemove={remove} />
  </>
}

function ChannelState({ status, label, onRetry }: { status: RecordState['status']; label: string; onRetry: () => void }) {
  switch (status) {
    case 'ready': return null
    case 'pending': return <span className="spinner" role="img" aria-label={`Loading ${label}`} title={`Loading ${label}`} />
    case 'missing': return <span className="muted lab-channel-problem">No field here</span>
    case 'failed': return <span className="lab-channel-problem">Failed to load. <button type="button" className="btn" data-variant="link" onClick={onRetry}>Try again</button></span>
  }
}

type ChannelPopoverProps = {
  setup: ScopeSetup
  channel: FieldChannel | undefined
  offersFor: Props['offersFor']
  signal: ScopeSignal | undefined
  units: ScopeUnits
  onSetup: Props['onSetup']
  onRemove: (number: ChannelNumber) => void
}

function ChannelPopover({ setup, channel, offersFor, signal, units, onSetup, onRemove }: ChannelPopoverProps) {
  if (!channel) return <div id="lab-channel-settings" popover="auto" className="popover" />
  const { number, unit } = channel
  const settings = setup.settings[channel.trace] ?? AUTOMATIC
  const change = (next: Partial<typeof settings>) => onSetup(changeSettings(setup, channel.trace, next))
  const sources = [channel, ...offersFor(number).filter(source => source.trace !== channel.trace)]
    .filter(source => !setup.channels.some(item => item.number !== number && item.trace === source.trace))
  return <div id="lab-channel-settings" popover="auto" role="dialog" aria-label={`Settings for channel ${number}`} className="popover lab-scope-popover">
    <strong><b style={{ color: channelColor(number) }}>{number}</b> {channel.label}</strong>
    <label className="field-label">Source<select className="field-control" value={channel.trace} onChange={event => onSetup(setChannel(setup, sources.find(source => source.trace === event.target.value)!))}>
      {sources.map(source => <option key={source.trace} value={source.trace}>{source.label}</option>)}
    </select></label>
    <label className="field-label">{SCALE_NAMES[unit] ?? `${unit} per division`}<select className="field-control" value={settings.perDivision ?? ''} onChange={event => change({ perDivision: Number(event.target.value) || null })}>
      <option value="">Auto</option>
      {scaleSteps(signal, settings.perDivision).map(step => <option key={step} value={step}>{quantity(step, unit, units)}</option>)}
    </select></label>
    {channel.trace.startsWith('i:') && <p className="muted">Positive: from the board into the part.</p>}
    <NumberField key={channel.trace} label={`Offset (${unit}), the value in the middle`} unit={unit} value={settings.offset} placeholder="Auto" onChange={offset => change({ offset })} onClear={() => change({ offset: null })} />
    {units.isTime && <label className="field-label">Bandwidth limit<select className="field-control" value={settings.bandwidthHz ?? ''} onChange={event => change({ bandwidthHz: Number(event.target.value) || null })}>
      <option value="">Off</option>
      {BANDWIDTHS.map(hertz => <option key={hertz} value={hertz}>{formatSi(hertz, 'Hz')}</option>)}
    </select></label>}
    <div className="toolbar" data-scope-channels-toolbar>
      <button type="button" className="btn" data-variant="secondary" onClick={() => onSetup(toggleChannel(setup, number))}>{channel.shown ? 'Hide' : 'Show'}</button>
      <button type="button" className="btn" data-variant="secondary" onClick={() => onRemove(number)}>Remove</button>
    </div>
  </div>
}

const SCALE_STEPS = 12

/** From steps that make the signal small to steps that show a hundredth of it. */
function scaleSteps(signal: ScopeSignal | undefined, inUse: number | null): number[] {
  const steps = new Set(inUse === null ? [] : [inUse])
  if (signal) {
    const [low, high] = valueRange(signal.values)
    let step = stepAbove(stepAbove(Math.max(high - low, Math.abs(high) / 1000) || 1))
    for (let index = 0; index < SCALE_STEPS; index++, step = stepBelow(step)) steps.add(step)
  }
  return [...steps].sort((a, b) => a - b)
}

type NumberFieldProps = { label: string; unit: string; value: number | null; placeholder?: string; onChange: (value: number) => void; onClear?: () => void }

/** A number with an optional prefix, such as 600m. An unfinished one stays in the field and changes nothing. */
export function NumberField({ label, unit, value, placeholder, onChange, onClear }: NumberFieldProps) {
  const id = useId()
  const [draft, setDraft] = useState<string | null>(null)
  const isWrong = draft !== null && !(onClear && !draft.trim()) && parseQuantity(draft, unit, 0) === null
  function type(text: string) {
    setDraft(text)
    const number = parseQuantity(text, unit, 0)
    if (number !== null) onChange(number)
    else if (!text.trim()) onClear?.()
  }
  return <label className="field-label">{label}
    <input className="field-control" type="text" autoComplete="off" value={draft ?? value ?? ''} placeholder={placeholder} aria-invalid={isWrong} aria-describedby={isWrong ? id : undefined}
      onChange={event => type(event.target.value)} onBlur={() => { if (!isWrong) setDraft(null) }} />
    {isWrong && <span id={id} className="lab-field-error">Enter a number.</span>}
  </label>
}
