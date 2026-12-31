import { besideTrack, trackUnder } from './fieldModelGeometry'
import type { FieldCopper, FieldMesh, Point } from './fieldData'
import type { FlowTrack } from './fieldPicture'

/** Tracks are drawn at least this wide, so that their colour can be read. */
export const LEAST_TRACK_PX = 4.5

/** Farther copper is never in the way of a widened track. */
const MOST_GAP_MM = 3

/** How the canvas shows millimetres, in its own pixels. */
export interface TrackLens {
  pixelsPerMm: number
  /** Canvas pixels per CSS pixel. */
  ratio: number
}

const isNear = (track: FlowTrack, [x, y]: Point, reach: number) =>
  x > Math.min(track.from[0], track.to[0]) - reach && x < Math.max(track.from[0], track.to[0]) + reach
  && y > Math.min(track.from[1], track.to[1]) - reach && y < Math.max(track.from[1], track.to[1]) + reach

function crosses(a: FlowTrack, b: FlowTrack): boolean {
  const side = ([px, py]: Point, [qx, qy]: Point, [x, y]: Point) => Math.sign((qx - px) * (y - py) - (qy - py) * (x - px))
  return side(a.from, a.to, b.from) * side(a.from, a.to, b.to) < 0 && side(b.from, b.to, a.from) * side(b.from, b.to, a.to) < 0
}

function gapBetween(a: FlowTrack, b: FlowTrack): number {
  if (crosses(a, b)) return 0
  const far = Math.min(besideTrack(a, b.from).far, besideTrack(a, b.to).far, besideTrack(b, a.from).far, besideTrack(b, a.to).far)
  return far - (a.widthMm + b.widthMm) / 2
}

const known = new WeakMap<FieldCopper[], WeakMap<FlowTrack[], Float64Array>>()

/** The free millimetres between each track and the nearest copper of another net on its layer. */
export function trackGaps(tracks: FlowTrack[], copper: FieldCopper[]): Float64Array {
  const ofCopper = known.get(copper) ?? new WeakMap<FlowTrack[], Float64Array>()
  known.set(copper, ofCopper)
  const gaps = ofCopper.get(tracks) ?? measureGaps(tracks, copper)
  ofCopper.set(tracks, gaps)
  return gaps
}

