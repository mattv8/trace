import { spotAt, type FieldCopper, type FieldMesh, type Point } from './fieldData'

function distanceToLine([x, y]: Point, [ax, ay]: Point, [bx, by]: Point): number {
  const [dx, dy] = [bx - ax, by - ay]
  const along = Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy || 1)))
  return Math.hypot(ax + along * dx - x, ay + along * dy - y)
}

/** How far a point is from the copper of a mesh, 0 on it. */
function distanceToMesh(mesh: FieldMesh, at: Point): number {
  if (spotAt(mesh, at)) return 0
  const { positions, triangles } = mesh
  const corner = (index: number): Point => [positions[triangles[index] * 2], positions[triangles[index] * 2 + 1]]
  let nearest = Infinity
  for (let t = 0; t < triangles.length; t += 3) {
    const [a, b, c] = [corner(t), corner(t + 1), corner(t + 2)]
    nearest = Math.min(nearest, distanceToLine(at, a, b), distanceToLine(at, b, c), distanceToLine(at, c, a))
  }
  return nearest
}

/**
 * The net of a result's own copper at a place, the nearest of these layers first. Tracks and pads are thin and have
 * `reachMm` around them. A plane lies under almost everything, so it counts only where there is nothing else.
 */
export function copperNetAt(copper: FieldCopper[], nearestFirst: string[], at: Point, reachMm: number): string | null {
  for (const layer of nearestFirst) {
    let found: { net: string; far: number } | null = null
    for (const item of copper) {
      if (item.form !== 'mesh' || item.layer !== layer) continue
      const far = distanceToMesh(item, at)
      if (far <= reachMm && (!found || far < found.far)) found = { net: item.net, far }
    }
    if (found) return found.net
  }
  for (const layer of nearestFirst) {
    const plane = copper.find(item => item.form === 'raster' && item.layer === layer && spotAt(item, at))
    if (plane) return plane.net
  }
  return null
}
