import type { FieldChannel } from './fieldApi'
import type { BoardPart } from './boardGeometry'
import type { FieldData, FieldLayer, FieldPad, Point } from './fieldData'
import { padKey, ringedPads, type RingChoice } from './boardMarks'
import { labelledPieces, type FieldPicture, type FlowTrack } from './fieldPicture'
import {
  clampEdgePin, connectorGeometry, hintActiveChannels, hintConnectionTriangle, hintPadKeys, hintTrackHalfWidthPx, isLayerFarSide, isPadFarSide, midpointOf, netHintSegments, padLookup, placeResultTags, sideSuffix,
  HINT_COLLAPSE_GAP_PX, HINT_CONNECTION_OFFSET_PX, HINT_DIFF_CHIP_PX, HINT_DIFF_MIN_PX, HINT_RESULT_PLACE_MIN_RADIUS_PX, HINT_SEGMENT_TICK_PX, HINT_TAG_LAYOUT, HINT_TARGET_DOT_PX, HINT_TARGET_RADIUS_PX,
  type BoardHint, type ChannelNumber, type HintEnd, type PlacedResultTag, type ResultHintConnection, type ResultHintDeclaredProbe, type ResultHintDiff, type ResultHintPlace, type ResultHintScope, type ResultTagRequest, type TagBox,
} from './boardHint'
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

/** What hints are drawn from while no result, or a result without a picture, is shown. */
export interface MarksHintContext {
  pads: readonly FieldPad[]
  parts: readonly BoardPart[]
  tracks: readonly FlowTrack[]
  layers: readonly FieldLayer[]
  data?: FieldData | null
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
/** Between a ring and a line or tag beside it. */
const RING_GAP_PX = 2

/** Where and from what a hint is drawn. */
interface HintView extends Omit<MarksHintContext, 'layers'> {
  data: FieldData | null
  lens: MarksLens
  facing: ReturnType<typeof facingLayer>
  topHeight: number
  heightOf(layer?: string | null, heightMm?: number | null): number
  padHeight(pad: FieldPad): number
  project(at: Point, height: number): Point | null
}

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
  private hintContext: MarksHintContext | null = null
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

  setHintContext(context: MarksHintContext | null): void {
    this.hintContext = context
  }

  get hasHint(): boolean {
    return this.hint !== null
  }

  get hasHintContext(): boolean {
    return this.hintContext !== null
  }

