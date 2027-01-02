import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import type { HumanIoPart } from './firmwareLive'
import type { IoReading } from './labHumanIo'
import { formatScaledVoltage } from './labPins'
import { useHold } from './useHold'
import './LabHumanIo.css'
import { formatFirmwarePin } from './firmwarePins'

type Props = {
  target?: string
  readings: IoReading[]
  live: boolean
  pressed: ReadonlySet<string>
  blocked(part: HumanIoPart): string
  onPress(part: HumanIoPart): void
  onRelease(ref: string): void
  restart?: { available: boolean; run(): void }
  board: ReactNode | null
  view: 'tiles' | 'board'
  onView(view: 'tiles' | 'board'): void
  problem: string
  injectableAnalog?: ReadonlySet<number> | number[]
  onAnalog?(part: HumanIoPart, mv: number): void
  onDragAnalog?(state: { pin: number; mv: number } | null): void
  linkedGpios?: ReadonlySet<number>
  onHoverGpio?(gpio: number | null): void
}

function Glyph({ reading }: { reading: IoReading }) {
  const { part, state } = reading
  return <svg className="lab-io-glyph" data-led-color={part.kind === 'led' ? part.color ?? 'amber' : undefined} aria-hidden="true" width="28" height="28" viewBox="0 0 28 28" fill="none" stroke="currentColor" strokeWidth="2">
    {part.kind === 'led' ? <>{state === 'on' && <><circle cx="14" cy="13" r="10" className="lab-io-halo" /><path d="M14 0v3M3 3l2 2M25 3l-2 2M0 13h3M25 13h3" /></>}<circle cx="14" cy="13" r="6" fill={state === 'on' ? 'currentColor' : 'none'} /><path d="M10 22h8M11 25h6" /></>
      : part.kind === 'relay' ? <><circle cx="5" cy="20" r="2" /><circle cx="23" cy="20" r="2" />{state === 'on' ? <path d="M7 18h14v4H7z" fill="currentColor" /> : <path d="M7 20l13-8" />}</>
        : <><path d="M5 20h18M8 20v-7h12v7M14 4v8" /><path d={state === 'on' ? 'M9 12h10' : 'M9 7h10'} /></>}
    {state === 'unknown' && <path d="M4 26h20" strokeDasharray="3 2" />}
  </svg>
}

function HoldButton({ reading, held, reason, onPress, onRelease }: {
  reading: IoReading; held: boolean; reason: string
  onPress(part: HumanIoPart): void; onRelease(ref: string): void
}) {
  const { part } = reading
  const hold = useHold<HTMLButtonElement>({ part, reason, onPress, onRelease })
  const noteId = `lab-io-reason-${part.ref}`
  const note = [reason, part.strap ? "Can't be held at power-on." : ''].filter(Boolean).join(' ')
  return <>
    <button type="button" className="lab-io-tile" data-io-control="press" aria-label={`Press ${part.label || part.ref}`}
      aria-pressed={held} aria-disabled={reason ? true : undefined} aria-describedby={note ? noteId : undefined} {...hold}>
      <Glyph reading={reading} /><span><span className="mono">{part.ref}</span> {part.label}</span>
      <span className="lab-io-state">{held ? 'Holding' : 'Press'}</span><span className="muted">Chip: {reading.word.toLowerCase()}</span>
    </button>
    {note && <p id={noteId} className="lab-io-note muted">{note}</p>}
  </>
}

const ANALOG_INTERVAL_MS = 100
const ANALOG_SETTLE_MS = 1500
const MAX_MV = 3300

function presets(part: HumanIoPart): [string, number][] {
  if (part.analog_kind === 'divider' && /BAT/i.test(part.scale?.source_net ?? '') && part.scale && part.scale.factor > 0) {
    const voltage = (mv: number) => Math.min(MAX_MV, Math.max(0, Math.round(mv / (part.scale!.factor * 1000))))
    return [['Empty', voltage(3400)], ['Nominal', voltage(3900)], ['Full', voltage(4200)]]
  }
  if (part.analog_kind === 'pot') return [['0%', 0], ['50%', 1650], ['100%', 3300]]
  if (part.analog_kind === 'cc') return [['Open', 0], ['Default', 420], ['1.5 A', 940], ['3 A', 1680]]
  return [['0 V', 0], ['1.65 V', 1650], ['3.3 V', 3300]]
}

