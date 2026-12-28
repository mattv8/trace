import * as THREE from 'three'
import type { BoardVia } from './boardGeometry'
import { layersOfVias, viaRings, viasOfEdges, type ViaRing } from './copperOutline'
import { outlineOf } from './copperPixels'
import type { FieldMesh, FieldVia, Point } from './fieldData'
import {
  colourOf, isIdle, paint, showFlow, showMoment, showPeak, stepScale, trackFlow,
  type FieldBarrels, type FieldColours, type FieldFlow, type FieldInstant, type FieldPicture, type FieldSurface, type FlowTrack,
} from './fieldPicture'
import { flowSpeed } from './flowMarks'
import { facingLayer, layerStrength, placesOnTracks, sliceHeight, type BoardSide } from './fieldModelGeometry'
import { barrelMaterial, cellMaterial, copperMaterial, hatchMaterial, lineMaterial, stepTexture, type Lens } from './fieldModelMaterials'

/** What the person has switched on, and from where they look. */
export interface LayerView {
  isCopperShown: (layer: string) => boolean
  focus: string | null
  selectedNet: string
  side: BoardSide
  /** Without the board nothing lies behind it. */
  isBoardShown: boolean
}

export interface LayerColours {
  field: FieldColours
  /** Outlines and thin net lines. */
  mark: THREE.Color
  /** The moving dashes. */
  dash: THREE.Color
  /** The outline of idle copper: dark in both appearances, because KiCad's board is. */
  idle: THREE.Color
  none: THREE.Color
}

interface Entry {
  object: THREE.Mesh<THREE.BufferGeometry, THREE.ShaderMaterial>
  net: string | null
  layer: string | null
  kind: 'copper' | 'outline' | 'hatch' | 'sheer' | 'picture' | 'piece' | 'net-line' | 'flow'
  opacity: number
}

const HIDDEN_DASH_MM = { dash: 1, period: 1.33 }
const HIDDEN_STRENGTH = 0.8
const OTHER_NET_STRENGTH = 0.25
/** Pale around copper that shows something, dark around copper that carries nothing. */
const OUTLINE = { strength: 0.33, idle: 0.7 }
/** The track whose return path is shown. */
const CHOSEN_TRACK_PIXELS = 2.5
const NET_LINE = { near: 0.6, hidden: 0.4, pixels: 1.2, dash: 0.55, period: 0.95 }
const TRACK_PIXELS = 4.5
const FLOW = { pixels: 1.6, arrowPixels: 6, dash: 4, period: 13, arrowMm: 2, strength: 0.8, leastShare: 0.05 }
const BARREL_CORNERS = 16
const ORDER = { layer: 10, nearOutline: 300, barrels: 400, near: 500, picture: 600, netLines: 700, flow: 800 }

interface Line { from: Point; to: Point; height: number; widthMm: number }

function lineGeometry(lines: Line[]): THREE.InstancedBufferGeometry {
  const geometry = new THREE.InstancedBufferGeometry()
  geometry.setAttribute('position', new THREE.Float32BufferAttribute([0, -1, 0, 1, -1, 0, 1, 1, 0, 0, 1, 0], 3))
  geometry.setIndex([0, 1, 2, 0, 2, 3])
  const each = (size: number, of: (line: Line) => number[]) => new THREE.InstancedBufferAttribute(Float32Array.from(lines.flatMap(of)), size)
  geometry.setAttribute('aFrom', each(3, ({ from, height }) => [from[0], height, from[1]]))
  geometry.setAttribute('aTo', each(3, ({ to, height }) => [to[0], height, to[1]]))
  geometry.setAttribute('aWidth', each(1, ({ widthMm }) => [widthMm]))
  geometry.setAttribute('aColour', new THREE.InstancedBufferAttribute(new Uint8Array(lines.length * 4), 4, true))
  geometry.setAttribute('aPhase', new THREE.InstancedBufferAttribute(new Float32Array(lines.length), 1))
  geometry.instanceCount = lines.length
  return geometry
}

function colourLines(geometry: THREE.BufferGeometry, colour: (index: number) => ArrayLike<number>): void {
  const attribute = geometry.getAttribute('aColour') as THREE.InstancedBufferAttribute
  for (let index = 0; index < attribute.count; index++) (attribute.array as Uint8Array).set(colour(index), index * 4)
  attribute.needsUpdate = true
}

const bytes = (colour: THREE.Color, strength = 1) => [colour.r, colour.g, colour.b, strength].map(share => Math.round(share * 255))

