import type { FieldChannel } from './fieldApi'
import type { FieldPad, Point } from './fieldData'
import { padKey, ringedPads, type RingChoice } from './boardMarks'
import { labelledPieces, type FieldPicture, type FlowTrack } from './fieldPicture'
import { clampEdgePin, connectorGeometry, hintActiveChannels, hintPadKeys, hintTrackHalfWidthPx, isLayerFarSide, isPadFarSide, netHintSegments, padLookup, sideSuffix, HINT_COLLAPSE_GAP_PX, HINT_SEGMENT_TICK_PX, HINT_TARGET_DOT_PX, HINT_TARGET_RADIUS_PX, type BoardHint, type ChannelNumber, type HintEnd } from './boardHint'
import { facingLayer, freeBox, layerStrength, pieceLabels, sliceHeight, touches, type BoardSide, type Box } from './fieldModelGeometry'

export interface MarksShown {
  picture: FieldPicture
  /** Pads and channels. */
  channels: FieldChannel[] | null
  /** The gaps with their value. */
  arePlacesShown: boolean
  place: string | null
  tracks?: FlowTrack[]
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
interface Flag extends Mark { floor: number; number: ChannelNumber }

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
  private hint: BoardHint | null = null
  private shown: MarksShown | null = null
  private readonly hintSvg = svgEl('svg', { class: 'board-hint-svg', 'aria-hidden': 'true' })

  constructor() {
    this.element.className = 'board-marks'
    this.element.setAttribute('aria-hidden', 'true')
  }

  show(shown: MarksShown | null): void {
    // BoardScene.show() resets its side, so the next draw() calls place() to redraw hintSvg.
    this.shown = shown
    this.element.replaceChildren()
    this.rings = this.flags = this.places = this.labels = []
    if (shown) {
      this.showPlaces(shown)
      if (shown.channels) this.showProbes(shown, shown.channels)
      this.showLabels(shown)
    }
    this.applyHintClasses()
    this.hintSvg.replaceChildren()
    this.element.append(this.hintSvg)
  }

  private add(kind: string, data: Record<string, string>, text = ''): HTMLElement {
    const element = document.createElement('span')
    element.className = `board-mark board-mark-${kind}`
    Object.assign(element.dataset, data)
    element.textContent = text
    this.element.append(element)
    return element
  }

  private showProbes({ picture: { data }, place, part, chosenNet: net }: MarksShown, channels: FieldChannel[]): void {
    const { pads, layers } = data.header
    const top = sliceHeight(layers, 0)
    this.ringed = hovered => ringedPads(data.header, { channels, place, part, net, pointed: [...hintPadKeys(this.hint), ...(hovered ? [hovered] : [])] } satisfies RingChoice)
    this.rings = pads.map(pad => {
      const key = padKey(pad)
      const element = this.add('pad', { fieldPad: key })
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
      return [{ element, at, floor, number, height: pad ? top : sliceHeight(layers, spot![2]) }]
    })
  }

  setHint(hint: BoardHint | null): boolean {
    if (hint === this.hint) return false
    this.hint = hint
    this.showRings()
    this.applyHintClasses()
    if (!hint) this.hintSvg.replaceChildren()
    return true
  }

  private applyHintClasses(): void {
    const active = hintActiveChannels(this.hint)
    const hasHint = this.hint !== null
    for (const ring of this.rings) ring.element.classList.toggle('board-mark-dimmed', hasHint)
    for (const mark of this.places) if (mark.element.classList.contains('board-mark-gap')) mark.element.classList.toggle('board-mark-dimmed', hasHint && mark.element.dataset.fieldPlace !== this.shown?.place)
    for (const label of this.labels) label.element.classList.toggle('board-mark-dimmed', hasHint)
    for (const flag of this.flags) {
      const isActive = active.has(flag.number)
      flag.element.classList.toggle('board-mark-dimmed', hasHint && !isActive)
      if (isActive) flag.element.setAttribute('data-hint-active', 'true')
      else flag.element.removeAttribute('data-hint-active')
    }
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
    this.placeHint(lens)
  }

