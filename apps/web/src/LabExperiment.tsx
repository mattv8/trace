import { useState } from 'react'
import { injectablePins, type FirmwareRun } from './firmwareLive'
import { formatFirmwarePin, isPortNamedTarget } from './firmwarePins'

type Props = { run: FirmwareRun; pins: Record<string, string>; current: boolean; canWrite: boolean; unavailable: string; interactive: boolean; busy: boolean; notice: string; problem: string; onStart(): void; onInject(gpio: number, level: 0 | 1): void }

/** The pin, then its net name unless that name only repeats the pin (as pinLabels drops it). */
function pinOptionText(target: string, gpio: number, net: string | undefined): string {
  const pin = isPortNamedTarget(target) ? formatFirmwarePin(target, gpio) : String(gpio)
  return net && net !== formatFirmwarePin(target, gpio) ? `${pin} ${net}` : pin
}

export function LabExperiment({ run, pins, current, canWrite, unavailable, interactive, busy, notice, problem, onStart, onInject }: Props) {
  const [pin, setPin] = useState('')
  if (run.kind !== 'qualification' && run.kind !== 'experiment') return null
  const freePins = injectablePins(run).map(String)
  const startReason = !canWrite ? 'Write access is required.' : !current ? 'Switch to the latest revision.' : unavailable
  const injectionReason = !canWrite ? 'Write access is required.' : !current ? 'Switch to the latest revision.' : run.status !== 'running' ? 'The experiment must be running.' : !freePins.length ? 'No injectable pins are available.' : !freePins.includes(pin) ? 'Select an injectable pin.' : busy ? 'A request is in progress.' : ''
  return <details id="firmware-experiment" className="details-panel" open={run.kind === 'experiment' && run.status === 'running' || undefined}>
    <summary>Experiment</summary>
    <div className="details-panel-body">
    <p>{interactive ? 'An experiment repeats this run and lets you drive free pins by hand.' : 'An experiment repeats this run with scripted inputs only.'} Experiments never qualify manufacturing.</p>
    <button type="button" className="btn" data-variant="secondary" disabled={!!startReason || busy} aria-describedby={startReason ? 'firmware-experiment-reason' : undefined} onClick={onStart}>Start experiment from this run</button>
    {startReason && <p id="firmware-experiment-reason" className="muted">{startReason}</p>}
    {run.kind === 'experiment' && interactive && <section id="firmware-injection">
      <h3>Experiment input</h3>
      <label>Injectable GPIO <select className="field-quiet" value={pin} onChange={event => setPin(event.target.value)}><option value="">Select pin</option>{freePins.map(value => <option key={value} value={value}>{pinOptionText(run.target ?? '', Number(value), pins[value])}</option>)}</select></label>
      <div id="firmware-injection-toolbar" className="toolbar">
        <button className="btn" type="button" disabled={!!injectionReason} onClick={() => onInject(Number(pin), 1)}>Inject high</button>
        <button className="btn" type="button" disabled={!!injectionReason} onClick={() => onInject(Number(pin), 0)}>Inject low</button>
      </div>
      {injectionReason && <p className="muted">{injectionReason}</p>}
      <p aria-live="polite">{notice}</p>
    </section>}
    {problem && <p role="alert">{problem}</p>}
    </div>
  </details>
}
