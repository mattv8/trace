import type { FieldChannel } from './fieldApi'
import type { FieldPad, Point } from './fieldData'
import { padKey, ringedPads, type RingChoice } from './boardMarks'
import { labelledPieces, type FieldPicture } from './fieldPicture'
import { facingLayer, freeBox, layerStrength, pieceLabels, sliceHeight, touches, type BoardSide, type Box } from './fieldModelGeometry'

export interface MarksShown {
  picture: FieldPicture
  /** Pads and channels. */
  channels: FieldChannel[] | null
  /** The gaps with their value. */
  arePlacesShown: boolean
  place: string | null
  /** The pad that a control elsewhere points at. */
  pointed: [ref: string, pad: string] | null
  /** What the person chose by hand. */
  part: string
  chosenNet: string
  isCopperShown: (layer: string) => boolean
  focus: string | null
}

export interface MarksLens {
  side: BoardSide
  width: number
  height: number
  /** CSS pixels of a place on the board at a height of the model, or null behind the camera. */
  project(at: Point, heightMm: number): { x: number; y: number } | null
  pixelsPerMm(at: Point, heightMm: number): number
}

interface Mark {
  element: HTMLElement
  at: Point
  height: number
}

interface PadRing extends Mark {
  pad: FieldPad
  key: string
  /** Distance to the nearest other pad in mm. */
  room: number
}
interface Flag extends Mark { floor: number }

const RING = { leastPixels: 16, mm: 1.44, leastInCrowd: 5 }
const GAP_RING = { leastPixels: 14, mm: 0 }
const PLACE_RING = { leastPixels: 30, mm: 2.6 }
const FLAG = { width: 16, height: 15, aside: 13, above: 20, step: 17 }
const LABEL_OFFSETS = [-16, 20, -36, 40]

/** Rings, flags and labels over the model. They face the reader at every angle and never lie on top of each other. */
export class BoardMarks {
  readonly element = document.createElement('div')
  private rings: PadRing[] = []
  private flags: Flag[] = []
  private places: Mark[] = []
  private labels: Mark[] = []
  private ringed: (pointed: string | null) => Set<string> = () => new Set()
  private hovered: string | null = null

  constructor() {
    this.element.className = 'board-marks'
    this.element.setAttribute('aria-hidden', 'true')
  }

  show(shown: MarksShown | null): void {
    this.element.replaceChildren()
    this.rings = this.flags = this.places = this.labels = []
    if (!shown) return
    this.showPlaces(shown)
    if (shown.channels) this.showProbes(shown, shown.channels)
    this.showLabels(shown)
  }

  private add(kind: string, data: Record<string, string>, text = ''): HTMLElement {
    const element = document.createElement('span')
    element.className = `board-mark board-mark-${kind}`
    Object.assign(element.dataset, data)
    element.textContent = text
    this.element.append(element)
    return element
  }

  private showProbes({ picture: { data }, place, part, chosenNet: net, pointed }: MarksShown, channels: FieldChannel[]): void {
    const { pads, layers } = data.header
    const top = sliceHeight(layers, 0)
    const held = pointed?.join('.') ?? null
    this.ringed = hovered => ringedPads(data.header, { channels, place, part, net, pointed: held ?? hovered } satisfies RingChoice)
    this.rings = pads.map(pad => {
      const key = padKey(pad)
      const element = this.add('pad', { fieldPad: key })
      if (key === held) element.dataset.pointed = 'true'
      return { element, pad, key, room: Infinity, at: pad.at_mm, height: top }
    })
    this.showRings()
    const counts = new Map<string, number>()
    this.flags = channels.filter(channel => channel.shown).flatMap(({ number, trace }) => {
      const pad = pads.find(entry => entry.voltage === trace || entry.current === trace)
      const spot = /^[be]:([-\d.]+),([-\d.]+),([-\d.]+)$/.exec(trace)?.slice(1).map(Number)
      if (!pad && !spot) return []
      const at: Point = pad ? pad.at_mm : [spot![0], spot![1]]
      const floor = counts.get(at.join()) ?? 0
      counts.set(at.join(), floor + 1)
      const element = this.add('flag', { probeId: trace }, String(number))
      element.style.background = `var(--scope-${number})`
      return [{ element, at, floor, height: pad ? top : sliceHeight(layers, spot![2]) }]
    })
  }

  /** Every pad can be hit, but only some have a ring. */
  private showRings(): void {
    const ringed = this.ringed(this.hovered)
    const shown = this.rings.filter(ring => ringed.has(ring.key))
    for (const ring of this.rings) ring.element.classList.toggle('board-mark-off', !ringed.has(ring.key))
    for (const ring of shown) {
      ring.room = shown.reduce((least, other) => other === ring ? least : Math.min(least, Math.hypot(other.at[0] - ring.at[0], other.at[1] - ring.at[1]) || least), Infinity)
    }
  }

