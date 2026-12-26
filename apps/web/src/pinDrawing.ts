import { waveformPath, type FirmwareMark } from './firmwareLive'
import { analogPath, type PinEvent } from './labPins'
import { laneKey } from './pinRecord'

type LineStyle = 'solid' | 'unknown' | 'undriven'
type LaneLine = { events: PinEvent[]; style: LineStyle }
export type TimeRange = { fromNs: number; toNs: number }
/** What a lane shows: lines where its level is known, bands where it changes too fast to draw, nothing where nobody looked. */
export type LaneDrawing = { lines: LaneLine[]; busy: TimeRange[] }

const LANE_UNITS = 1000
/** Changes closer than this many pixels are drawn as a band. */
export const NARROWEST_CHANGE_PX = 3
const FEWEST_CHANGES_IN_BAND = 3

function lineStyle(event: PinEvent): LineStyle {
  return event.level === 'Z' ? 'undriven' : event.level === 0 || event.level === 1 || event.mv !== undefined ? 'solid' : 'unknown'
}

function lines(events: PinEvent[], untilNs: number): LaneLine[] {
  if (!events.length) return []
  const held = [...events, { ...events[events.length - 1], at_ns: untilNs }]
  const result: LaneLine[] = []
  for (let index = 0; index < held.length - 1; index++) {
    const style = lineStyle(held[index])
    const last = result[result.length - 1]
    if (last?.style === style) last.events.push(held[index + 1])
    else result.push({ style, events: [held[index], held[index + 1]] })
  }
  return result
}

/** Draws every change of one lane, which are in order, up to a time. */
export function drawEvents(events: PinEvent[], untilNs: number, narrowestNs: number): LaneDrawing {
  const drawing: LaneDrawing = { lines: [], busy: [] }
  let lineStart = 0
  let index = 0
  while (index < events.length) {
    let last = index
    while (last + 1 < events.length && events[last + 1].at_ns - events[last].at_ns < narrowestNs) last++
    const isBand = last - index + 1 >= FEWEST_CHANGES_IN_BAND && events[last].at_ns - events[index].at_ns >= narrowestNs
    if (isBand) {
      drawing.lines.push(...lines(events.slice(lineStart, index), events[index].at_ns))
      drawing.busy.push({ fromNs: events[index].at_ns, toNs: events[last].at_ns })
      lineStart = last
    }
    index = last + 1
  }
  drawing.lines.push(...lines(events.slice(lineStart), untilNs))
  return drawing
}

function sameEvent(one: PinEvent, other: PinEvent): boolean {
  return one.at_ns === other.at_ns && one.level === other.level && one.mv === other.mv
}

/** The last event of every lane at every mark. */
export function eventsAtMarks(marks: FirmwareMark[]): Map<string, (PinEvent | undefined)[]> {
  const lanes = new Map<string, (PinEvent | undefined)[]>()
  marks.forEach((mark, index) => {
    for (const event of mark.state) {
      const key = laneKey(event)
      const lane = lanes.get(key) ?? Array<PinEvent | undefined>(marks.length).fill(undefined)
      lane[index] = event
      lanes.set(key, lane)
    }
  })
  return lanes
}

/**
 * Draws one lane from what held at the marks. Between two marks only this is known: the level of the first until
 * something changes, and the last change before the second. So a level at a mark is never drawn on to the next, unless
 * nothing changed.
 */
export function drawMarks(marks: FirmwareMark[], atMarks: (PinEvent | undefined)[], narrowestNs: number): LaneDrawing {
  const pieces: (TimeRange & { event?: PinEvent })[] = []
  for (let index = 1; index < marks.length; index++) {
    const from = marks[index - 1].at_ns
    const to = marks[index].at_ns
    const before = atMarks[index - 1]
    const after = atMarks[index]
    if (!after) continue
    if (before && sameEvent(before, after)) {
      const line = pieces[pieces.length - 1]
      if (line?.event) line.toNs = to
      else pieces.push({ fromNs: from, toNs: to, event: after })
      continue
    }
    const since = Math.max(from, after.at_ns)
    if (since > from) addBand(pieces, { fromNs: from, toNs: since }, narrowestNs)
    pieces.push({ fromNs: since, toNs: to, event: after })
  }
  return {
    busy: pieces.filter(piece => !piece.event),
    lines: pieces.flatMap(({ event, fromNs, toNs }) => event ? [{ style: lineStyle(event), events: [{ ...event, at_ns: fromNs }, { ...event, at_ns: toNs }] }] : []),
  }
}

/** Joins the band with the one before if the line between them is too short to see. */
function addBand(pieces: (TimeRange & { event?: PinEvent })[], band: TimeRange, narrowestNs: number): void {
  let previous = pieces.length - 1
  while (previous >= 0 && pieces[previous].event) previous--
  if (previous >= 0 && band.fromNs - pieces[previous].toNs < narrowestNs) {
    pieces.length = previous + 1
    pieces[previous].toNs = band.toNs
  } else pieces.push(band)
}

function shifted(events: PinEvent[], fromNs: number): PinEvent[] {
  return fromNs ? events.map(event => ({ ...event, at_ns: event.at_ns - fromNs })) : events
}

export function digitalPath(line: LaneLine, { fromNs, toNs }: TimeRange): string {
  return waveformPath(shifted(line.events, fromNs), toNs - fromNs)
}

export function voltagePath(line: LaneLine, { fromNs, toNs }: TimeRange): string {
  const steps = shifted(line.events.slice(0, -1), fromNs).flatMap(({ at_ns, mv }) => mv === undefined ? [] : [{ at_ns, mv }])
  return analogPath(steps, line.events[line.events.length - 1].at_ns - fromNs, toNs - fromNs)
}

export function laneX(ns: number, { fromNs, toNs }: TimeRange): number {
  return Math.max(0, Math.min(LANE_UNITS, LANE_UNITS * (ns - fromNs) / Math.max(1, toNs - fromNs)))
}