function AnalogTile({ reading, target = '', injectableAnalog, onAnalog, onDragAnalog }: Pick<Props, 'target' | 'injectableAnalog' | 'onAnalog' | 'onDragAnalog'> & { reading: IoReading }) {
  const { part } = reading
  const sliderId = `lab-io-analog-${part.ref}`
  const noteId = `lab-io-analog-note-${part.ref}`
  const allowed = part.gpio !== null && !!onAnalog && (Array.isArray(injectableAnalog) ? injectableAnalog.includes(part.gpio) : injectableAnalog?.has(part.gpio))
  const [value, setValue] = useState(reading.mv ?? 0)
  const [committed, setCommitted] = useState<number | null>(null)
  const valueRef = useRef(value)
  const dragging = useRef(false)
  const lastSent = useRef(-Infinity)
  const pending = useRef<number | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const settleTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const current = useRef({ part, onAnalog, onDragAnalog, allowed, mv: reading.mv })
  current.current = { part, onAnalog, onDragAnalog, allowed, mv: reading.mv }
  useEffect(() => {
    if (dragging.current) return
    if (committed !== null && reading.mv !== committed) return
    clearTimeout(settleTimer.current)
    if (committed !== null) setCommitted(null)
    setValue(reading.mv ?? 0)
  }, [reading.mv, committed])
  useEffect(() => {
    if (allowed) return
    clearTimeout(timer.current)
    timer.current = undefined
    pending.current = null
    if (dragging.current) { dragging.current = false; current.current.onDragAnalog?.(null) }
  }, [allowed])
  useEffect(() => () => {
    clearTimeout(timer.current)
    clearTimeout(settleTimer.current)
    if (pending.current !== null && current.current.allowed) current.current.onAnalog?.(current.current.part, pending.current)
    if (dragging.current) current.current.onDragAnalog?.(null)
  }, [])
  function send() {
    timer.current = undefined
    if (pending.current === null) return
    current.current.onAnalog?.(current.current.part, pending.current)
    pending.current = null
    lastSent.current = Date.now()
  }
  function queue(mv: number) {
    pending.current = mv
    const wait = Math.max(0, ANALOG_INTERVAL_MS - (Date.now() - lastSent.current))
    if (wait === 0) { clearTimeout(timer.current); send() }
    else if (timer.current === undefined) timer.current = setTimeout(send, wait)
  }
  function change(mv: number) {
    if (!allowed || part.gpio === null) return
    dragging.current = true
    clearTimeout(settleTimer.current)
    valueRef.current = mv
    setValue(mv)
    onDragAnalog?.({ pin: part.gpio, mv })
    queue(mv)
  }
  function finish() {
    if (!dragging.current) return
    dragging.current = false
    onDragAnalog?.(null)
    const mv = valueRef.current
    setCommitted(mv)
    clearTimeout(settleTimer.current)
    settleTimer.current = setTimeout(() => {
      setCommitted(null)
      setValue(current.current.mv ?? 0)
    }, ANALOG_SETTLE_MS)
  }
  const scaled = formatScaledVoltage(value, part.scale)
  return <>
    <div className="lab-io-analog-card" data-io-control="analog" style={{ '--lane-color': `var(--scope-${reading.scopeIndex ?? 1})` } as CSSProperties}>
      <span className="lab-io-swatch" />
      <label htmlFor={sliderId}><span className="mono">{part.ref}</span> {part.label}</label>
      <output htmlFor={sliderId}>{scaled && `${scaled} `}{value} mV</output>
      {committed !== null && reading.mv !== committed && <span className="muted">Setting…</span>}
      <input className="lab-io-slider" id={sliderId} type="range" min="0" max="3300" step="10" value={value} disabled={!allowed} aria-describedby={!allowed ? noteId : undefined}
        onChange={event => change(Number(event.target.value))} onPointerUp={finish} onPointerCancel={finish} onKeyUp={finish} onBlur={finish} />
      <div className="segmented" role="group" aria-label={`${part.label || part.ref} presets`}>
        {presets(part).map(([label, mv]) => <button type="button" key={label} disabled={!allowed} aria-pressed={value === mv} onClick={() => { change(mv); finish() }}>{label}</button>)}
      </div>
    </div>
    {!allowed && <p id={noteId} className="lab-io-note muted">{part.gpio === null ? 'This input is not connected to a GPIO.' : !onAnalog ? 'Analog control is unavailable for this session.' : `${formatFirmwarePin(target, part.gpio)} is not available for analog input.`}</p>}
  </>
}

