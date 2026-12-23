import type { ReactNode } from 'react'
import type { HumanIoPart } from './firmwareLive'
import type { IoReading } from './labHumanIo'
import { useHold } from './useHold'
import './LabHumanIo.css'

type Props = {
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
}

function Glyph({ reading }: { reading: IoReading }) {
  const { part, state } = reading
  return <svg className="lab-io-glyph" aria-hidden="true" width="28" height="28" viewBox="0 0 28 28" fill="none" stroke="currentColor" strokeWidth="2">
    {part.kind === 'led' ? <><circle cx="14" cy="12" r="7" fill={state === 'on' ? 'currentColor' : 'none'} /><path d="M10 21h8M11 24h6" /></>
      : part.kind === 'relay' ? <><circle cx="5" cy="20" r="2" /><circle cx="23" cy="20" r="2" />{state === 'on' ? <path d="M7 18h14v4H7z" fill="currentColor" /> : <path d="M7 20l13-8" />}</>
        : <><path d="M5 20h18M8 20v-7h12v7M14 4v8" /><path d={state === 'on' ? 'M9 12h10' : 'M9 7h10'} /></>}
    {(state === 'unknown' || state === 'untraced') && <path d="M4 26h20" strokeDasharray="3 2" />}
  </svg>
}

function HoldButton({ part, held, reason, onPress, onRelease }: {
  part: HumanIoPart; held: boolean; reason: string
  onPress(part: HumanIoPart): void; onRelease(ref: string): void
}) {
  const hold = useHold<HTMLButtonElement>({ part, reason, onPress, onRelease })
  const description = `lab-io-reason-${part.ref}`
  return <>
    <button type="button" className="btn lab-io-press" data-variant="secondary" aria-pressed={held} aria-label={`Press ${part.label || part.ref}`}
      aria-disabled={reason ? true : undefined} aria-describedby={reason ? description : undefined}
      {...hold}>{held ? 'Holding' : 'Press'} {part.label || part.ref}</button>
    {(reason || part.strap) && <span id={description} className="muted">{[reason, part.strap ? "Can't be held at power-on." : ''].filter(Boolean).join(' ')}</span>}
  </>
}

export function LabHumanIo({ readings, live, pressed, blocked, onPress, onRelease, restart, board, view, onView, problem }: Props) {
  return <section id="lab-io" className="panel" aria-labelledby="lab-io-title">
    <div className="lab-io-head">
      <h3 id="lab-io-title" className="section-title">Lamps, buttons and relays</h3>
      <div className="segmented" role="group" aria-label="Lamps view">
        <button type="button" aria-pressed={view === 'tiles'} onClick={() => onView('tiles')}>Tiles</button>
        <button type="button" aria-pressed={view === 'board'} onClick={() => onView('board')}>Board</button>
      </div>
    </div>
    {view === 'board' ? (board ?? <p>No board render for this revision. Update renders to see the parts on the board.</p>) : <>
      {readings.length ? <>
        <ul className="lab-io-tiles">{readings.map(reading => {
          const { part, state, word, line } = reading
          return <li key={part.ref} className="lab-io-tile" data-io-ref={part.ref} data-io-kind={part.kind} data-io-state={state}>
            <Glyph reading={reading} />
            <div><span className="mono">{part.ref}</span> {part.label}</div>
            {word && <span className={state === 'untraced' ? 'badge' : 'lab-io-state'}>{word}</span>}
            <span className="muted">{line}</span>
            {live && part.kind === 'button' && part.traced && <HoldButton part={part} held={pressed.has(part.ref)} reason={blocked(part)} onPress={onPress} onRelease={onRelease} />}
            {part.kind === 'reset' && restart && <button type="button" className="btn" data-variant="secondary" aria-disabled={!restart.available || undefined} onClick={() => { if (restart.available) restart.run() }}>Restart</button>}
            {!live && part.kind === 'button' && part.traced && part.strap && <span className="muted">Can't be held at power-on.</span>}
          </li>
        })}</ul>
        <p className="muted">{!live && readings.some(({ part }) => part.kind === 'button' || part.kind === 'reset') && 'Buttons work while the device is on. '}{live ? 'Shown about 1 s behind the device.' : 'Follows the time axis below.'} Displays, buzzers and addressable LEDs aren't shown.</p>
      </> : <p>No lamps, buttons or relays found that connect to a pin.</p>}
      {!readings.length && <p className="muted">Displays, buzzers and addressable LEDs aren't shown.</p>}
    </>}
    {problem && <p role="alert">{problem}</p>}
  </section>
}