  /** The pad under the pointer has a ring too. Returns whether anything changed. */
  hover(pad: FieldPad | null): boolean {
    const next = pad && padKey(pad)
    if (next === this.hovered) return false
    this.hovered = next
    this.showRings()
    return true
  }

  private showPlaces({ picture: { data, gaps, heightMm }, arePlacesShown, place: chosen }: MarksShown): void {
    const { layers, places } = data.header
    const heightOf = (layer: string | null) => layers.find(entry => entry.name === layer)?.model_z_mm ?? sliceHeight(layers, heightMm ?? 0)
    this.places = (arePlacesShown ? gaps : []).map(gap => ({
      element: this.add('gap', { fieldPlace: gap.place }), height: heightOf(gap.layer), at: [(gap.from[0] + gap.to[0]) / 2, (gap.from[1] + gap.to[1]) / 2],
    }))
    const place = places.find(entry => entry.id === chosen)
    if (place) this.places.push({ element: this.add('place', { fieldPlace: place.id }), at: place.at_mm, height: heightOf(place.layer) })
  }

  private showLabels({ picture, arePlacesShown, isCopperShown, focus }: MarksShown): void {
    const { data, gaps } = picture
    const heights = new Map(data.header.layers.map(layer => [layer.name, layer.model_z_mm]))
    const { pieces, most } = labelledPieces(picture)
    this.labels = pieceLabels(pieces).filter(label => layerStrength(label.layer, focus, isCopperShown) > 0).slice(0, most)
      .map(label => ({ element: this.add('label', { layer: label.layer }, label.text), at: label.at, height: heights.get(label.layer)! }))
    if (arePlacesShown && gaps.length) this.labels.push({ ...this.places[0], element: this.add('label', {}, gaps[0].label) })
  }

  /** Puts every mark at its place on the screen. */
  place(lens: MarksLens): void {
    const taken: Box[] = []
    for (const mark of this.places) {
      this.ring(mark, lens, mark.element.classList.contains('board-mark-gap') ? GAP_RING : PLACE_RING)
    }
    const facing = facingLayer(lens.side)
    for (const ring of this.rings) {
      ring.element.hidden = !touches(ring.pad, facing)
      if (ring.element.hidden || ring.element.classList.contains('board-mark-off')) continue
      // Rings of neighbours touch at most, so that each one stays readable on a dense board.
      const crowded = Math.max(RING.leastInCrowd, ring.room * lens.pixelsPerMm(ring.at, ring.height))
      this.ring(ring, lens, { leastPixels: Math.min(RING.leastPixels, crowded), mm: Math.min(RING.mm, ring.room) })
    }
    for (const flag of this.flags) {
      const at = lens.project(flag.at, flag.height)
      flag.element.hidden = !at
      if (!at) continue
      const aside = at.x > lens.width / 2 ? FLAG.aside : -FLAG.aside
      const box = { left: at.x + aside - FLAG.width / 2, top: at.y - FLAG.above - FLAG.step * flag.floor - FLAG.height / 2, width: FLAG.width, height: FLAG.height }
      const free = freeBox([box, ...[1, 2, 3].map(up => ({ ...box, top: box.top - up * FLAG.step }))], taken) ?? box
      move(flag.element, free.left, free.top)
    }
    const sizes = this.labels.map(({ element }) => [element.offsetWidth, element.offsetHeight])
    this.labels.forEach(({ element, at, height }, index) => {
      const point = lens.project(at, height)
      const [width, tall] = sizes[index]
      const wanted = point ? LABEL_OFFSETS.map(offset => ({ left: point.x - width / 2, top: point.y + offset - tall / 2, width, height: tall })) : []
      const free = freeBox(wanted, taken)
      element.style.visibility = free ? '' : 'hidden'
      if (free) move(element, free.left, free.top)
    })
  }

  private ring({ element, at, height }: Mark, lens: MarksLens, { leastPixels, mm }: { leastPixels: number; mm: number }): void {
    const point = lens.project(at, height)
    element.hidden = !point
    if (!point) return
    const size = Math.max(leastPixels, mm * lens.pixelsPerMm(at, height))
    element.style.width = element.style.height = `${size.toFixed(1)}px`
    move(element, point.x - size / 2, point.y - size / 2)
  }

  /** The nearest visible pad within reach of a place on the canvas. */
  padAt(x: number, y: number, reach: number, lens: MarksLens): { pad: FieldPad; x: number; y: number } | null {
    let best: { pad: FieldPad; x: number; y: number } | null = null
    let near = reach
    for (const { pad, at, height } of this.rings) {
      if (!touches(pad, facingLayer(lens.side))) continue
      const point = lens.project(at, height)
      const far = point ? Math.hypot(point.x - x, point.y - y) : Infinity
      if (far > near) continue
      near = far
      best = { pad, ...point! }
    }
    return best
  }
}

function move(element: HTMLElement, x: number, y: number): void {
  element.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`
}