/** The results of one picture as objects over KiCad's model. Lengths are in mm, heights upwards. */
export class ResultLayers {
  readonly group = new THREE.Group()
  readonly flow: FieldFlow | null
  private readonly entries: Entry[] = []
  private readonly steps = { copper: stepTexture(), sheer: stepTexture() }
  private readonly barrels: { mesh: Entry['object']; data: FieldBarrels; order: number[]; sides: Record<BoardSide, number[]> } | null
  private readonly heights: Map<string, number>
  private readonly rings: ViaRing[]
  private readonly dashes: Entry['object'][] = []
  private readonly phases: Float32Array

  constructor(readonly picture: FieldPicture, { tracks, vias }: { tracks: FlowTrack[]; vias: BoardVia[] }, lens: Lens) {
    const { data, surfaces, pieces, quantity } = picture
    this.heights = new Map(data.header.layers.map(layer => [layer.name, layer.model_z_mm]))
    this.rings = viaRings(data.vias, vias)
    const isPicture = quantity === 'magnetic-field' || quantity === 'electric-stress'
    for (const surface of surfaces) this.addSurface(surface, isPicture ? sliceHeight(data.header.layers, picture.heightMm!) : null, tracks, lens)
    if (quantity === 'voltage-drop' || quantity === 'current-density') this.addValueless(lens)

    for (const layer of this.heights.keys()) {
      const here = pieces.filter(piece => piece.layer === layer)
      if (!here.length) continue
      const lines = here.map(piece => this.line(piece.from_mm, piece.to_mm, layer, piece.width_mm))
      this.addTrackOutline(lines, null, layer, lens)
      for (const net of new Set(here.map(piece => piece.net))) {
        const own = here.filter(piece => piece.net === net)
        const mesh = this.addLines(own.map(piece => this.line(piece.from_mm, piece.to_mm, layer, piece.width_mm)), 'piece', net, layer,
          lineMaterial(lens, 'solid', { leastPixels: TRACK_PIXELS, dash: [HIDDEN_DASH_MM.dash, HIDDEN_DASH_MM.period] }))
        mesh.userData.pieces = own
      }
    }
    if (isPicture || quantity === 'return-path') this.addNetLines(tracks, lens)

    this.barrels = this.addBarrels()
    this.flow = quantity === 'impedance' || quantity === 'electric-stress' ? null : trackFlow(data, tracks.filter(track => this.heights.has(track.layer)))
    this.phases = new Float32Array(this.flow?.tracks.length ?? 0)
    if (this.flow) this.addFlow(this.flow, lens)
  }

  private line(from: Point, to: Point, layer: string, widthMm: number): Line {
    return { from, to, height: this.heights.get(layer)!, widthMm }
  }

  private add(geometry: THREE.BufferGeometry, material: THREE.ShaderMaterial, entry: Omit<Entry, 'object' | 'opacity'>): Entry['object'] {
    const object = new THREE.Mesh(geometry, material)
    object.frustumCulled = false
    this.group.add(object)
    this.entries.push({ ...entry, object, opacity: 1 })
    return object
  }

  private addLines(lines: Line[], kind: Entry['kind'], net: string | null, layer: string | null, material: THREE.ShaderMaterial): Entry['object'] {
    return this.add(lineGeometry(lines), material, { kind, net, layer })
  }

  /** Around tracks, with the gaps of the dashes that they have behind the board. */
  private addTrackOutline(lines: Line[], net: string | null, layer: string | null, lens: Lens): Entry['object'] {
    const material = lineMaterial(lens, 'solid', { leastPixels: TRACK_PIXELS, extraPixels: 2, dash: [HIDDEN_DASH_MM.dash, HIDDEN_DASH_MM.period] })
    const object = this.addLines(lines, 'outline', net, layer, material)
    object.userData.isTrack = true
    return object
  }

  private meshGeometry(mesh: FieldMesh): THREE.BufferGeometry {
    const height = this.heights.get(mesh.layer)!
    const points = new Float32Array(mesh.positions.length / 2 * 3)
    for (let i = 0; i < points.length / 3; i++) points.set([mesh.positions[i * 2], height, mesh.positions[i * 2 + 1]], i * 3)
    const geometry = new THREE.BufferGeometry()
    geometry.setAttribute('position', new THREE.BufferAttribute(points, 3))
    geometry.setIndex(new THREE.BufferAttribute(mesh.triangles, 1))
    return geometry
  }

