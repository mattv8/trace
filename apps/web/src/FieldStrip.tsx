import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type KeyboardEvent } from 'react'
import type { FieldSamples } from './fieldApi'
import { axisPosition } from './fieldData'
import { fieldResults, heightText, legendGradient, peakRange, readFieldColours, type FieldGround, type FieldPicture } from './fieldPicture'
import { FieldStatus } from './FieldStatus'
import { announcement, endedAtLimit, isComing, limitedText, spokenNext, statusLine, threeDigits, type Heard } from './fieldTexts'
import { stepTarget, timeParts, timeText, wavePath, type TimeRange } from './fieldTime'
import { formatSi } from './labScope'
import { useTheme } from './theme'
import { useFieldPicture } from './useFieldPicture'
import type { FieldTab, FieldView } from './useFieldView'
import './FieldStrip.css'

export interface FieldStripProps {
  field: FieldView
  tab: FieldTab
  selectedNet: string
  /** Decides the status text: viewers cannot start a calculation. */
  canRun?: boolean
  /** Opens Visualization in the inspector, where the result is chosen. */
  onOpenResults: () => void
  /** What the shown board lies on, for the grey of idle copper. */
  ground?: FieldGround
}

export function FieldStrip({ field, tab, selectedNet, canRun = false, onOpenResults, ground = tab === '3D' ? 'model' : 'canvas' }: FieldStripProps) {
  if (!field.result) return null
  if (!field.shownIn(tab)) return field.shown && tab !== 'Lab' ? <ResultsOffer label={field.result.label} onShow={() => field.setShownIn(tab, true)} /> : null
  return <ShownStrip field={field} tab={tab} selectedNet={selectedNet} canRun={canRun} onOpenResults={onOpenResults} ground={ground} />
}

function ResultsOffer({ label, onShow }: { label: string; onShow: () => void }) {
  return <section id="field-strip" className="field-strip" data-offer aria-label="Simulation result">
    <span>Results available: {label}</span>
    <button id="field-show" type="button" className="btn" data-variant="link" onClick={onShow}>Show</button>
  </section>
}

function ShownStrip({ field, tab, selectedNet, canRun, onOpenResults, ground }: Required<FieldStripProps>) {
  const { shown, quantity, dataFailed } = field
  const picture = useFieldPicture(field, selectedNet)
  const { name } = fieldResults[quantity]
  const analysis = shown?.data?.header.analysis ?? shown?.summary?.analysis
  const reserveControls = !!field.result?.axis && analysis !== 'op' && !!picture?.still
  // Lab's board has the state on a line of its own above this strip, and its scope needs the time before the fields are there.
  const status = tab !== 'Lab' && <div id="field-status"><FieldStatus field={field} canRun={canRun} heir="field-name" /></div>
  return <section id="field-strip" className="field-strip" data-reserve-controls={reserveControls || undefined} aria-label="Simulation result">
    {shown?.data && (shown.isEarlier || dataFailed) && status}
    <div className="field-strip-row" data-field-legend-row>
      {tab === 'Lab'
        ? <span className="field-strip-name">{name}</span>
        : <button id="field-name" type="button" className="field-strip-name" aria-label={`${name}, choose a visualization`} onClick={onOpenResults}>{name}</button>}
      {picture && <Legend picture={picture} field={field} selectedNet={selectedNet} ground={ground} />}
      {dataFailed && field.reason && <span className="field-strip-note">{field.reason}</span>}
    </div>
    {status && !shown?.data
      ? <div className="field-strip-row">{status}</div>
      : <TimeRow field={field} still={picture?.still ?? null} />}
    <Announcer field={field} canRun={canRun} />
  </section>
}

const MISSING = { 'select-net': 'Select a net to see its return path.', 'not-in-result': 'Not in this result.' }