  private placeHint(lens: MarksLens): void {
    this.hintSvg.setAttribute('viewBox', `0 0 ${lens.width} ${lens.height}`)
    this.hintSvg.replaceChildren()
    const hint = this.hint, shown = this.shown
    if (!hint || !shown) return
    const layers = shown.picture.data.header.layers
    const heights = new Map(layers.map(layer => [layer.name, layer.model_z_mm]))
    const facing = facingLayer(lens.side)
    const heightOf = (layer?: string | null, heightMm?: number | null) =>
      heightMm != null ? sliceHeight(layers, heightMm) : (layer ? heights.get(layer) : undefined) ?? sliceHeight(layers, shown.picture.heightMm ?? 0)
    const project = (at: Point, height: number): Point | null => {
      const point = lens.project(at, height)
      return point ? [point.x, point.y] : null
    }
    const group = svgEl('g', { 'data-board-hint': hint.kind })
    this.hintSvg.append(group)
    const target = (at: Point | null, label: string, options: { far?: boolean; channel?: ChannelNumber; mono?: boolean; dot?: boolean; above?: boolean } = {}, parent = group) => {
      if (!at) return
      const edge = clampEdgePin(at, lens)
      const pos = edge?.at ?? at
      if (edge) parent.append(svgEl('path', { d: edge.arrowPath, class: `board-hint-arrow${options.far ? ' board-hint-far' : ''}` }))
      else {
        const circles = svgEl('g', { class: options.far ? 'board-hint-far' : '' })
        circles.append(svgEl('circle', { cx: pos[0], cy: pos[1], r: HINT_TARGET_RADIUS_PX, class: 'board-hint-casing' }), svgEl('circle', { cx: pos[0], cy: pos[1], r: HINT_TARGET_RADIUS_PX, class: 'board-hint-ring' }))
        if (options.dot) circles.append(svgEl('circle', { cx: pos[0], cy: pos[1], r: HINT_TARGET_DOT_PX + 1.5, class: 'board-hint-dot-casing' }), svgEl('circle', { cx: pos[0], cy: pos[1], r: HINT_TARGET_DOT_PX, class: 'board-hint-dot' }))
        parent.append(circles)
      }
      appendTag(parent, pos, label, options, lens)
    }
    const end = (item: HintEnd) => {
      const pad = item.pin && padLookup(shown.picture.data.header.pads, item.pin)
      const layer = item.layer ?? pad?.layers[0]
      const height = pad && !item.layer && item.heightMm == null ? heights.get(pad.layers[0]) ?? sliceHeight(layers, 0) : heightOf(layer, item.heightMm)
      const far = pad ? isPadFarSide(pad, facing) : isLayerFarSide(layer, facing)
      return { at: project(pad?.at_mm ?? item.at, height), far, layer, label: item.label + sideSuffix(layer, far) }
    }
    if (hint.kind === 'pads') {
      const pads = hint.pins.map(pin => padLookup(shown.picture.data.header.pads, pin)).filter((pad): pad is FieldPad => !!pad)
      pads.forEach((pad, index) => {
        const layer = pad.layers[0], far = isPadFarSide(pad, facing)
        const at = project(pad.at_mm, heights.get(layer) ?? sliceHeight(layers, 0))
        target(at, index === 0 ? hint.label + sideSuffix(layer, far) : '', { far, channel: index === 0 ? hint.channel : undefined, mono: true })
      })
    } else if (hint.kind === 'point') {
      const far = isLayerFarSide(hint.layer, facing)
      target(project(hint.at, heightOf(hint.layer, hint.heightMm)), hint.label + sideSuffix(hint.layer, far), { far, channel: hint.channel, mono: hint.mono })
    } else if (hint.kind === 'span') {
      const from = end(hint.from), to = end(hint.to)
      if (!from.at || !to.at) return
      const dist = Math.hypot(to.at[0] - from.at[0], to.at[1] - from.at[1])
      if (hint.collapsedLabel && dist < HINT_COLLAPSE_GAP_PX) {
        const farEnd = from.far ? from : to
        target([(from.at[0] + to.at[0]) / 2, (from.at[1] + to.at[1]) / 2], hint.collapsedLabel + sideSuffix(farEnd.layer, farEnd.far), { far: farEnd.far, mono: true })
      } else {
        const connector = connectorGeometry(from.at, to.at, HINT_TARGET_RADIUS_PX)
        if (connector) {
          appendLineCased(group, connector.start, connector.end)
          group.append(svgEl('path', { d: connector.arrowPath, class: 'board-hint-arrow' }))
        }
        const first = svgEl('g', { 'data-board-hint-end': 'from' }), last = svgEl('g', { 'data-board-hint-end': 'to' })
        group.append(first, last)
        target(from.at, from.label, { far: from.far, channel: hint.from.channel, mono: hint.from.mono }, first)
        target(to.at, to.label, { far: to.far, channel: hint.to.channel, mono: hint.to.mono, dot: true, above: dist < 50 }, last)
      }
    } else {
      const segments = hint.kind === 'segment' ? [hint] : netHintSegments(hint.net, shown.tracks ?? [], shown.picture.data)
      for (const segment of segments) {
        const z = heightOf(segment.layer), from = project(segment.from, z), to = project(segment.to, z)
        if (!from || !to) continue
        const dx = to[0] - from[0], dy = to[1] - from[1], length = Math.hypot(dx, dy)
        if (!length) continue
        const mid: Point = [(segment.from[0] + segment.to[0]) / 2, (segment.from[1] + segment.to[1]) / 2]
        const offset = hintTrackHalfWidthPx(segment.widthMm, lens.pixelsPerMm(mid, z))
        const normal: Point = [-dy / length, dx / length]
        const far = isLayerFarSide(segment.layer, facing)
        for (const sign of segment.widthMm > 0 ? [-1, 1] : [0]) appendLineCased(group, [from[0] + normal[0] * offset * sign, from[1] + normal[1] * offset * sign], [to[0] + normal[0] * offset * sign, to[1] + normal[1] * offset * sign], far)
        if (hint.kind === 'segment') for (const point of [from, to]) appendLineCased(group, [point[0] - normal[0] * HINT_SEGMENT_TICK_PX / 2, point[1] - normal[1] * HINT_SEGMENT_TICK_PX / 2], [point[0] + normal[0] * HINT_SEGMENT_TICK_PX / 2, point[1] + normal[1] * HINT_SEGMENT_TICK_PX / 2], far)
      }
      const at: Point = hint.kind === 'segment' ? [(hint.from[0] + hint.to[0]) / 2, (hint.from[1] + hint.to[1]) / 2] : hint.at
      const layer = hint.kind === 'segment' ? hint.layer : segments[0]?.layer
      const far = isLayerFarSide(layer, facing)
      const point = project(at, heightOf(layer))
      if (point) {
        const edge = clampEdgePin(point, lens)
        if (edge) group.append(svgEl('path', { d: edge.arrowPath, class: `board-hint-arrow${far ? ' board-hint-far' : ''}` }))
        appendTag(group, edge?.at ?? point, hint.label + sideSuffix(layer, far), {}, lens)
      }
    }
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

function svgEl<K extends keyof SVGElementTagNameMap>(tag: K, attrs: Record<string, string | number>): SVGElementTagNameMap[K] {
  const element = document.createElementNS('http://www.w3.org/2000/svg', tag)
  for (const [name, value] of Object.entries(attrs)) element.setAttribute(name, String(value))
  return element
}

function appendLineCased(parent: SVGElement, from: Point, to: Point, far = false): void {
  const attrs = { x1: from[0], y1: from[1], x2: to[0], y2: to[1] }
  const group = svgEl('g', { class: far ? 'board-hint-far' : '' })
  group.append(svgEl('line', { ...attrs, class: 'board-hint-line-casing' }), svgEl('line', { ...attrs, class: 'board-hint-line' }))
  parent.append(group)
}

function appendTag(parent: SVGElement, at: Point, label: string, options: { channel?: ChannelNumber; mono?: boolean; above?: boolean }, lens: MarksLens): void {
  if (!label) return
  const margin = 4, height = 20
  const width = Math.min(Math.max(0, lens.width - margin * 2), label.length * 7 + 12 + (options.channel ? 17 : 0))
  const x = Math.max(margin, Math.min(at[0] + 14, lens.width - width - margin))
  const y = Math.max(margin, Math.min(at[1] + (options.above ? -32 : 14), lens.height - height - margin))
  const group = svgEl('g', { class: 'board-hint-tag' })
  group.append(svgEl('rect', { x, y, width, height: 20, rx: 4, class: 'board-hint-tag-bg' }))
  if (options.channel) {
    group.append(svgEl('rect', { x: x + 4, y: y + 3, width: 14, height: 14, rx: 2, fill: `var(--scope-${options.channel})` }))
    const digit = svgEl('text', { x: x + 11, y: y + 10, class: 'board-hint-ch-text' })
    digit.textContent = String(options.channel)
    group.append(digit)
  }
  const text = svgEl('text', { x: x + 6 + (options.channel ? 17 : 0), y: y + 10, class: `board-hint-tag-text${options.mono ? ' board-hint-mono' : ''}` })
  text.textContent = label
  group.append(text)
  parent.append(group)
}

function move(element: HTMLElement, x: number, y: number): void {
  element.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`
}