  private applyHintClasses(): void {
    const active = hintActiveChannels(this.hint)
    const { hasHint } = this
    // The hint of a result draws its own probes and place.
    const isResult = this.hint?.kind === 'result'
    for (const ring of this.rings) ring.element.classList.toggle('board-mark-dimmed', hasHint)
    for (const { element } of this.places) {
      if (element.classList.contains('board-mark-gap')) element.classList.toggle('board-mark-dimmed', isResult || hasHint && element.dataset.fieldPlace !== this.shown?.place)
      else element.classList.toggle('board-mark-hint-hidden', isResult)
    }
    for (const label of this.labels) label.element.classList.toggle('board-mark-dimmed', hasHint)
    for (const flag of this.flags) {
      const isActive = active.has(flag.number)
      flag.element.classList.toggle('board-mark-hint-hidden', isResult)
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

  /** Undefined without layers, since nothing has a height then. */
  private hintView(lens: MarksLens): HintView | undefined {
    const { hintContext: context } = this
    const picture = this.shown?.picture
    const header = picture?.data.header
    const layers = [...(header?.layers ?? context?.layers ?? [])]
    if (!layers.length) return undefined
    const heights = new Map(layers.map(layer => [layer.name, layer.model_z_mm]))
    const surface = sliceHeight(layers, 0)
    return {
      lens, facing: facingLayer(lens.side), topHeight: heights.get('F.Cu') ?? surface,
      pads: header?.pads ?? context?.pads ?? [], parts: context?.parts ?? [], tracks: this.shown?.tracks ?? context?.tracks ?? [], data: picture?.data ?? context?.data ?? null,
      heightOf: (layer, heightMm) => heightMm != null ? sliceHeight(layers, heightMm) : (layer ? heights.get(layer) : undefined) ?? sliceHeight(layers, picture?.heightMm ?? 0),
      padHeight: pad => heights.get(pad.layers[0]) ?? surface,
      project: (at, height) => {
        const point = lens.project(at, height)
        return point ? [point.x, point.y] : null
      },
    }
  }

  private placeHint(lens: MarksLens): void {
    this.hintSvg.setAttribute('viewBox', `0 0 ${lens.width} ${lens.height}`)
    this.hintSvg.replaceChildren()
    const { hint } = this
    const view = hint && this.hintView(lens)
    if (!view) return
    const { facing, heightOf, padHeight, project } = view
    const group = svgEl('g', { 'data-board-hint': hint.kind })
    this.hintSvg.append(group)
    const target = (at: Point | null, label: string, options: { far?: boolean; channel?: ChannelNumber; mono?: boolean; dot?: boolean; above?: boolean } = {}, parent = group) => {
      if (at) appendTag(parent, appendTarget(parent, at, options, lens), label, options, lens)
    }
    const end = (item: HintEnd) => {
      const pad = item.pin && padLookup(view.pads, item.pin)
      const layer = item.layer ?? pad?.layers[0]
      const height = pad && !item.layer && item.heightMm == null ? padHeight(pad) : heightOf(layer, item.heightMm)
      const far = pad ? isPadFarSide(pad, facing) : isLayerFarSide(layer, facing)
      return { at: project(pad?.at_mm ?? item.at, height), far, layer, label: item.label + sideSuffix(layer, far) }
    }
    if (hint.kind === 'result') {
      appendResult(group, hint, view)
    } else if (hint.kind === 'pads') {
      const pads = hint.pins.map(pin => padLookup(view.pads, pin)).filter((pad): pad is FieldPad => !!pad)
      pads.forEach((pad, index) => {
        const far = isPadFarSide(pad, facing)
        target(project(pad.at_mm, padHeight(pad)), index === 0 ? hint.label + sideSuffix(pad.layers[0], far) : '', { far, channel: index === 0 ? hint.channel : undefined, mono: true })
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
        target(midpointOf(from.at, to.at), hint.collapsedLabel + sideSuffix(farEnd.layer, farEnd.far), { far: farEnd.far, mono: true })
      } else {
        appendConnector(group, from.at, to.at)
        const first = svgEl('g', { 'data-board-hint-end': 'from' }), last = svgEl('g', { 'data-board-hint-end': 'to' })
        group.append(first, last)
        target(from.at, from.label, { far: from.far, channel: hint.from.channel, mono: hint.from.mono }, first)
        target(to.at, to.label, { far: to.far, channel: hint.to.channel, mono: hint.to.mono, dot: true, above: dist < 50 }, last)
      }
    } else {
      const segments = hint.kind === 'segment' ? [hint] : netHintSegments(hint.net, view.tracks, view.data)
      for (const segment of segments) appendTrackOutline(group, segment, view, hint.kind === 'segment')
      const at: Point = hint.kind === 'segment' ? midpointOf(hint.from, hint.to) : hint.at
      const layer = hint.kind === 'segment' ? hint.layer : segments[0]?.layer
      const far = isLayerFarSide(layer, facing)
      const point = project(at, heightOf(layer))
      if (point) appendTag(group, appendEdgeArrow(group, point, far, lens) ?? point, hint.label + sideSuffix(layer, far), {}, lens)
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

const isOnCanvas = ([x, y]: Point, { width, height }: MarksLens) => x >= 0 && x <= width && y >= 0 && y <= height

const circle = (at: Point, r: number, className: string) => svgEl('circle', { cx: at[0], cy: at[1], r, class: className })

/** Points to a place outside the canvas from its edge. Returns the point on the edge, or null for a place on the canvas. */
function appendEdgeArrow(parent: SVGElement, at: Point, far: boolean, lens: MarksLens): Point | null {
  const edge = clampEdgePin(at, lens)
  if (!edge) return null
  parent.append(svgEl('path', { d: edge.arrowPath, class: `board-hint-arrow${far ? ' board-hint-far' : ''}` }))
  return edge.at
}

/** A ring around the place, or an arrow at the edge towards it. Returns where the mark is: `at` itself for a ring. */
function appendTarget(parent: SVGElement, at: Point, { far = false, dot = false }: { far?: boolean; dot?: boolean }, lens: MarksLens): Point {
  const edge = appendEdgeArrow(parent, at, far, lens)
  if (edge) return edge
  const circles = svgEl('g', { class: far ? 'board-hint-far' : '' })
  circles.append(circle(at, HINT_TARGET_RADIUS_PX, 'board-hint-casing'), circle(at, HINT_TARGET_RADIUS_PX, 'board-hint-ring'))
  if (dot) circles.append(circle(at, HINT_TARGET_DOT_PX + 1.5, 'board-hint-dot-casing'), circle(at, HINT_TARGET_DOT_PX, 'board-hint-dot'))
  parent.append(circles)
  return at
}

type TrackPiece = Pick<Extract<BoardHint, { kind: 'segment' }>, 'from' | 'to' | 'layer' | 'widthMm'>

function appendTrackOutline(parent: SVGElement, segment: TrackPiece, { facing, heightOf, project, lens }: HintView, hasTicks = false): void {
  const z = heightOf(segment.layer), from = project(segment.from, z), to = project(segment.to, z)
  if (!from || !to) return
  const dx = to[0] - from[0], dy = to[1] - from[1], length = Math.hypot(dx, dy)
  if (!length) return
  const beside = (point: Point, offset: number): Point => [point[0] - dy / length * offset, point[1] + dx / length * offset]
  const offset = hintTrackHalfWidthPx(segment.widthMm, lens.pixelsPerMm(midpointOf(segment.from, segment.to), z))
  const far = isLayerFarSide(segment.layer, facing)
  for (const sign of segment.widthMm > 0 ? [-1, 1] : [0]) appendLineCased(parent, beside(from, offset * sign), beside(to, offset * sign), far)
  if (hasTicks) for (const point of [from, to]) appendLineCased(parent, beside(point, -HINT_SEGMENT_TICK_PX / 2), beside(point, HINT_SEGMENT_TICK_PX / 2), far)
}

type ResultHint = Extract<BoardHint, { kind: 'result' }>

/** Everything of a result at once, from bottom to top. Each step returns the tags it wants, which find their places together. */
function appendResult(group: SVGElement, hint: ResultHint, view: HintView): void {
  const ends = scopeEnds(hint, view)
  const probes = hint.declared.flatMap(probe => appendDeclaredProbe(group, probe, view))
  const tags = [
    ...probes.map(({ tag }) => tag),
    ...hint.connections.flatMap(connection => appendConnection(group, connection, view)),
    ...hint.place ? appendPlace(group, hint.place, view) : [],
  ]
  const obstacles = [...probes.flatMap(({ obstacle }) => obstacle ?? []), ...hint.diffs.flatMap(diff => appendDifference(group, diff, ends))]
  for (const end of ends.values()) {
    const at = appendScope(group, end, view.lens)
    if (at === end.at) obstacles.push(targetBox(at))
    tags.push({ id: end.item.key, kind: 'scope', at, channels: end.item.channels, label: end.item.label + sideSuffix(end.layer, end.far), mono: end.item.mono })
  }
  for (const tag of placeResultTags(tags, obstacles, view.lens)) appendResultTag(group, tag)
}

const squareAround = ([x, y]: Point, size: number): TagBox => ({ x: x - size / 2, y: y - size / 2, width: size, height: size })

/** Without the casing: the clearance of placeResultTags() covers it, and a larger box would touch the ring's own tag. */
const targetBox = (at: Point): TagBox => squareAround(at, HINT_TARGET_RADIUS_PX * 2)

function appendPart(group: SVGElement, part: 'probe' | 'connection' | 'place' | 'diff' | 'scope', hooks: Record<string, string>): SVGGElement {
  const element = svgEl('g', { 'data-board-hint-part': part, ...hooks })
  group.append(element)
  return element
}

function centreOfPads(pads: readonly FieldPad[]): Point | null {
  if (!pads.length) return null
  const [x, y] = pads.reduce(([sumX, sumY], { at_mm: at }) => [sumX + at[0], sumY + at[1]], [0, 0])
  return [x / pads.length, y / pads.length]
}

function appendDeclaredProbe(group: SVGElement, { id, kind, name }: ResultHintDeclaredProbe, view: HintView): { tag: ResultTagRequest; obstacle?: TagBox }[] {
  const { pads, parts, topHeight, lens } = view
  const segments = kind === 'net' ? netHintSegments(name, view.tracks, view.data) : []
  const [first] = segments
  const found = parts.find(part => kind === 'part' && part.ref === name)
  const place = first ? midpointOf(first.from, first.to)
    : found ? [found.x + found.width / 2, found.y + found.height / 2] as Point
      : kind === 'part' ? centreOfPads(pads.filter(pad => pad.ref === name)) : pads.find(pad => pad.net === name)?.at_mm
  const at = place && view.project(place, first ? view.heightOf(first.layer) : topHeight)
  if (!segments.length && !at) return []
  const element = appendPart(group, 'probe', { 'data-hint-probe': name })
  for (const segment of segments) appendTrackOutline(element, segment, view)
  if (!at) return []
  const mark = kind === 'part' ? appendTarget(element, at, {}, lens) : appendEdgeArrow(element, at, false, lens) ?? at
  return [{ tag: { id, kind: 'probe', at: mark, label: name, mono: true }, obstacle: kind === 'part' && mark === at ? targetBox(at) : undefined }]
}

function appendConnection(group: SVGElement, { id, pins, isLoad, isGenerator }: ResultHintConnection, view: HintView): ResultTagRequest[] {
  const pad = view.pads.find(item => pins.some(([ref, name]) => item.ref === ref && item.pad === name))
  const at = pad && view.project(pad.at_mm, view.padHeight(pad))
  if (!at || !isOnCanvas(at, view.lens)) return []
  const element = appendPart(group, 'connection', { 'data-hint-connection': id })
  element.append(svgEl('path', { class: 'board-hint-connection', d: hintConnectionTriangle(at, view.lens.width / 2, isLoad, HINT_CONNECTION_OFFSET_PX) }))
  return isGenerator ? [{ id: `connection:${id}`, kind: 'generator', at, label: 'Generator', mono: false }] : []
}

function appendPlace(group: SVGElement, place: ResultHintPlace, { heightOf, project, facing, lens }: HintView): ResultTagRequest[] {
  const z = heightOf(place.layer, place.heightMm), at = project(place.at, z)
  if (!at || !isOnCanvas(at, lens)) return []
  const far = isLayerFarSide(place.layer, facing)
  const element = appendPart(group, 'place', { 'data-hint-place': place.id, ...far && { class: 'board-hint-far' } })
  const radius = Math.max(HINT_RESULT_PLACE_MIN_RADIUS_PX, PLACE_RING.mm * lens.pixelsPerMm(place.at, z) / 2)
  element.append(circle(at, radius, 'board-hint-place-casing'), circle(at, radius, 'board-hint-place-ring'))
  return [{ id: `place:${place.id}`, kind: 'place', at, label: place.label + sideSuffix(place.layer, far), mono: false, aside: radius + RING_GAP_PX }]
}

interface ScopeEnd { item: ResultHintScope; at: Point; layer: string | null; far: boolean }

/** The pads and spots of the channels that can be projected, by their key. */
function scopeEnds({ scope }: ResultHint, { pads, padHeight, heightOf, project, facing }: HintView): Map<string, ScopeEnd> {
  return new Map(scope.flatMap((item): [string, ScopeEnd][] => {
    const pad = item.pin && padLookup(pads, item.pin)
    const place = pad?.at_mm ?? item.at
    const at = place && project(place, pad ? padHeight(pad) : heightOf(null, item.heightMm))
    return at ? [[item.key, { item, at, layer: pad?.layers[0] ?? null, far: pad ? isPadFarSide(pad, facing) : false }]] : []
  }))
}

/** Returns false, and draws nothing, where the ends are too close for an arrow between them. */
function appendConnector(parent: SVGElement, from: Point, to: Point): boolean {
  const connector = connectorGeometry(from, to, HINT_TARGET_RADIUS_PX)
  if (!connector) return false
  appendLineCased(parent, connector.start, connector.end)
  parent.append(svgEl('path', { d: connector.arrowPath, class: 'board-hint-arrow' }))
  return true
}

/** Returns the box of its channel, which no tag may cover. */
function appendDifference(group: SVGElement, { channel, fromKey, toKey }: ResultHintDiff, ends: ReadonlyMap<string, ScopeEnd>): TagBox[] {
  const from = ends.get(fromKey)?.at, to = ends.get(toKey)?.at
  if (!from || !to) return []
  const distance = Math.hypot(to[0] - from[0], to[1] - from[1])
  if (distance < HINT_DIFF_MIN_PX) return []
  const element = appendPart(group, 'diff', { 'data-hint-channel': String(channel) })
  if (!appendConnector(element, from, to)) appendLineBetweenRings(element, from, to)
  const chip = squareAround(midpointOf(from, to), HINT_DIFF_CHIP_PX)
  appendChannelChip(element, { channel, x: chip.x, y: chip.y, size: HINT_DIFF_CHIP_PX, className: 'board-hint-diff-chip' })
  return [chip]
}

function appendLineBetweenRings(parent: SVGElement, from: Point, to: Point): void {
  const clip = HINT_TARGET_RADIUS_PX + RING_GAP_PX
  const dx = to[0] - from[0], dy = to[1] - from[1], distance = Math.hypot(dx, dy)
  if (distance <= clip * 2) return
  const clipX = dx / distance * clip, clipY = dy / distance * clip
  appendLineCased(parent, [from[0] + clipX, from[1] + clipY], [to[0] - clipX, to[1] - clipY])
}

/** Returns where the mark is, which is the end itself unless that is outside the canvas. */
function appendScope(group: SVGElement, { item, at, far }: ScopeEnd, lens: MarksLens): Point {
  const element = appendPart(group, 'scope', {
    ...item.pin ? { 'data-hint-pad': item.pin.join('.') } : { 'data-hint-spot': item.key },
    ...item.channels.length > 0 && { 'data-hint-channels': item.channels.join(' ') },
  })
  return appendTarget(element, at, { far, dot: item.kind === 'spot' }, lens)
}

function appendChannelChip(parent: SVGElement, { channel, x, y, size = HINT_TAG_LAYOUT.chip, className = '' }: { channel: ChannelNumber; x: number; y: number; size?: number; className?: string }): void {
  const digit = svgEl('text', { x: x + size / 2, y: y + size / 2, class: 'board-hint-ch-text' })
  digit.textContent = String(channel)
  parent.append(svgEl('rect', { x, y, width: size, height: size, rx: 2, fill: `var(--scope-${channel})`, class: className }), digit)
}

function appendTagBox(parent: SVGElement, { x, y, width, height }: TagBox): SVGGElement {
  const group = svgEl('g', { class: 'board-hint-tag' })
  group.append(svgEl('rect', { x, y, width, height, rx: 4, class: 'board-hint-tag-bg' }))
  parent.append(group)
  return group
}

function appendTagText(parent: SVGElement, { x, y, label, mono = false }: { x: number; y: number; label: string; mono?: boolean }): void {
  const text = svgEl('text', { x, y, class: `board-hint-tag-text${mono ? ' board-hint-mono' : ''}` })
  text.textContent = label
  parent.append(text)
}

function appendResultTag(parent: SVGElement, tag: PlacedResultTag): void {
  const { x, y, channels, label, mono } = tag
  const { padding, chip, chipGap, labelGap, height } = HINT_TAG_LAYOUT
  const group = appendTagBox(parent, tag)
  group.setAttribute('data-hint-tag', tag.id)
  const left = x + padding, step = chip + chipGap
  channels.forEach((channel, index) => appendChannelChip(group, { channel, x: left + index * step, y: y + (height - chip) / 2 }))
  const chipsWidth = channels.length ? channels.length * step - chipGap + labelGap : 0
  if (label) appendTagText(group, { x: left + chipsWidth, y: y + height / 2, label, mono })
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
  const group = appendTagBox(parent, { x, y, width, height })
  if (options.channel) appendChannelChip(group, { channel: options.channel, x: x + 4, y: y + 3 })
  appendTagText(group, { x: x + 6 + (options.channel ? 17 : 0), y: y + 10, label, mono: options.mono })
}

function move(element: HTMLElement, x: number, y: number): void {
  element.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`
}