  private addSurface(surface: FieldSurface, pictureHeight: number | null, tracks: FlowTrack[], lens: Lens): void {
    const { geometry: place, net, layer } = surface
    if ('positions' in place) {
      const own = tracks.filter(track => track.net === net && track.layer === layer)
      const geometry = this.meshGeometry(place)
      const onTracks = placesOnTracks(place.positions, own)
      geometry.setAttribute('aValue', new THREE.BufferAttribute(surface.values, 1).setUsage(THREE.DynamicDrawUsage))
      geometry.setAttribute('aTrack', new THREE.BufferAttribute(onTracks, 4))
      this.add(geometry, copperMaterial(lens, TRACK_PIXELS, stepScale(this.picture.scale), this.steps[surface.look]), { kind: 'copper', net, layer }).userData.surface = surface
      // Only once per net and layer, whose copper can be in several pieces: translucent lines on top of each other get stronger.
      const isOutlined = this.entries.some(entry => entry.kind === 'outline' && entry.net === net && entry.layer === layer)
      const alongTracks = isOutlined ? [] : own.map(track => this.line(track.from, track.to, place.layer, track.widthMm))
      const isQuiet = isIdle(this.picture, surface)
      if (alongTracks.length) {
        const isAllQuiet = this.picture.surfaces.filter(other => other.net === net && other.layer === layer).every(other => isIdle(this.picture, other))
        this.addTrackOutline(alongTracks, net, layer, lens).userData.isIdle = isAllQuiet
      }
      const isBeside = (point: number) => onTracks[point * 4 + 3] < 0
      const outline = outlineOf(place)
      const edges = outline.filter((_, end) => isBeside(outline[end & ~1]) || isBeside(outline[end | 1]))
      const at = (point: number): Point => [place.positions[point * 2], place.positions[point * 2 + 1]]
      const around = Array.from({ length: edges.length / 2 }, (_, edge) => this.line(at(edges[edge * 2]), at(edges[edge * 2 + 1]), place.layer, 0))
      if (around.length) {
        const vias = viasOfEdges(edges, place, this.rings)
        this.addLines(around, 'outline', net, layer, lineMaterial(lens, 'solid', { leastPixels: 1 })).userData = { isIdle: isQuiet, vias }
      }
      return
    }
    const [columns, rows] = place.size
    const [left, top] = place.origin_mm
    const [right, bottom] = [left + columns * place.pitch_mm, top + rows * place.pitch_mm]
    const height = pictureHeight ?? this.heights.get(layer!)!
    const geometry = new THREE.BufferGeometry()
    geometry.setAttribute('position', new THREE.Float32BufferAttribute([left, height, top, right, height, top, right, height, bottom, left, height, bottom], 3))
    geometry.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 1, 0, 1, 1, 0, 1], 2))
    geometry.setIndex([0, 1, 2, 0, 2, 3])
    const cells = new THREE.DataTexture(surface.colours, columns, rows)
    this.add(geometry, cellMaterial(cells), { kind: pictureHeight === null ? 'sheer' : 'picture', net, layer }).userData = { surface, cells }
  }

  private addValueless(lens: Lens): void {
    const { data, netsWithoutValue } = this.picture
    for (const item of data.copper) {
      if (item.form === 'mesh' && netsWithoutValue.includes(item.net)) {
        this.add(this.meshGeometry(item), hatchMaterial(lens, new THREE.Color()), { kind: 'hatch', net: item.net, layer: item.layer })
      }
    }
  }

  /** The tracks themselves over a picture that does not colour them. */
  private addNetLines(tracks: FlowTrack[], lens: Lens): void {
    const isReturn = this.picture.quantity === 'return-path'
    for (const layer of this.heights.keys()) {
      const here = tracks.filter(track => track.layer === layer && (!isReturn || track.net === this.picture.net))
      if (!here.length) continue
      const dash: [number, number] = [NET_LINE.dash, NET_LINE.period]
      this.addLines(here.map(({ from, to }) => this.line(from, to, layer, 0)), 'net-line', null, layer, lineMaterial(lens, 'solid', { leastPixels: NET_LINE.pixels, dash })).userData.isOfReturn = isReturn
    }
  }

  private addBarrels(): ResultLayers['barrels'] {
    const data = this.picture.barrels
    if (!data) return null
    const plating = Number(this.picture.data.header.stack.via_plating_mm) || 0
    const ends = (via: FieldVia) => [this.heights.get(via.from)!, this.heights.get(via.to)!].sort((a, b) => a - b)
    const shape = new THREE.CylinderGeometry(1, 1, 1, BARREL_CORNERS).translate(0, 0.5, 0)
    const geometry = new THREE.InstancedBufferGeometry()
    geometry.setAttribute('position', shape.getAttribute('position'))
    geometry.setIndex(shape.getIndex())
    geometry.instanceCount = data.vias.length
    geometry.setAttribute('aPlace', new THREE.InstancedBufferAttribute(new Float32Array(data.vias.length * 4), 4))
    geometry.setAttribute('aRadius', new THREE.InstancedBufferAttribute(new Float32Array(data.vias.length), 1))
    geometry.setAttribute('aColour', new THREE.InstancedBufferAttribute(new Uint8Array(data.vias.length * 4), 4, true))
    const mesh = this.add(geometry, barrelMaterial(), { kind: 'copper', net: null, layer: null })
    mesh.userData.write = (order: number[]) => {
      const place = geometry.getAttribute('aPlace'), radius = geometry.getAttribute('aRadius')
      order.forEach((index, slot) => {
        const via = data.vias[index]
        place.setXYZW(slot, ...via.at_mm, ...ends(via) as [number, number])
        radius.setX(slot, via.drill_mm / 2 + plating)
      })
      place.needsUpdate = radius.needsUpdate = true
    }
    const upwards = data.vias.map((_, index) => index).sort((a, b) => ends(data.vias[a])[0] - ends(data.vias[b])[0])
    return { mesh, data, order: [], sides: { top: upwards, bottom: [...upwards].reverse() } }
  }

  private addFlow(flow: FieldFlow, lens: Lens): void {
    const lines = flow.tracks.map(track => this.line(track.from, track.to, track.layer, 0))
    const moving = this.addLines(lines, 'flow', null, null, lineMaterial(lens, 'moving', { leastPixels: FLOW.pixels, dash: [FLOW.dash, FLOW.period] }))
    const still = this.addLines(lines, 'flow', null, null, lineMaterial(lens, 'arrows', { leastPixels: FLOW.arrowPixels, dash: [1, FLOW.arrowMm] }))
    moving.renderOrder = still.renderOrder = ORDER.flow
    this.dashes.push(moving, still)
  }

  /** Shows and dims the layers. */
  arrange(view: LayerView, colours: LayerColours): void {
    const facing = facingLayer(view.side)
    const names = [...this.heights.keys()].sort((a, b) => this.heights.get(a)! - this.heights.get(b)!)
    if (view.side === 'bottom') names.reverse()
    for (const look of ['copper', 'sheer'] as const) {
      const { usual, opposite } = colours.field[look]
      this.steps[look].image.data!.set([...usual.bytes, ...opposite.bytes])
      this.steps[look].needsUpdate = true
    }
    const hasOwnNet = this.entries.some(entry => entry.net === view.selectedNet && (entry.kind === 'copper' || entry.kind === 'piece'))
    const isShown = (layer: string) => layerStrength(layer, view.focus, view.isCopperShown) > 0
    const layerOfVia = layersOfVias(this.entries.flatMap(({ object, layer }) => layer && object.userData.vias ? [{ layer, vias: object.userData.vias }] : []), [...names].reverse().filter(isShown))
    for (const entry of this.entries) {
      const { object, layer, net, kind } = entry
      const isHidden = view.isBoardShown && layer !== null && layer !== facing
      const uniforms = object.material.uniforms
      let strength = layer === null ? 1 : layerStrength(layer, view.focus, view.isCopperShown)
      if (hasOwnNet && net !== null && net !== view.selectedNet && kind !== 'sheer') strength *= OTHER_NET_STRENGTH
      if (isHidden && (kind === 'copper' || kind === 'piece')) strength *= HIDDEN_STRENGTH
      const isChosen = kind === 'net-line' && object.userData.isOfReturn && view.selectedNet === this.picture.net
      if (kind === 'net-line') {
        strength *= isChosen ? 1 : isHidden ? NET_LINE.hidden : NET_LINE.near
        uniforms.uLeast.value = isChosen ? CHOSEN_TRACK_PIXELS : NET_LINE.pixels
      }
      object.visible = strength > 0
      uniforms.uOpacity.value = strength
      if (kind === 'copper' && uniforms.uDash) uniforms.uDash.value.set(isHidden ? HIDDEN_DASH_MM.period : 0, HIDDEN_DASH_MM.dash)
      if (kind === 'piece' || kind === 'net-line' || object.userData.isTrack) uniforms.uMode.value = isHidden ? 1 : 0
      if (layer !== null) object.renderOrder = layer === facing ? (kind === 'outline' ? ORDER.nearOutline : ORDER.near) : names.indexOf(layer) * ORDER.layer + (kind === 'outline' ? 0 : 1)
      if (kind === 'picture') object.renderOrder = ORDER.picture
      if (kind === 'net-line') object.renderOrder = ORDER.netLines + names.indexOf(layer!)
      if (kind === 'net-line') colourLines(object.geometry, () => bytes(colours.mark))
      if (kind === 'outline') {
        const { isIdle: isQuiet, vias } = object.userData
        const colour = isQuiet ? bytes(colours.idle, OUTLINE.idle) : bytes(colours.mark, OUTLINE.strength)
        const clear = [...colour.slice(0, 3), 0]
        colourLines(object.geometry, index => !vias || vias[index] < 0 || layerOfVia.get(vias[index]) === layer ? colour : clear)
      }
      if (kind === 'hatch') uniforms.uColour.value.copy(colours.none)
      if (kind === 'piece') colourLines(object.geometry, index => rgba(colourOf(object.userData.pieces[index], colours.field)))
    }
    if (this.barrels) {
      this.barrels.mesh.renderOrder = ORDER.barrels
      this.barrels.order = this.barrels.sides[view.side]
      this.barrels.mesh.userData.write(this.barrels.order)
    }
    this.shownTracks = this.flow?.tracks.map(({ layer }) => layerStrength(layer, view.focus, view.isCopperShown)) ?? []
    this.dashColour = bytes(colours.dash)
  }

  private shownTracks: number[] = []
  private dashColour: number[] = [0, 0, 0, 0]

  setFlowMotion(isShown: boolean, motion: 'normal' | 'still' | number): void {
    this.dashes.forEach((object, index) => {
      object.visible = isShown && (motion === 'still') === (index === 1)
    })
  }

  /** Writes the values and colours of a moment, or of the peak over the run. */
  show(instant: FieldInstant, isPeak: boolean, colours: FieldColours): void {
    if (isPeak) showPeak(this.picture)
    else showMoment(this.picture, instant)
    paint(this.picture, colours)
    for (const { object } of this.entries) {
      const { surface, cells } = object.userData
      if (cells) cells.needsUpdate = true
      else if (surface) object.geometry.getAttribute('aValue').needsUpdate = true
    }
    if (this.barrels) {
      const { mesh, data, order } = this.barrels
      const target = mesh.geometry.getAttribute('aColour')
      order.forEach((index, slot) => (target.array as Uint8Array).set(data.colours.subarray(index * 4, index * 4 + 4), slot * 4))
      target.needsUpdate = true
    }
    if (!this.flow) return
    showFlow(this.flow, instant)
    const { densities, highest } = this.flow
    const [red, green, blue] = this.dashColour
    for (const { geometry } of this.dashes) {
      colourLines(geometry, index => [red, green, blue,
        !isPeak && Math.abs(densities[index]) >= FLOW.leastShare * highest ? 255 * FLOW.strength * this.shownTracks[index] : 0])
    }
    this.writePhases()
  }

  /** Whether dashes are on the move, so that the picture needs another frame. */
  get isMoving(): boolean {
    return !!this.dashes[0]?.visible && this.flow!.highest > 0 && this.flow!.densities.some((density, index) =>
      Math.abs(density) >= FLOW.leastShare * this.flow!.highest && this.shownTracks[index] > 0)
  }

  moveDashes(seconds: number, motion: 'normal' | number = 'normal'): void {
    const { amperes } = this.flow!
    for (let index = 0; index < amperes.length; index++) {
      const speed = motion === 'normal' ? flowSpeed(amperes[index]) : motion
      this.phases[index] = (this.phases[index] + Math.sign(amperes[index]) * speed * seconds) % FLOW.period
    }
    this.writePhases()
  }

  /** The moving dashes take the way they have gone in pixels, the still arrows only the direction. */
  private writePhases(): void {
    this.dashes.forEach(({ geometry }, still) => {
      const phase = geometry.getAttribute('aPhase')
      ;(phase.array as Float32Array).set(still ? this.flow!.amperes : this.phases)
      phase.needsUpdate = true
    })
  }

  dispose(): void {
    for (const { object } of this.entries) {
      object.geometry.dispose()
      object.material.dispose()
      object.userData.cells?.dispose()
    }
    Object.values(this.steps).forEach(texture => texture.dispose())
    this.group.clear()
  }
}

const rgba = (css: string) => [...css.match(/\d+/g)!.map(Number), 255]