function Legend({ picture, field, selectedNet, ground }: { picture: FieldPicture; field: FieldView; selectedNet: string; ground: FieldGround }) {
  const { resolved } = useTheme()
  const bar = useRef<HTMLSpanElement>(null)
  const { legend, missing, netsWithoutValue: without, data } = picture
  const { header } = data
  const highestHz = header.analysis === 'ac' ? header.limits.highest_hz : null
  // The peak leaves out what is not covered, unless nothing is.
  const isBeyond = () => highestHz !== null && (field.peak ? data.axis.every(value => value > highestHz) : field.clock.get().value > highestHz)
  const isInvalid = useSyncExternalStore(field.clock.subscribe, isBeyond, isBeyond)
  useLayoutEffect(() => {
    if (bar.current) bar.current.style.background = legendGradient(picture, readFieldColours(bar.current, ground))
  }, [picture, resolved, ground])
  if (missing) return <span id="field-legend" className="field-strip-note">{MISSING[missing]}</span>
  const isUndecided = picture.isShared && !selectedNet
  const limited = endedAtLimit(field.shown?.summary ?? null)
  return <div id="field-legend" className="field-legend">
    <LegendEnd full={legend.low} short={legend.short.low} />
    <span className="sr-only"> to </span>
    <span ref={bar} className="field-legend-bar" aria-hidden="true" data-invalid={isInvalid || undefined}>
      {legend.mark && <span className="field-legend-mark" style={{ left: `${legend.mark.at * 100}%` }} />}
    </span>
    <LegendEnd full={legend.high} short={legend.short.high} />
    {legend.mark?.text.endsWith('Ω') && <span className="field-strip-note num">usual {legend.mark.text}</span>}
    {field.shown?.isEarlier && <span className="badge" data-variant="tag" data-status="neutral" data-field-earlier>Earlier fields</span>}
    {limited
      ? <span className="badge" data-variant="tag" data-status="warning" data-field-limited="true" data-limited-by={limited.limitedBy}>{limitedText(limited.errorPct)}</span>
      : picture.approximate && <span className="badge" data-variant="tag" data-status="neutral">Approximate</span>}
    {without.length > 0 && <span className="field-strip-note">No value: {without.length} {without.length === 1 ? 'net' : 'nets'}</span>}
    {legend.short.place && <span className="field-strip-note field-legend-place">{legend.short.place}</span>}
    {picture.quantity === 'electric-stress' && !!picture.heightMm && <span className="field-strip-note field-strip-hint">Field {heightText(picture.heightMm)}</span>}
    {isUndecided && <span className="field-strip-note field-strip-hint" title={MISSING['select-net']}>{MISSING['select-net']}</span>}
    {isInvalid && highestHz !== null && <span className="field-strip-note field-strip-hint">Above {formatSi(threeDigits(highestHz), 'Hz')}: not valid for this board.</span>}
  </div>
}

/** One end of the bar. A narrow strip shows the number alone. */
function LegendEnd({ full, short }: { full: string; short: string }) {
  if (full === short) return <span className="num field-legend-end">{full}</span>
  return <>
    <span className="num field-legend-end field-legend-full">{full}</span>
    <span className="num field-legend-end field-legend-short">{short}</span>
  </>
}

/** The whole record of channel 1, drawn behind the time control. Its samples are the steps of the control. */
export function useFirstChannel({ channels, trace, result, shown }: Pick<FieldView, 'channels' | 'trace' | 'result' | 'shown'>): FieldSamples | null {
  const id = channels.find(channel => channel.number === 1 && channel.shown && !channel.trace.startsWith('diff:'))?.trace
  const isCalculated = !!id && /^[be]:/.test(id)
  const source = isCalculated ? shown?.data : null
  const key = `${result?.id} ${isCalculated ? shown?.id : ''} ${id}`
  const [loaded, setLoaded] = useState<{ key: string; trace: FieldView['trace']; samples: FieldSamples } | null>(null)
  useEffect(() => {
    if (!id || (isCalculated && !source)) return
    let active = true
    trace(id).then(samples => { if (active) setLoaded({ key, trace, samples }) }).catch(() => { /* The channel itself says that it failed. */ })
    return () => { active = false }
  }, [trace, id, key, isCalculated, source])
  return loaded?.key === key && loaded.trace === trace ? loaded.samples : null
}

const EVEN_STEPS = 1000
const evenSteps = (from: number, to: number) => Float64Array.from({ length: EVEN_STEPS + 1 }, (_, index) => from + (to - from) * index / EVEN_STEPS)
const valueAt = (axis: Float64Array, position: number) => axis[Math.min(axis.length - 1, Math.max(0, Math.round(position)))]

function useTimeAxis(field: FieldView, wave: FieldSamples | null): { samples: Float64Array; range: TimeRange } | null {
  const { result, shown } = field
  const data = shown?.data, summary = shown?.summary
  const axis = result?.axis ?? null
  return useMemo(() => {
    if (!axis) return null
    const samples = wave?.x ?? data?.axis ?? evenSteps(axis.from, axis.to)
    const analysis = data?.header.analysis ?? summary?.analysis ?? (axis.unit === 'Hz' ? 'ac' : axis.unit === 's' ? 'tran' : 'dc')
    return { samples, range: { analysis, ...axis } }
  }, [axis, wave, data, summary])
}

