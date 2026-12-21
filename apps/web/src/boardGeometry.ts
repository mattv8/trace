export interface BoardTrack { net: string; layer: string; width: number; d: string }
export interface BoardVia { net: string; layers: string[]; x: number; y: number; size: number; drill: number }
export interface BoardPad { net: string; ref: string; number: string; layers: string[]; x: number; y: number; d: string }
export interface BoardZone { net: string; layer: string; d: string }
export interface BoardPart { ref: string; x: number; y: number; width: number; height: number }
export interface BoardGeometry { tracks: BoardTrack[]; vias: BoardVia[]; pads: BoardPad[]; zones: BoardZone[]; parts: BoardPart[] }
export type BoardParseResult = { ok: true; board: BoardGeometry } | { ok: false; error: string }

type Node = (string | Node)[]
type Point = { x: number; y: number }
const children = (node: Node, name: string): Node[] => node.filter((v): v is Node => Array.isArray(v) && v[0] === name)
const child = (node: Node, name: string): Node => children(node, name)[0] ?? []
const str = (value: string | Node | undefined): string => typeof value === 'string' ? value : ''
const num = (value: string | Node | undefined): number => typeof value === 'string' && value !== '' ? Number(value) : NaN
const point = (node: Node): Point => ({ x: num(node[1]), y: num(node[2]) })
const valid = (...values: number[]): boolean => values.every(Number.isFinite)

