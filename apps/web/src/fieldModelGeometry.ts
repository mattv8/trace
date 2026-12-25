import type { FieldLayer, FieldPad, Point } from './fieldData'
import type { FlowTrack, ImpedancePiece } from './fieldPicture'
import { isCopper } from './layoutView'

export type BoardSide = 'top' | 'bottom'

const JOINT_MM = 0.01
const ON_TRACK_MM = 0.01

/** The copper on the side that is looked at; everything else lies behind the board. */
export const facingLayer = (side: BoardSide) => side === 'top' ? 'F.Cu' : 'B.Cu'

/** The height in KiCad's model at which a field picture lies, in mm. */
export function sliceHeight(layers: FieldLayer[], heightMm: number): number {
  const heights = layers.map(layer => layer.model_z_mm)
  return heightMm >= 0 ? Math.max(...heights) + heightMm : Math.min(...heights) + heightMm
}

/** 0 to 1: how strongly the copper of a layer shows. */
export function layerStrength(layer: string, focus: string | null, isShown: (layer: string) => boolean): number {
  if (focus && isCopper(focus)) return layer === focus ? 1 : 0
  if (!isShown(layer)) return 0
  return focus ? 0.2 : 1
}

export function touches(pad: Pick<FieldPad, 'layers'>, layer: string): boolean {
  return pad.layers.includes(layer) || pad.layers.includes('*.Cu')
}

/** Where a point lies beside the middle line of a track: the way from that line to the point, and how far along the track. */
export function besideTrack({ from, to }: Pick<FlowTrack, 'from' | 'to'>, [x, y]: Point): { aside: Point; far: number; along: number } {
  const [dx, dy] = [to[0] - from[0], to[1] - from[1]]
  const length = Math.hypot(dx, dy)
  const along = length ? Math.max(0, Math.min(length, ((x - from[0]) * dx + (y - from[1]) * dy) / length)) : 0
  const share = length ? along / length : 0
  const aside: Point = [x - from[0] - dx * share, y - from[1] - dy * share]
  return { aside, far: Math.hypot(...aside), along }
}

/** The track that a point lies on: its place in the list, the way from its middle line, and how far along the point lies. */
export function trackUnder(at: Point, tracks: FlowTrack[]): { index: number; aside: Point; along: number } | null {
  let nearest = Infinity
  let found: ReturnType<typeof trackUnder> = null
  tracks.forEach((track, index) => {
    const { aside, far, along } = besideTrack(track, at)
    if (far > track.widthMm / 2 + ON_TRACK_MM || far >= nearest) return
    nearest = far
    found = { index, aside, along }
  })
  return found
}

/** Per point its way from the middle of its track, the track's width, and how far along it the point lies: -1 on pads, vias and areas. */
export function placesOnTracks(positions: ArrayLike<number>, tracks: FlowTrack[]): Float32Array {
  const places = new Float32Array(positions.length * 2)
  for (let index = 0; index < positions.length / 2; index++) {
    const under = trackUnder([positions[index * 2], positions[index * 2 + 1]], tracks)
    places.set(under ? [...under.aside, tracks[under.index].widthMm, under.along] : [0, 0, 0, -1], index * 4)
  }
  return places
}

export interface PieceLabel {
  net: string
  layer: string
  text: string
  at: Point
  /** How far its impedance is from the usual one of its net, 0 to 0.5. */
  rank: number
}

/** One label for each run of connected pieces with the same value, in the middle of its longest piece. */
export function pieceLabels(pieces: ImpedancePiece[]): PieceLabel[] {
  const runs: ImpedancePiece[][] = []
  const isJoined = (a: ImpedancePiece, b: ImpedancePiece) => a.net === b.net && a.layer === b.layer && a.label === b.label
    && [a.from_mm, a.to_mm].some(p => [b.from_mm, b.to_mm].some(q => Math.hypot(p[0] - q[0], p[1] - q[1]) < JOINT_MM))
  for (const piece of pieces) {
    const joined = runs.filter(run => run.some(other => isJoined(piece, other)))
    joined.forEach(run => runs.splice(runs.indexOf(run), 1))
    runs.push([...joined.flat(), piece])
  }
  const length = ({ from_mm: a, to_mm: b }: ImpedancePiece) => Math.hypot(b[0] - a[0], b[1] - a[1])
  return runs.map(run => {
    const longest = run.reduce((best, piece) => length(piece) > length(best) ? piece : best)
    const { net, layer, label, from_mm: a, to_mm: b, position } = longest
    return { net, layer, text: label, at: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2] as Point, rank: Math.abs(position - 0.5) }
  }).sort((a, b) => b.rank - a.rank)
}

export interface Box { left: number; top: number; width: number; height: number }

const overlaps = (a: Box, b: Box) =>
  a.left < b.left + b.width && b.left < a.left + a.width && a.top < b.top + b.height && b.top < a.top + a.height

/** The first of the wanted places that covers nothing, or null. The chosen one joins `taken`. */
export function freeBox(wanted: Box[], taken: Box[]): Box | null {
  const free = wanted.find(box => !taken.some(other => overlaps(box, other))) ?? null
  if (free) taken.push(free)
  return free
}