function Readout({ reading }: { reading: IoReading }) {
  const { part, word, line, mv, scaled } = reading
  return <div className="lab-io-readout">
    {part.kind !== 'analog' && <Glyph reading={reading} />}
    <div className="lab-io-readout-body">
      <span><span className="mono">{part.ref}</span> {part.label}</span>
      <span className="lab-io-state">{part.kind === 'analog' && mv !== undefined ? `${scaled ? `${scaled} ` : ''}${mv} mV` : part.kind === 'reset' ? 'Reset' : word}</span>
      {line && <span className="muted">{line}</span>}
      {part.kind === 'button' && part.strap && <span className="muted">Can't be held at power-on.</span>}
    </div>
  </div>
}

export function LabHumanIo({ target, readings, live, pressed, blocked, onPress, onRelease, restart, board, view, onView, problem, injectableAnalog, onAnalog, onDragAnalog, linkedGpios, onHoverGpio }: Props) {
  return <section id="lab-io" className="panel" aria-labelledby="lab-io-title" data-replay={!live || undefined} data-empty={!readings.length || undefined}>
    <div className="lab-io-head">
      <h3 id="lab-io-title" className="section-title">Board I/O</h3>
      <div className="segmented" role="group" aria-label="Board I/O view">
        <button type="button" aria-pressed={view === 'tiles'} onClick={() => onView('tiles')}>Tiles</button>
        <button type="button" aria-pressed={view === 'board'} onClick={() => onView('board')}>Board</button>
      </div>
    </div>
    {view === 'board' ? (board ?? <p>No board render for this revision. Update renders to see the parts on the board.</p>) : <>
      {readings.length ? <>
        <ul id="lab-io-tile-list" className="lab-io-tiles">{readings.map(reading => {
          const { part, state } = reading
          const noteId = `lab-io-restart-${part.ref}`
          return <li key={part.ref} className="lab-io-cell" data-io-ref={part.ref} data-io-kind={part.kind} data-io-state={state} data-linked={part.gpio !== null && linkedGpios?.has(part.gpio) ? 'true' : undefined}
            onMouseEnter={() => { if (part.gpio !== null) onHoverGpio?.(part.gpio) }} onMouseLeave={() => onHoverGpio?.(null)}
            onFocus={() => { if (part.gpio !== null) onHoverGpio?.(part.gpio) }} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) onHoverGpio?.(null) }}>
            {part.kind === 'reset' && restart ? <><button type="button" className="lab-io-tile" data-io-control="restart" aria-label="Restart" aria-disabled={!restart.available || undefined} aria-describedby={noteId} onClick={() => { if (restart.available) restart.run() }}>
              <Glyph reading={reading} /><span><span className="mono">{part.ref}</span> {part.label}</span><span className="lab-io-state">Restart</span>
            </button><p id={noteId} className="lab-io-note muted">{reading.line}</p></>
              : live && part.kind === 'button' ? <HoldButton reading={reading} held={pressed.has(part.ref)} reason={blocked(part)} onPress={onPress} onRelease={onRelease} />
                : live && part.kind === 'analog' ? <AnalogTile target={target} reading={reading} injectableAnalog={injectableAnalog} onAnalog={onAnalog} onDragAnalog={onDragAnalog} />
                  : <Readout reading={reading} />}
          </li>
        })}</ul>
        <p className="muted">{live ? 'Shown about 1 s behind the device.' : 'Follows the replay time in Pins.'} Displays, buzzers and addressable LEDs aren't shown.</p>
      </> : <p>No lamps, buttons, relays or analog inputs found that connect to a pin.</p>}
      {!readings.length && <p className="muted">Displays, buzzers and addressable LEDs aren't shown.</p>}
    </>}
    {problem && <p role="alert">{problem}</p>}
  </section>
}
