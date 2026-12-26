import { ringRadii, toBoard, toScreen, withoutOverlap, type BoardView } from './boardView'
import type { FieldChannel } from './fieldApi'
import type { FieldConnection, FieldHeader, FieldPad, FieldPlace, Point } from './fieldData'
import { labelledPieces, type FieldPicture } from './fieldPicture'
import type { FieldView } from './useFieldView'

export interface RingMark { key: string; at: Point; radius: number }
export interface FlagMark { number: FieldChannel['number']; trace: string; at: Point }
export interface ConnectionMark { id: string; at: Point; path: string; isGenerator: boolean }
export interface LabelMark { key: string; at: Point; text: string; order: number; repeats: string }

const RING_PX = 8
const RING_MM = 0.72
const LEAST_RING_PX = 3
const MOST_RING_PX = 10
const FLAG_ASIDE_PX = 13
const FLAG_ABOVE_PX = 20
const FLAG_HEIGHT_PX = 17
const TRIANGLE_PX = 5
const LABEL_FRONT_PX = -13
const LABEL_BEHIND_PX = 24
const LEAST_PIECE_PX = 24
const REPEAT_PX = 260

/** A board with more pads to probe shows only the rings that the person asked for. */
const MOST_FREE_RINGS = 12

/** What the person has chosen by hand, and the pad they point at. */
export interface RingChoice {
  channels: FieldChannel[]
  place: string | null
  part: string
  net: string
  /** Under the pointer, or considered in another control. */
  pointed: string | null
}

const isEndOf = (place: FieldPlace | undefined, pad: FieldPad) =>
  [place?.from, place?.to].some(end => end && end.ref === pad.ref && end.pad === pad.pad)

/** The pads with a gold ring, as "J2.1". Up to twelve that can be probed all have one. */
export function ringedPads({ pads, connections, places }: Pick<FieldHeader, 'pads' | 'connections' | 'places'>, choice: RingChoice): Set<string> {
  const returns = returnNets(connections, pads)
  const free = pads.filter(pad => !returns.has(pad.net))
  const probed = new Set(choice.channels.filter(channel => channel.shown).map(channel => channel.trace.slice(2)))
  const place = places.find(item => item.id === choice.place)
  const ringed = free.length <= MOST_FREE_RINGS ? free
    : free.filter(pad => probed.has(padKey(pad)) || isEndOf(place, pad) || pad.ref === choice.part || pad.net === choice.net)
  return new Set([...ringed.map(padKey), ...(choice.pointed ? [choice.pointed] : [])])
}

/** Nets that only take current back. Their pads carry no ring, but can be probed. */
export function returnNets(connections: FieldConnection[], pads: FieldPad[]): Set<string> {
  const pins = new Set(connections.flatMap(connection => connection.return_pads.map(pin => pin.join('.'))))
  return new Set(pads.filter(pad => pins.has(`${pad.ref}.${pad.pad}`)).map(pad => pad.net))
}

const ringRadius = ({ scale }: BoardView) => Math.min(MOST_RING_PX, Math.max(RING_PX, RING_MM * scale))
export const padKey = ({ ref, pad }: { ref: string; pad: string }) => `${ref}.${pad}`
const isInside = ({ width, height }: BoardView, [x, y]: Point) => x > -50 && y > -50 && x < width + 50 && y < height + 50

export function padRings(pads: FieldPad[], ringed: Set<string>, view: BoardView): RingMark[] {
  const shown = pads.filter(pad => ringed.has(padKey(pad)))
  const points = shown.map(pad => toScreen(view, pad.at_mm))
  const radii = ringRadii(points, ringRadius(view), LEAST_RING_PX)
  return shown.map((pad, index) => ({ key: padKey(pad), at: points[index], radius: radii[index] })).filter(ring => isInside(view, ring.at))
}

/** Where a channel looks at the board, or null for a difference of two channels. */
export function channelPlace(trace: string, pads: FieldPad[]): Point | null {
  if (/^[be]:/.test(trace)) {
    const [x, y] = trace.slice(2).split(',').map(Number)
    return [x, y]
  }
  return pads.find(pad => padKey(pad) === trace.slice(2))?.at_mm ?? null
}

