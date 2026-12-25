import type { BoardVia } from './boardGeometry'
import type { FieldMesh, FieldVia, Point } from './fieldData'

/** The ring of copper around the drill of a via. */
export interface ViaRing { net: string; at: Point; radius: number }

const ringsOfData = new WeakMap<FieldVia[], { board: BoardVia[]; rings: ViaRing[] }>()

/** The rings as the board has them. Without its board a result knows the drills only. */
export function viaRings(vias: FieldVia[], board: BoardVia[]): ViaRing[] {
  const before = ringsOfData.get(vias)
  if (before?.board === board) return before.rings
  const rings = board.length
    ? board.map(({ net, x, y, size }): ViaRing => ({ net, at: [x, y], radius: size / 2 }))
    : vias.map(({ net, at_mm, drill_mm }) => ({ net, at: at_mm, radius: drill_mm }))
  ringsOfData.set(vias, { board, rings })
  return rings
}

/** Mesh corners lie on a circle only within this. */
const ON_RING_MM = 0.02

const known = new WeakMap<Uint32Array, { rings: ViaRing[]; vias: Int32Array }>()

/**
 * For each edge of an outline, given as pairs of points, the via whose ring it belongs to, or -1. The ring of a via lies on several
 * layers at the same place, and its outline must be drawn only once.
 */
export function viasOfEdges(edges: Uint32Array, { net, positions }: Pick<FieldMesh, 'net' | 'positions'>, rings: ViaRing[]): Int32Array {
  const before = known.get(edges)
  if (before?.rings === rings) return before.vias
  const own = rings.flatMap((ring, index) => ring.net === net ? [{ ...ring, index }] : [])
  const isOn = (point: number, { at: [x, y], radius }: ViaRing) => Math.hypot(positions[point * 2] - x, positions[point * 2 + 1] - y) <= radius + ON_RING_MM
  const vias = Int32Array.from({ length: edges.length / 2 }, (_, edge) =>
    own.find(ring => isOn(edges[edge * 2], ring) && isOn(edges[edge * 2 + 1], ring))?.index ?? -1)
  known.set(edges, { rings, vias })
  return vias
}

/** Which layer draws the outline of each via: the first one that has it, from the nearest layer to the farthest. */
export function layersOfVias(outlines: { layer: string; vias: Int32Array }[], nearestFirst: string[]): Map<number, string> {
  const drawn = new Map<number, string>()
  for (const layer of nearestFirst) {
    for (const outline of outlines) {
      if (outline.layer === layer) for (const via of outline.vias) if (via >= 0 && !drawn.has(via)) drawn.set(via, layer)
    }
  }
  return drawn
}
