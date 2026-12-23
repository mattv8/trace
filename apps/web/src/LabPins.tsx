import { useEffect, useRef, useState } from 'react'
import { waveformPath } from './firmwareLive'
import { analogPath, buildLanes, eventTimes, levelWord, LANE_WORDS, nextTime, previousTime, seconds, ticks, voltageAt, type PinEvent, type PinLabel, type PinLevel } from './labPins'
import './LabPins.css'

type Props = {
  events: PinEvent[]
  endNs: number
  nowNs?: number
  live: boolean
  position: number | null
  onPosition(next: number | null): void
  labels: Record<string, PinLabel>
}

function traceSegments(events: PinEvent[], untilNs: number): { events: PinEvent[]; style: 'solid' | 'unknown' | 'undriven' }[] {
  if (!events.length) return []
  const held = [...events, { ...events[events.length - 1], at_ns: untilNs }]
  const segments: { events: PinEvent[]; style: 'solid' | 'unknown' | 'undriven' }[] = []
  for (let index = 0; index < held.length - 1; index++) {
    const style = held[index].level === 'Z' ? 'undriven' : held[index].level === 0 || held[index].level === 1 ? 'solid' : 'unknown'
    const last = segments[segments.length - 1]
    if (last?.style === style) last.events.push(held[index + 1])
    else segments.push({ style, events: [held[index], held[index + 1]] })
  }
  return segments
}