/** Flags stand above their pad, towards the nearer end of the canvas, stacked when a pad has several. */
export function channelFlags(channels: FieldChannel[], pads: FieldPad[], view: BoardView, middle: number): FlagMark[] {
  const stacked = new Map<string, number>()
  return channels.flatMap(({ number, trace, shown }) => {
    const place = shown ? channelPlace(trace, pads) : null
    if (!place) return []
    const key = place.join()
    const below = stacked.get(key) ?? 0
    stacked.set(key, below + 1)
    const [x, y] = toScreen(view, place)
    return [{ number, trace, at: [x + (x > middle ? FLAG_ASIDE_PX : -FLAG_ASIDE_PX), y - FLAG_ABOVE_PX - below * FLAG_HEIGHT_PX] as Point }]
  })
}

/** A triangle beside the pad: towards it where current enters the board, away from it where current leaves. */
export function connectionMarks(connections: FieldConnection[], pads: FieldPad[], view: BoardView, middle: number): ConnectionMark[] {
  return connections.flatMap(({ id, kind, pads: pins }) => {
    const pad = pads.find(item => pins.some(([ref, name]) => item.ref === ref && item.pad === name))
    if (!pad) return []
    const [x, y] = toScreen(view, pad.at_mm)
    const outward = x > middle ? 1 : -1
    const near = x + outward * (ringRadius(view) + 3), far = near + outward * TRIANGLE_PX * 1.6
    const [tip, base] = kind === 'load' ? [far, near] : [near, far]
    return [{
      id, at: [far, y] as Point, isGenerator: kind === 'generator',
      path: `M${tip} ${y}L${base} ${y - TRIANGLE_PX}L${base} ${y + TRIANGLE_PX}Z`,
    }]
  })
}

/** Impedance values on the longest pieces that have room, or on the most unusual ones where only some have a label. The same value of a net stands again only farther along. */
export function impedanceLabels(picture: Pick<FieldPicture, 'pieces' | 'impedanceNet'>, layers: string[], view: BoardView): LabelMark[] {
  const front = view.mirrored ? 'B.Cu' : 'F.Cu'
  const { pieces, most } = labelledPieces(picture)
  const labels = pieces.filter(piece => layers.includes(piece.layer)).map((piece, index) => {
    const from = toScreen(view, piece.from_mm), to = toScreen(view, piece.to_mm)
    const length = Math.hypot(to[0] - from[0], to[1] - from[1])
    const at: Point = [(from[0] + to[0]) / 2, (from[1] + to[1]) / 2 + (piece.layer === front ? LABEL_FRONT_PX : LABEL_BEHIND_PX)]
    return { key: `${piece.net}-${piece.layer}-${index}`, at, text: piece.label, length, order: most === Infinity ? -length : index, repeats: `${piece.net} ${piece.label}` }
  })
  const inOrder = labels.filter(label => label.length >= LEAST_PIECE_PX && isInside(view, label.at)).sort((a, b) => a.order - b.order)
  const spread = inOrder.reduce<LabelMark[]>((kept, label) =>
    kept.some(other => other.repeats === label.repeats && Math.hypot(other.at[0] - label.at[0], other.at[1] - label.at[1]) < REPEAT_PX) ? kept : [...kept, label], [])
  return withoutOverlap(spread, 4).slice(0, most)
}

export interface Spot { pad: FieldPad | null; at: Point }

/** What a click means: the nearest pad within reach, otherwise the place on the board. */
export function spotAt(pads: FieldPad[], view: BoardView, click: Point, reach: number): Spot {
  let nearest: FieldPad | null = null
  let far = Math.max(reach, RING_MM * view.scale)
  for (const pad of pads) {
    const [x, y] = toScreen(view, pad.at_mm)
    const distance = Math.hypot(x - click[0], y - click[1])
    if (distance <= far) [nearest, far] = [pad, distance]
  }
  return { pad: nearest, at: nearest?.at_mm ?? toBoard(view, click) }
}

export const placeRingRadius = (view: BoardView) => Math.max(15, 1.3 * view.scale)

export function pointedPlaces({ shown, place, pointed }: Pick<FieldView, 'shown' | 'place' | 'pointed'>): { place: Point | null; pointed: Point | null } {
  const data = shown?.data
  return {
    place: data?.header.places.find(item => item.id === place)?.at_mm ?? null,
    pointed: pointed && (data?.header.pads.find(pad => pad.ref === pointed[0] && pad.pad === pointed[1])?.at_mm ?? null),
  }
}
