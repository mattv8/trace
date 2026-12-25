import type { BoardView } from './boardView'
import type { FieldMesh } from './fieldData'
import type { ValueColours } from './fieldPicture'

/** The pixels that a mesh covers, each with the corners of its triangle and how much every corner counts, of 256. */
export interface CopperPixels {
  pixels: Uint32Array
  corners: Uint32Array
  weights: Uint16Array
}

const WHOLE = 256

class Growing {
  pixels = new Uint32Array(1 << 14)
  corners = new Uint32Array(3 << 14)
  weights = new Uint16Array(3 << 14)
  count = 0

  add(pixel: number, a: number, b: number, c: number, first: number, second: number) {
    if (this.count === this.pixels.length) this.grow()
    const at = this.count * 3
    this.pixels[this.count++] = pixel
    this.corners[at] = a
    this.corners[at + 1] = b
    this.corners[at + 2] = c
    this.weights[at] = first
    this.weights[at + 1] = second
    this.weights[at + 2] = WHOLE - first - second
  }

  private grow() {
    const { pixels, corners, weights } = this
    this.pixels = new Uint32Array(pixels.length * 2)
    this.corners = new Uint32Array(corners.length * 2)
    this.weights = new Uint16Array(weights.length * 2)
    this.pixels.set(pixels)
    this.corners.set(corners)
    this.weights.set(weights)
  }

  done(): CopperPixels {
    return { pixels: this.pixels.slice(0, this.count), corners: this.corners.slice(0, this.count * 3), weights: this.weights.slice(0, this.count * 3) }
  }
}

/** Finds the pixels of a mesh once per view, so that a frame only mixes values. Pixels where `gaps` has a value stay free. */
export function coveredPixels({ positions, triangles }: Pick<FieldMesh, 'positions' | 'triangles'>, view: BoardView, gaps: Uint8Array | null): CopperPixels {
  const { width, height, scale, x, y } = view
  const across = view.mirrored ? -scale : scale
  const found = new Growing()
  for (let t = 0; t < triangles.length; t += 3) {
    const a = triangles[t], b = triangles[t + 1], c = triangles[t + 2]
    const ax = x + across * positions[a * 2], ay = y + scale * positions[a * 2 + 1]
    const bx = x + across * positions[b * 2], by = y + scale * positions[b * 2 + 1]
    const cx = x + across * positions[c * 2], cy = y + scale * positions[c * 2 + 1]
    const area = (bx - ax) * (cy - ay) - (cx - ax) * (by - ay)
    if (!area) continue
    const left = Math.max(0, Math.ceil(Math.min(ax, bx, cx) - 0.5)), right = Math.min(width - 1, Math.floor(Math.max(ax, bx, cx) - 0.5))
    const top = Math.max(0, Math.ceil(Math.min(ay, by, cy) - 0.5)), bottom = Math.min(height - 1, Math.floor(Math.max(ay, by, cy) - 0.5))
    for (let row = top; row <= bottom; row++) {
      for (let column = left; column <= right; column++) {
        const px = column + 0.5, py = row + 0.5
        const first = ((bx - px) * (cy - py) - (cx - px) * (by - py)) / area
        const second = ((cx - px) * (ay - py) - (ax - px) * (cy - py)) / area
        if (first < 0 || second < 0 || first + second > 1) continue
        const pixel = row * width + column
        if (gaps?.[pixel]) continue
        const whole = Math.round(first * WHOLE)
        found.add(pixel, a, b, c, whole, Math.min(WHOLE - whole, Math.round(second * WHOLE)))
      }
    }
  }
  return found.done()
}

/** Writes the colours of a moment. The value is mixed between the corners, so every colour is in the legend. `opacity` holds for the whole mesh. */
export function shade(image: Uint32Array, { pixels, corners, weights }: CopperPixels, values: ArrayLike<number>, { words, perValue, zero }: ValueColours, opacity: number): void {
  const perShare = perValue / WHOLE
  const last = words.length - 1
  const start = zero + 0.5
  for (let i = 0, at = 0; i < pixels.length; i++, at += 3) {
    const mixed = values[corners[at]] * weights[at] + values[corners[at + 1]] * weights[at + 1] + values[corners[at + 2]] * weights[at + 2]
    const place = mixed * perShare + start
    const colour = words[place > 0 ? place < last ? place | 0 : last : 0]
    image[pixels[i]] = opacity === 1 ? colour : colour & 0xffffff | (colour >>> 24) * opacity << 24
  }
}

const outlines = new WeakMap<Uint32Array, Uint32Array>()

/** Pairs of points: the edges that belong to one triangle only. */
export function outlineOf({ triangles, positions }: Pick<FieldMesh, 'positions' | 'triangles'>): Uint32Array {
  const known = outlines.get(triangles)
  if (known) return known
  const points = positions.length / 2
  const once = new Map<number, [number, number]>()
  for (let t = 0; t < triangles.length; t++) {
    const from = triangles[t], to = triangles[t % 3 === 2 ? t - 2 : t + 1]
    const edge = Math.min(from, to) * points + Math.max(from, to)
    if (!once.delete(edge)) once.set(edge, [from, to])
  }
  const outline = Uint32Array.from([...once.values()].flat())
  outlines.set(triangles, outline)
  return outline
}