export function LabPins({ events, endNs, nowNs, live, position, onPosition, labels }: Props) {
  const [playing, setPlaying] = useState(false)
  const onPositionRef = useRef(onPosition)
  onPositionRef.current = onPosition
  const startRef = useRef(0)
  const shown = live ? nowNs ?? endNs : position ?? endNs
  const axisEnd = Math.max(0, live ? Math.max(endNs, shown) : endNs)
  const shownTime = Math.max(0, Math.min(shown, axisEnd))
  const lanes = buildLanes(events, axisEnd)
  const hidden = lanes.digital.filter(lane => lane.kind === 'gpio' && !lane.events.some(event => event.level === 0 || event.level === 1))
  const digital = lanes.digital.filter(lane => !hidden.includes(lane))
  const hiddenAt = (level: PinLevel) => hidden.filter(lane => lane.events.filter(event => event.at_ns <= shownTime).at(-1)?.level === level).map(lane => `GPIO${lane.gpio}`)
  const joinPins = (pins: string[]) => pins.length < 2 ? pins.join('') : `${pins.slice(0, -1).join(', ')} and ${pins.at(-1)}`
  const visibleLevels = digital.flatMap(lane => lane.events.filter(event => event.at_ns <= shownTime).map(event => event.level))
  const dashed = visibleLevels.some(level => level === 'X' || level === undefined)
  const dotted = visibleLevels.includes('Z')
  const times = eventTimes(events, endNs)
  const marker = 1000 * shownTime / Math.max(1, axisEnd)

  useEffect(() => {
    if (!playing || live) return
    let frame = 0
    let started: number | undefined
    const tick = (timestamp: number) => {
      started ??= timestamp
      const next = Math.min(endNs, startRef.current + (timestamp - started) * 1_000_000)
      onPositionRef.current(next)
      if (next >= endNs) setPlaying(false)
      else frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [playing, live, endNs])

  useEffect(() => {
    if (live) setPlaying(false)
  }, [live])

  function move(time: number) {
    setPlaying(false)
    onPosition(time)
  }

  function togglePlay() {
    if (playing) { setPlaying(false); return }
    startRef.current = shownTime >= endNs ? 0 : shownTime
    if (shownTime >= endNs) onPosition(0)
    if (endNs > 0) setPlaying(true)
  }

  return <section id="firmware-gpio-lanes" className="panel" aria-labelledby="firmware-pins-title">
    <h3 id="firmware-pins-title" className="section-title">Pins</h3>
    <div className="toolbar lab-pin-toolbar">
      {live ? <><span className="badge" data-status="info">Live</span><span>{seconds(shownTime)}</span></> : <>
        <button type="button" className="btn" data-variant="secondary" onClick={togglePlay}>{playing ? 'Pause' : 'Play'}</button>
        <button type="button" className="btn" data-variant="secondary" onClick={() => move(previousTime(times, shownTime))}>Previous event</button>
        <button type="button" className="btn" data-variant="secondary" onClick={() => move(nextTime(times, shownTime, endNs))}>Next event</button>
        <span>{seconds(shownTime)} of {seconds(endNs)}</span>
      </>}
    </div>
    {!live && <div className="lab-pin-axis-row"><input className="lab-pin-slider" type="range" aria-label="Replay time" aria-valuetext={seconds(shownTime)} min="0" max={endNs} value={shownTime} onChange={event => move(Number(event.target.value))} /></div>}
    {!lanes.digital.length && !lanes.analog.length && <p className="empty-state" data-inline>No pin changes recorded.</p>}
    {digital.map(lane => {
      const word = LANE_WORDS[lane.kind] ?? lane.kind
      const visible = lane.events.filter(event => event.at_ns <= shownTime)
      const label = labels[String(lane.gpio)]
      const level = visible.at(-1)?.level as PinLevel | undefined
      return <div className="record-row lab-pin-lane" data-firmware-gpio={lane.key} key={lane.key}>
        <div className="lab-pin-label"><strong>{label?.name || `GPIO${lane.gpio}`}</strong>{label && <span className="mono muted"> GPIO{lane.gpio}</span>}<span className="muted lab-pin-kind">{word}</span></div>
        <span className="lab-pin-value">{levelWord(level, label, lane.kind)}</span>
        <svg className="lab-pin-graph" viewBox="0 0 1000 32" preserveAspectRatio="none" role="img" aria-label={`GPIO ${lane.gpio} ${word}`}>
          {traceSegments(visible, shownTime).map((segment, index) => <path key={index} d={waveformPath(segment.events, axisEnd)} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" strokeDasharray={segment.style === 'unknown' ? '5 3' : segment.style === 'undriven' ? '1 4' : undefined} strokeLinecap={segment.style === 'undriven' ? 'round' : undefined} />)}
          <line x1={marker} x2={marker} y1="0" y2="32" stroke="currentColor" strokeWidth="1" vectorEffect="non-scaling-stroke" />
        </svg>
      </div>
    })}
    {lanes.analog.map(lane => <div className="record-row lab-pin-lane" data-firmware-gpio={lane.key} key={lane.key}>
      <div className="lab-pin-label"><strong>{labels[String(lane.pin)]?.name || `GPIO${lane.pin}`}</strong>{labels[String(lane.pin)] && <span className="mono muted"> GPIO{lane.pin}</span>}<span className="muted lab-pin-kind">Voltage</span></div>
      <span className="lab-pin-value">{voltageAt(events, lane.pin, shownTime) === undefined ? 'Not known' : `${voltageAt(events, lane.pin, shownTime)} mV`}</span>
      <svg className="lab-pin-graph" viewBox="0 0 1000 32" preserveAspectRatio="none" role="img" aria-label={`GPIO ${lane.pin} Voltage`}>
        <path d={analogPath(lane.steps, shownTime, axisEnd)} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" />
        <line x1={marker} x2={marker} y1="0" y2="32" stroke="currentColor" strokeWidth="1" vectorEffect="non-scaling-stroke" />
      </svg>
    </div>)}
    {!!(digital.length || lanes.analog.length) && <div className="lab-pin-axis-row">
      {[5, 3].map(count => <div className={`lab-pin-ticks lab-pin-ticks-${count}`} key={count}>{ticks(axisEnd, count).map((tick, index) => <span key={index}>{tick}</span>)}</div>)}
    </div>}
    <dl id="firmware-readout" className="sr-only">
      <dt>Time</dt><dd>{seconds(shownTime)}</dd>
      {digital.map(lane => {
        const visible = lane.events.filter(event => event.at_ns <= shownTime)
        const value = visible.at(-1)?.level as PinLevel | undefined
        return <div className="lab-pin-reading" key={lane.key}><dt>GPIO {lane.gpio} {LANE_WORDS[lane.kind] ?? lane.kind} {labels[String(lane.gpio)]?.name}</dt><dd>{levelWord(value, labels[String(lane.gpio)], lane.kind)}</dd></div>
      })}
      {lanes.analog.map(lane => {
        const voltage = voltageAt(events, lane.pin, shownTime)
        return <div className="lab-pin-reading" key={lane.key}><dt>GPIO {lane.pin} Voltage {labels[String(lane.pin)]?.name}</dt><dd>{voltage === undefined ? 'Not known' : `${voltage} mV`}</dd></div>
      })}
    </dl>
    {!!hiddenAt('Z').length && <p className="muted">Not driven by the chip: {joinPins(hiddenAt('Z'))}.</p>}
    {!!hiddenAt('X').length && <p className="muted">Level not known: {joinPins(hiddenAt('X'))}.</p>}
    {(dashed || dotted) && <p className="muted">{dashed && 'Dashed: not known.'}{dashed && dotted && ' '}{dotted && 'Dotted: not driven by the chip.'}</p>}
  </section>
}