function measureGaps(tracks: FlowTrack[], copper: FieldCopper[]): Float64Array {
  const cellSize = MOST_GAP_MM
  const maxCells = 10000
  type Bucket = Map<string, { tracks: number[]; points: Point[] }>
  const layers = new Map<string, Map<string, Bucket>>()
  const cells = (minX: number, minY: number, maxX: number, maxY: number): string[] | null => {
    const bounds = [minX, minY, maxX, maxY].map(value => Math.floor(value / cellSize))
    if (!bounds.every(Number.isSafeInteger)) return null
    const [left, top, right, bottom] = bounds
    if ((right - left + 1) * (bottom - top + 1) > maxCells) return null
    const keys: string[] = []
    for (let x = left; x <= right; x++) for (let y = top; y <= bottom; y++) keys.push(`${x},${y}`)
    return keys
  }
  const add = (layer: string, keys: string[] | null, net: string, entry: number | Point): boolean => {
    if (!keys) return false
    const grid = layers.get(layer) ?? new Map<string, Bucket>()
    layers.set(layer, grid)
    for (const key of keys) {
      const bucket: Bucket = grid.get(key) ?? new Map()
      const group = bucket.get(net) ?? { tracks: [], points: [] }
      if (typeof entry === 'number') group.tracks.push(entry)
      else group.points.push(entry)
      bucket.set(net, group)
      grid.set(key, bucket)
    }
    return true
  }
  let indexed = true
  for (const [index, track] of tracks.entries()) {
    const [x1, y1] = track.from
    const [x2, y2] = track.to
    if (!Number.isFinite(track.widthMm) || !add(track.layer, cells(Math.min(x1, x2), Math.min(y1, y2), Math.max(x1, x2), Math.max(y1, y2)), track.net, index)) indexed = false
  }
  for (const item of copper) if (item.form === 'mesh') {
    for (let index = 0; index < item.positions.length; index += 2) {
      const point: Point = [item.positions[index], item.positions[index + 1]]
      if (!add(item.layer, cells(point[0], point[1], point[0], point[1]), item.net, point)) indexed = false
    }
  }
  const widest = tracks.reduce((width, track) => Math.max(width, track.widthMm), 0)
  return Float64Array.from(tracks, track => {
    const reach = MOST_GAP_MM + track.widthMm / 2
    let gap = MOST_GAP_MM
    const margin = Math.max(0, reach + widest / 2) + 1e-9
    const keys = indexed && cells(Math.min(track.from[0], track.to[0]) - margin, Math.min(track.from[1], track.to[1]) - margin,
      Math.max(track.from[0], track.to[0]) + margin, Math.max(track.from[1], track.to[1]) + margin)
    if (keys) {
      const neighbours = new Set<number>()
      const grid = layers.get(track.layer)
      const points: Point[] = []
      for (const key of keys) for (const [net, group] of grid?.get(key) ?? []) {
        if (net === track.net) continue
        for (const index of group.tracks) neighbours.add(index)
        for (const point of group.points) points.push(point)
      }
      for (const index of [...neighbours].sort((a, b) => a - b)) gap = Math.min(gap, gapBetween(track, tracks[index]))
      for (const at of points) if (isNear(track, at, reach)) gap = Math.min(gap, besideTrack(track, at).far - track.widthMm / 2)
    } else {
      for (const other of tracks) if (other.net !== track.net && other.layer === track.layer) gap = Math.min(gap, gapBetween(track, other))
      for (const item of copper) {
        if (item.form !== 'mesh' || item.net === track.net || item.layer !== track.layer) continue
        for (let index = 0; index < item.positions.length; index += 2) {
          const at: Point = [item.positions[index], item.positions[index + 1]]
          if (isNear(track, at, reach)) gap = Math.min(gap, besideTrack(track, at).far - track.widthMm / 2)
        }
      }
    }
    return Math.max(0, gap)
  })
}

/** The width of a track on the canvas. Two widened neighbours keep room for both of their outlines. */
export function shownWidth(widthMm: number, gapMm: number, { pixelsPerMm, ratio }: TrackLens): number {
  const width = widthMm * pixelsPerMm
  const room = Math.max(0, gapMm * pixelsPerMm - 2 * ratio)
  return Math.max(width, Math.min(LEAST_TRACK_PX * ratio, width + room))
}

/** Per mesh point the track it lies on, or -1, and its way from the middle of it. */
interface PointsOnTracks { tracks: FlowTrack[]; track: Int32Array; aside: Float32Array }

const onTracks = new WeakMap<Float32Array, PointsOnTracks>()

function pointsOnTracks({ positions, net, layer }: Pick<FieldMesh, 'positions' | 'net' | 'layer'>, tracks: FlowTrack[]): PointsOnTracks {
  const before = onTracks.get(positions)
  if (before?.tracks === tracks) return before
  const own = tracks.flatMap((track, index) => track.net === net && track.layer === layer ? [index] : [])
  const ownTracks = own.map(index => tracks[index])
  const points = { tracks, track: new Int32Array(positions.length / 2).fill(-1), aside: new Float32Array(positions.length) }
  for (let point = 0; point < points.track.length; point++) {
    const under = trackUnder([positions[point * 2], positions[point * 2 + 1]], ownTracks)
    if (!under) continue
    points.track[point] = own[under.index]
    points.aside.set(under.aside, point * 2)
  }
  onTracks.set(positions, points)
  return points
}

/** The corners of a mesh with its narrow tracks as wide as they are shown. Pads and areas keep their size. */
export function widened(mesh: Pick<FieldMesh, 'positions' | 'net' | 'layer'>, tracks: FlowTrack[], gaps: Float64Array, lens: TrackLens): Float32Array {
  const { track, aside } = pointsOnTracks(mesh, tracks)
  const growths = tracks.map(({ widthMm }, index) => shownWidth(widthMm, gaps[index], lens) / (widthMm * lens.pixelsPerMm) - 1)
  return mesh.positions.map((value, index) => track[index >> 1] < 0 ? value : value + aside[index] * growths[track[index >> 1]])
}