function TimeRow({ field, still }: { field: FieldView; still: string | null }) {
  const wave = useFirstChannel(field)
  const time = useTimeAxis(field, wave)
  if (still || !time || time.range.analysis === 'op') return null
  return <div className="field-strip-row" data-field-controls-row>
    <TimeControl field={field} samples={time.samples} range={time.range} wave={wave} />
  </div>
}

function TimeControl({ field, samples, range, wave }: { field: FieldView; samples: Float64Array; range: TimeRange; wave: FieldSamples | null }) {
  const { clock, peak } = field
  const slider = useRef<HTMLInputElement>(null)
  const text = useRef<HTMLSpanElement>(null)
  const isPlaying = useSyncExternalStore(clock.subscribe, () => clock.get().playing, () => clock.get().playing)
  const path = useMemo(() => wave ? wavePath(wave) : '', [wave])
  const last = samples.length - 1
  const position = () => axisPosition(samples, clock.get().value)
  const shown = timeParts(range, clock.get())
  const peakText = `Highest ${peakRange(field.shown?.data ?? null)}`

  // The clock changes up to 60 times a second, so it writes to the elements and not through React.
  useLayoutEffect(() => {
    const show = () => {
      if (!slider.current || !text.current) return
      const now = timeText(range, clock.get())
      slider.current.value = String(position())
      if (!peak) text.current.textContent = timeParts(range, clock.get()).now
      slider.current.setAttribute('aria-valuetext', peak ? peakText : clock.get().playing ? 'Playing' : now)
    }
    show()
    return clock.subscribe(show)
  })

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.ctrlKey || event.metaKey || event.altKey) return
    const target = event.key === ' ' ? null : stepTarget(event, position(), last)
    if (event.key === ' ') togglePlay()
    else if (target === null) return
    else clock.set(samples[target])
    event.preventDefault()
  }
  const togglePlay = () => isPlaying ? clock.pause() : clock.play()

  return <>
    <button id="field-play" type="button" className="icon-btn" aria-label={isPlaying ? 'Pause' : 'Play'} disabled={peak} onClick={togglePlay}>
      <svg aria-hidden="true" viewBox="0 0 16 16" fill="currentColor"><path d={isPlaying ? 'M4 3h3v10H4zM9 3h3v10H9z' : 'M5 3l8 5-8 5z'} /></svg>
    </button>
    <div className="field-strip-time">
      {path && <svg aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none"><path d={path} /></svg>}
      <input ref={slider} id="field-time" type="range" min={0} max={last} step="any" defaultValue={position()} disabled={peak}
        aria-label={range.analysis === 'ac' ? 'Frequency' : range.analysis === 'dc' ? 'Swept value' : 'Time'}
        onKeyDown={onKeyDown} onChange={event => clock.set(valueAt(samples, Number(event.target.value)))} />
    </div>
    <span className="field-strip-text" data-long={range.analysis !== 'tran' || undefined}>
      <span ref={text}>{peak ? peakText : shown.now}</span>{!peak && <span className="field-strip-whole">{shown.whole}</span>}</span>
    <button id="field-peak" type="button" className="icon-btn" aria-label="Peak over run" title="Peak over run" aria-pressed={peak}
      onClick={() => { clock.pause(); field.setPeak(!peak) }}>
      <svg aria-hidden="true" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5"><path d="M2 3h12M2 13l4-3 2-5 2 5 4 3" /></svg><span>Peak over run</span>
    </button>
  </>
}

export function heard(field: FieldView, canRun: boolean): Heard {
  const { result, state, shown, clock, place } = field
  const data = shown?.data, summary = shown?.summary
  const places = data?.header.places ?? summary?.places
  const analysis = data?.header.analysis ?? 'tran'
  return {
    result: result?.id ?? '', state: isComing(field) ? 'calculating' : state, status: statusLine(field, { canRun }).text, dataFailed: field.dataFailed, name: fieldResults[field.quantity].name,
    place: places?.find(item => item.id === place)?.text ?? null, channels: field.channels, tracesReady: field.tracesState === 'ready',
    playing: clock.get().playing, time: result?.axis ? timeText({ analysis, ...result.axis }, clock.get()) : '',
  }
}

function Announcer({ field, canRun }: { field: FieldView; canRun: boolean }) {
  const { clock } = field
  const isPlaying = useSyncExternalStore(clock.subscribe, () => clock.get().playing, () => clock.get().playing)
  const before = useRef<Heard>(undefined)
  const [spoken, setSpoken] = useState('')
  useEffect(() => {
    const now = heard(field, canRun)
    const text = before.current && announcement(before.current, now)
    before.current = now
    if (text) setSpoken(last => spokenNext(last, text))
  }, [field, canRun, isPlaying])
  return <div id="field-announce" className="sr-only" aria-live="polite">{spoken}</div>
}