function parse(text: string): Node | null {
  if (text.length > 20 * 1024 * 1024 || new TextEncoder().encode(text).length > 20 * 1024 * 1024) return null
  const root: Node = []
  const stack: Node[] = [root]
  let i = 0
  while (i < text.length) {
    const c = text[i]
    if (/\s/.test(c)) { i++; continue }
    if (c === '(') {
      if (stack.length > 100) return null
      const node: Node = []
      stack[stack.length - 1].push(node)
      stack.push(node)
      i++
    } else if (c === ')') {
      if (stack.length === 1) return null
      stack.pop()
      i++
    } else if (c === '"') {
      let value = ''
      let closed = false
      i++
      while (i < text.length) {
        const next = text[i++]
        if (next === '"') { closed = true; break }
        if (next === '\\') {
          if (i === text.length) return null
          const escaped = text[i++]
          value += escaped === 'n' ? '\n' : escaped === 'r' ? '\r' : escaped === 't' ? '\t' : escaped
        } else value += next
      }
      if (!closed) return null
      stack[stack.length - 1].push(value)
    } else {
      const start = i
      while (i < text.length && !/[\s()"]/.test(text[i])) i++
      if (start === i) return null
      stack[stack.length - 1].push(text.slice(start, i))
    }
  }
  return stack.length === 1 && root.length === 1 && Array.isArray(root[0]) && root[0][0] === 'kicad_pcb' ? root[0] : null
}

function rotate(p: Point, origin: Point, angle: number): Point {
  const radians = angle * Math.PI / 180
  return { x: origin.x + p.x * Math.cos(radians) + p.y * Math.sin(radians), y: origin.y - p.x * Math.sin(radians) + p.y * Math.cos(radians) }
}
const coords = (p: Point): string => `${p.x} ${p.y}`
const polygon = (points: Point[]): string => points.length ? `M ${coords(points[0])} ${points.slice(1).map(p => `L ${coords(p)}`).join(' ')} Z` : ''

function arcPath(start: Point, mid: Point, end: Point): string {
  const determinant = 2 * (start.x * (mid.y - end.y) + mid.x * (end.y - start.y) + end.x * (start.y - mid.y))
  if (Math.abs(determinant) < 1e-12) return `M ${coords(start)} L ${coords(end)}`
  const a = start.x ** 2 + start.y ** 2
  const b = mid.x ** 2 + mid.y ** 2
  const c = end.x ** 2 + end.y ** 2
  const center = { x: (a * (mid.y - end.y) + b * (end.y - start.y) + c * (start.y - mid.y)) / determinant, y: (a * (end.x - mid.x) + b * (start.x - end.x) + c * (mid.x - start.x)) / determinant }
  const radius = Math.hypot(start.x - center.x, start.y - center.y)
  const angle = (p: Point) => Math.atan2(p.y - center.y, p.x - center.x)
  const positive = (v: number) => (v + 2 * Math.PI) % (2 * Math.PI)
  const span = positive(angle(end) - angle(start))
  const sweep = positive(angle(mid) - angle(start)) <= span
  const distance = sweep ? span : 2 * Math.PI - span
  return `M ${coords(start)} A ${radius} ${radius} 0 ${distance > Math.PI ? 1 : 0} ${sweep ? 1 : 0} ${coords(end)}`
}

export function touchesLayer(layers: string[], layer: string): boolean {
  return layers.includes(layer) || (layer.endsWith('.Cu') && layers.includes('*.Cu')) || ((layer === 'F.Cu' || layer === 'B.Cu') && layers.includes('F&B.Cu'))
}

function shapePath(center: Point, angle: number, width: number, height: number, radius: number): string {
  const x = width / 2, y = height / 2, r = Math.max(0, Math.min(radius, x, y))
  const p = (px: number, py: number) => coords(rotate({ x: px, y: py }, center, angle))
  if (!r) return polygon([[-x, -y], [x, -y], [x, y], [-x, y]].map(([px, py]) => rotate({ x: px, y: py }, center, angle)))
  return `M ${p(-x + r, -y)} L ${p(x - r, -y)} A ${r} ${r} 0 0 1 ${p(x, -y + r)} L ${p(x, y - r)} A ${r} ${r} 0 0 1 ${p(x - r, y)} L ${p(-x + r, y)} A ${r} ${r} 0 0 1 ${p(-x, y - r)} L ${p(-x, -y + r)} A ${r} ${r} 0 0 1 ${p(-x + r, -y)} Z`
}

function netName(node: Node, nets: Map<string, string>): string {
  const net = child(node, 'net')
  const value = str(net[1])
  return str(net[2]) || nets.get(value) || (/^\d+$/.test(value) ? '' : value)
}

function vertices(node: Node): Point[] {
  return children(child(node, 'pts'), 'xy').map(point).filter(p => valid(p.x, p.y))
}

function footprint(node: Node, board: BoardGeometry, nets: Map<string, string>): void {
  const at = child(node, 'at')
  const origin = point(at), rotation = at[3] === undefined ? 0 : num(at[3])
  if (!valid(origin.x, origin.y, rotation)) return
  const ref = str(children(node, 'property').find(p => p[1] === 'Reference')?.[2])
  const padBounds: Point[] = [], courtBounds: Point[] = []
  for (const pad of children(node, 'pad')) {
    const localAt = child(pad, 'at'), local = point(localAt), size = point(child(pad, 'size'))
    const angle = localAt[3] === undefined ? 0 : num(localAt[3])
    if (!valid(local.x, local.y, size.x, size.y, angle) || size.x <= 0 || size.y <= 0) continue
    const center = rotate(local, origin, rotation)
    const shape = str(pad[3])
    const ratioNode = child(pad, 'roundrect_rratio')
    const ratio = ratioNode.length ? num(ratioNode[1]) : 0
    if (!valid(ratio)) continue
    const anchor = str(child(child(pad, 'options'), 'anchor')[1])
    const radius = shape === 'circle' || shape === 'oval' || (shape === 'custom' && anchor === 'circle') ? Math.min(size.x, size.y) / 2 : shape === 'roundrect' ? Math.min(size.x, size.y) * ratio : 0
    let d = shapePath(center, angle, size.x, size.y, radius)
    const r = Math.max(0, Math.min(radius, size.x / 2, size.y / 2))
    const radians = angle * Math.PI / 180
    const cos = Math.abs(Math.cos(radians)), sin = Math.abs(Math.sin(radians))
    const extentX = (size.x / 2 - r) * cos + (size.y / 2 - r) * sin + r
    const extentY = (size.x / 2 - r) * sin + (size.y / 2 - r) * cos + r
    padBounds.push({ x: center.x - extentX, y: center.y - extentY }, { x: center.x + extentX, y: center.y + extentY })
    if (shape === 'custom') {
      for (const primitive of children(child(pad, 'primitives'), 'gr_poly')) {
        const pts = vertices(primitive).map(p => rotate(p, center, angle))
        if (pts.length >= 3) { d += ` ${polygon(pts)}`; padBounds.push(...pts) }
      }
    }
    board.pads.push({ net: netName(pad, nets), ref, number: str(pad[1]), layers: child(pad, 'layers').slice(1).map(str), x: center.x, y: center.y, d })
  }
  for (const graphic of node) {
    if (!Array.isArray(graphic) || !['fp_line', 'fp_rect', 'fp_poly', 'fp_circle'].includes(str(graphic[0])) || !['F.CrtYd', 'B.CrtYd'].includes(str(child(graphic, 'layer')[1]))) continue
    const kind = str(graphic[0])
    let pts: Point[] = []
    if (kind === 'fp_poly') pts = vertices(graphic)
    else if (kind === 'fp_circle') {
      const center = point(child(graphic, 'center')), end = point(child(graphic, 'end'))
      const radius = Math.hypot(end.x - center.x, end.y - center.y)
      if (valid(center.x, center.y, radius)) {
        const world = rotate(center, origin, rotation)
        courtBounds.push({ x: world.x - radius, y: world.y - radius }, { x: world.x + radius, y: world.y + radius })
      }
    } else {
      const start = point(child(graphic, 'start')), end = point(child(graphic, 'end'))
      pts = kind === 'fp_rect' ? [start, end, { x: start.x, y: end.y }, { x: end.x, y: start.y }] : [start, end]
    }
    courtBounds.push(...pts.filter(p => valid(p.x, p.y)).map(p => rotate(p, origin, rotation)))
  }
  const bounds = [...padBounds, ...courtBounds]
  if (!bounds.length) return
  const margin = courtBounds.length ? 0 : 0.25
  const minX = Math.min(...bounds.map(p => p.x)) - margin, maxX = Math.max(...bounds.map(p => p.x)) + margin
  const minY = Math.min(...bounds.map(p => p.y)) - margin, maxY = Math.max(...bounds.map(p => p.y)) + margin
  board.parts.push({ ref, x: minX, y: minY, width: maxX - minX, height: maxY - minY })
}

export function parseBoard(text: string): BoardParseResult {
  try {
    const root = parse(text)
    if (!root) return { ok: false, error: 'Invalid or oversized board' }
    const board: BoardGeometry = { tracks: [], vias: [], pads: [], zones: [], parts: [] }
    const nets = new Map(children(root, 'net').map(n => [str(n[1]), str(n[2])]))
    for (const entry of root) {
      if (!Array.isArray(entry)) continue
      const kind = str(entry[0])
      if (kind === 'footprint') footprint(entry, board, nets)
      else if (kind === 'segment' || kind === 'arc') {
        const start = point(child(entry, 'start')), end = point(child(entry, 'end')), mid = point(child(entry, 'mid'))
        const width = num(child(entry, 'width')[1]), layer = str(child(entry, 'layer')[1])
        if (!valid(start.x, start.y, end.x, end.y, width) || (kind === 'arc' && !valid(mid.x, mid.y))) continue
        board.tracks.push({ net: netName(entry, nets), layer, width, d: kind === 'arc' ? arcPath(start, mid, end) : `M ${coords(start)} L ${coords(end)}` })
      } else if (kind === 'via') {
        const at = point(child(entry, 'at')), size = num(child(entry, 'size')[1]), drill = num(child(entry, 'drill')[1])
        if (!valid(at.x, at.y, size, drill)) continue
        board.vias.push({ net: netName(entry, nets), layers: child(entry, 'layers').slice(1).map(str), x: at.x, y: at.y, size, drill })
      } else if (kind === 'zone' && !children(entry, 'keepout').length) {
        for (const fill of children(entry, 'filled_polygon')) {
          const pts = vertices(fill), layer = str(child(fill, 'layer')[1])
          if (pts.length >= 3 && layer) board.zones.push({ net: netName(entry, nets), layer, d: polygon(pts) })
        }
      }
    }
    return { ok: true, board }
  } catch {
    return { ok: false, error: 'Invalid board' }
  }
}
