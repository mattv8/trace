import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import type { GLTF } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { mergeGeometries } from 'three/examples/jsm/utils/BufferGeometryUtils.js'
import type { BoardVia } from './boardGeometry'
import type { BoardHint } from './boardHint'
import type { PadTarget } from './FieldPadActions'
import type { FieldClock } from './fieldClock'
import { spotAt, type Point } from './fieldData'
import type { FlowTrack } from './fieldPicture'
import { besideTrack, facingLayer, layerStrength, sliceHeight, type BoardSide } from './fieldModelGeometry'
import { ResultLayers, type LayerColours } from './fieldModelLayers'
import { BoardMarks, type MarksHintContext, type MarksLens, type MarksShown } from './fieldModelMarks'
import { flowMotion, framesInView, type Frames } from './flowMarks'
import { DRAG_THRESHOLD_PX } from './geometry'

const MM = 1000
const MOVE_MS = 250
/** Dashes alone do not need every frame of the screen. */
const DASH_FRAME_MS = 30
const LONGEST_STEP_S = 0.1
const REACH_PIXELS = { fine: 12, coarse: 22 }
const TRACK_REACH_PIXELS = 5
const LEAST_PART_OPACITY = 0.45
/** The board steps back behind the results, as in KiCad's own ray-traced picture. */
const BOARD_SHADE = 0.2
const FIT_MARGIN = 1.06
// A little off the vertical, so that Top and Bottom are turned like the Layout view and its mirrored back.
const directions = { top: [0, 1, 1e-4], bottom: [0, -1, -1e-4], corner: [0.35, 1, 0.85] } satisfies Record<string, [number, number, number]>
/** A chosen place closer than this to the edge of the canvas is moved to its middle. */
const PLACE_MARGIN_PIXELS = 40
export type LookFrom = keyof typeof directions
export interface PartsShown { board: boolean; components: boolean }

/** Everything that decides how results lie on the model. Null shows KiCad's model alone. */
export interface ResultsShown extends MarksShown {
  selectedNet: string
  vias: BoardVia[]
  tracks: FlowTrack[]
  clock: FieldClock
  isPeak: boolean
  isFlowShown: boolean
  model: { opacity: number; board: boolean; components: boolean }
  colours: LayerColours
}

export interface SceneEvents {
  onPart(ref: string): void
  onNet(net: string): void
  onPad(target: PadTarget): void
}

const calm = () => window.matchMedia('(prefers-reduced-motion: reduce)')

export class BoardScene {
  private readonly renderer: THREE.WebGLRenderer
  private readonly scene = new THREE.Scene()
  private readonly results = new THREE.Scene()
  private readonly camera: THREE.PerspectiveCamera
  private readonly controls: OrbitControls
  private readonly observer: ResizeObserver
  private readonly marks = new BoardMarks()
  private readonly model: ModelParts
  private readonly box: THREE.Box3
  private readonly sphere: THREE.Sphere
  private readonly radius: number
  private readonly lens = { uPixelRatio: { value: 1 }, uCanvasHeight: { value: 1 }, uMmPerPixel: { value: 1 } }
  private shown: ResultsShown | null = null
  private modelVisibility: PartsShown = { board: true, components: true }
  private layers: ResultLayers | null = null
  private stopClock: (() => void) | null = null
  private readonly frames: Frames
  private readonly calm = calm()
  private drawnAt = 0
  private flight: { from: Pose; to: Pose; start: number } | null = null
  private home: LookFrom
  private side: BoardSide | null = null
  private isValueStale = false
  private pressed: { id: number; x: number; y: number } | null = null
  private clickedWith: string | null = null
  private readonly pointers = new Set<number>()

  setHint(hint: BoardHint | null): void {
    if (!this.marks.setHint(hint)) return
    if (this.shown || this.marks.hasHintContext) this.marks.place(this.marksLens())
  }

  /** What hints are drawn from while the model stands alone. */
  setHintContext(context: MarksHintContext | null): void {
    this.marks.setHintContext(context)
    if (this.marks.hasHint) this.marks.place(this.marksLens())
  }

  constructor(private readonly host: HTMLElement, gltf: GLTF, private readonly events: SceneEvents, start: LookFrom) {
    this.scene.add(gltf.scene)
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x445050, 2.4))
    const light = new THREE.DirectionalLight(0xffffff, 2)
    light.position.set(2, 5, 4)
    this.scene.add(light)
    this.box = new THREE.Box3().setFromObject(gltf.scene)
    this.sphere = this.box.getBoundingSphere(new THREE.Sphere())
    if (this.box.isEmpty() || !Number.isFinite(this.sphere.radius)) throw new Error('Empty 3D model')
    this.radius = Math.max(this.sphere.radius, 0.001)
    this.camera = new THREE.PerspectiveCamera(40, 1, this.radius / 1000, this.radius * 1000)
    this.renderer = createRenderer()
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
    this.lens.uPixelRatio.value = this.renderer.getPixelRatio()
    this.frames = framesInView(host, this.advance)
    this.calm.addEventListener('change', this.followMotion)
    this.model = new ModelParts(gltf.scene, this.scene)
    host.append(this.renderer.domElement, this.marks.element)
    this.controls = new OrbitControls(this.camera, this.renderer.domElement)
    this.controls.minDistance = this.radius * 0.05
    this.controls.maxDistance = this.radius * 100
    this.renderer.domElement.style.touchAction = 'pan-y'
    this.home = start
    this.resize()
    this.apply(this.poseFrom(start))
    this.controls.addEventListener('change', this.invalidate)
    this.controls.addEventListener('start', this.stopFlight)
    this.observer = new ResizeObserver(() => {
      this.resize()
      this.draw()
      if (this.layers?.isMoving) this.invalidate()
    })
    this.observer.observe(host)
    const canvas = this.renderer.domElement
    canvas.addEventListener('pointerdown', this.press)
    canvas.addEventListener('pointerup', this.release)
    canvas.addEventListener('click', this.click)
    canvas.addEventListener('pointercancel', this.leave)
    canvas.addEventListener('pointermove', this.hover)
    canvas.addEventListener('pointerleave', this.hover)
  }

  dispose(): void {
    this.frames.stop()
    this.calm.removeEventListener('change', this.followMotion)
    this.observer.disconnect()
    this.stopClock?.()
    this.layers?.dispose()
    this.controls.dispose()
    this.model.dispose()
    this.renderer.dispose()
    // Browsers keep only a few contexts, and free a lost one at once.
    this.renderer.forceContextLoss()
    this.renderer.domElement.remove()
    this.marks.element.remove()
  }

  // --- What is shown -------------------------------------------------------------------------------------------------------------------

  setModelVisibility(next: PartsShown): void {
    if (next.board === this.modelVisibility.board && next.components === this.modelVisibility.components) return
    this.modelVisibility = { ...next }
    this.invalidate()
  }

  show(next: ResultsShown | null): void {
    const before = this.shown
    this.shown = next
    if (next?.picture !== before?.picture || next?.tracks !== before?.tracks || next?.vias !== before?.vias) {
      this.layers?.dispose()
      this.results.clear()
      this.layers = next && new ResultLayers(next.picture, next, this.lens)
      this.layers?.group.scale.setScalar(1 / MM)
      if (this.layers) this.results.add(this.layers.group)
    }
    if (next?.clock !== before?.clock) {
      this.stopClock?.()
      this.stopClock = next?.clock.subscribe(this.followClock) ?? null
    }
    this.marks.show(next)
    this.side = null
    this.isValueStale = true
    this.invalidate()
  }

  private readonly followClock = () => {
    if (!this.shown || this.shown.isPeak || this.shown.picture.still) return
    this.isValueStale = true
    this.invalidate()
  }

  private readonly followMotion = () => {
    this.isValueStale = true
    this.invalidate()
  }

  private readonly invalidate = () => {
    this.frames.wake()
  }

  private readonly advance = (now: number): boolean => {
    const wasMoving = !!this.layers?.isMoving
    const isOnlyDashes = !this.isValueStale && !this.flight && now - this.drawnAt < DASH_FRAME_MS && this.layers?.isMoving && !this.isCameraMoved
    if (!isOnlyDashes) {
      if (this.flight) this.fly(now)
      this.draw(wasMoving ? Math.min((now - this.drawnAt) / 1000, LONGEST_STEP_S) : 0)
      this.drawnAt = now
    }
    return !!this.flight || !!this.layers?.isMoving
  }

  private get isCameraMoved(): boolean {
    return !this.drawnFrom.equals(this.camera.matrixWorld)
  }

  private readonly drawnFrom = new THREE.Matrix4()

  private motion(): 'normal' | 'still' | number {
    if (!this.shown) return 'still'
    const { picture, clock } = this.shown
    return flowMotion({ reduced: this.calm.matches, playing: clock.get().playing, analysis: picture.data.header.analysis, sampleCount: picture.data.axis.length })
  }

  private draw(seconds = 0): void {
    if (!this.host.clientWidth || !this.host.clientHeight) return
    this.camera.updateMatrixWorld()
    const isMoved = this.isCameraMoved || this.side === null
    this.drawnFrom.copy(this.camera.matrixWorld)
    if (!this.shown || !this.layers) {
      this.model.useOriginal(this.modelVisibility)
      this.renderer.autoClear = true
      this.renderer.render(this.scene, this.camera)
      this.side = this.sideInView
      if (isMoved && this.marks.hasHint) this.marks.place(this.marksLens())
      return
    }
    this.updateSide(this.shown, this.layers)
    const motion = this.motion()
    this.layers.setFlowMotion(this.shown.isFlowShown && !this.shown.isPeak, motion)
    if (this.isValueStale) {
      this.layers.show(this.shown.clock.get(), this.shown.isPeak, this.shown.colours.field)
      this.isValueStale = false
    }
    if (seconds && this.layers.isMoving && motion !== 'still') this.layers.moveDashes(seconds, motion)
    this.lens.uMmPerPixel.value = this.pixelSize(this.camera.position.distanceTo(this.controls.target)) * MM
    this.drawResults(this.shown.model)
    if (isMoved) this.marks.place(this.marksLens())
  }

  private get sideInView(): BoardSide {
    return this.camera.position.y >= this.sphere.center.y ? 'top' : 'bottom'
  }

  private updateSide(shown: ResultsShown, layers: ResultLayers): void {
    const side = this.sideInView
    if (side === this.side) return
    this.side = side
    layers.arrange({
      side, isBoardShown: shown.model.board, isCopperShown: shown.isCopperShown, focus: shown.focus, selectedNet: shown.selectedNet,
    }, shown.colours)
    this.isValueStale = true
  }

  /** The model as one translucent picture, the results over it, and the parts in front of the results once more. */
  private drawResults({ opacity, board, components }: ResultsShown['model']): void {
    const { renderer, scene, camera, model } = this
    renderer.autoClear = false
    renderer.clear()
    if (board || components) {
      model.drawDepth(() => renderer.render(scene, camera), { board, components })
      model.drawColour(() => renderer.render(scene, camera), { board, components }, opacity)
    }
    renderer.render(this.results, camera)
    if (!components) return
    if (!board) {
      renderer.clearDepth()
      model.drawDepth(() => renderer.render(scene, camera), { board: true, components: true })
    }
    model.drawColour(() => renderer.render(scene, camera), { board: false, components: true }, Math.max(LEAST_PART_OPACITY, opacity))
  }

  // --- Camera --------------------------------------------------------------------------------------------------------------------------

  /** Metres per CSS pixel at a distance from the camera. */
  private pixelSize(distance: number): number {
    return 2 * distance * Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2)) / (this.host.clientHeight || 1)
  }

  private resize(): void {
    const width = this.host.clientWidth || 1
    const height = this.host.clientHeight || 1
    this.renderer.setSize(width, height)
    this.lens.uCanvasHeight.value = height
    this.camera.aspect = width / height
    this.camera.updateProjectionMatrix()
    this.side = null
  }

  private poseFrom(from: LookFrom): Pose {
    const vertical = Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2))
    const horizontal = vertical * this.camera.aspect
    const target = this.sphere.center.clone()
    const size = this.box.getSize(new THREE.Vector3())
    if (from === 'corner') {
      const [x, y, z] = directions.corner
      // The long side of the board lies across.
      const offset = (size.z > size.x ? new THREE.Vector3(z, y, x) : new THREE.Vector3(x, y, z)).normalize()
      return { target, offset: offset.multiplyScalar(boxDistance(size, offset, { horizontal, vertical }) * FIT_MARGIN) }
    }
    const direction = new THREE.Vector3(...directions[from]).normalize()
    return { target, offset: direction.multiplyScalar(size.y / 2 + Math.max(size.x / 2 / horizontal, size.z / 2 / vertical) * FIT_MARGIN) }
  }

  private apply({ target, offset }: Pose): void {
    this.camera.position.copy(target).add(offset)
    this.camera.near = this.radius / 1000
    this.camera.far = offset.length() + this.radius * 200
    this.camera.updateProjectionMatrix()
    this.controls.target.copy(target)
    this.controls.update()
    this.invalidate()
  }

  private moveTo(to: Pose): void {
    if (this.calm.matches) this.apply(to)
    else {
      this.flight = { from: { target: this.controls.target.clone(), offset: this.camera.position.clone().sub(this.controls.target) }, to, start: performance.now() }
      this.invalidate()
    }
  }

  private fly(now: number): void {
    const { from, to, start } = this.flight!
    const part = Math.min(Math.max((now - start) / MOVE_MS, 0), 1)
    const eased = part * part * (3 - 2 * part)
    if (part === 1) this.flight = null
    this.apply({ target: from.target.clone().lerp(to.target, eased), offset: part === 1 ? to.offset : turned(from.offset, to.offset, eased) })
  }

  private readonly stopFlight = () => { this.flight = null }

  fit(): void {
    if (this.shown) this.moveTo(this.poseFrom(this.home))
    else this.apply(this.poseFrom(this.home))
  }

  look(from: LookFrom): void {
    this.home = from
    this.moveTo(this.poseFrom(from))
  }

  /** Moves the board only if the place is out of view. */
  reveal(at: Point): void {
    const { clientWidth: width, clientHeight: height } = this.host
    const seen = this.marksLens().project(at, this.sphere.center.y * MM)
    const isInside = (place: number, length: number) => place >= PLACE_MARGIN_PIXELS && place <= length - PLACE_MARGIN_PIXELS
    if (seen && isInside(seen.x, width) && isInside(seen.y, height)) return
    const target = new THREE.Vector3(at[0] / MM, this.sphere.center.y, at[1] / MM)
    this.moveTo({ target, offset: this.camera.position.clone().sub(this.controls.target) })
  }

  zoom(factor: number): void {
    this.flight = null
    const offset = this.camera.position.clone().sub(this.controls.target).multiplyScalar(1 / factor)
    offset.clampLength(this.controls.minDistance, this.controls.maxDistance)
    this.camera.position.copy(this.controls.target).add(offset)
    this.controls.update()
  }

  // --- Marks and clicks ------------------------------------------------------------------------------------------------------------------

  private marksLens(): MarksLens {
    const { clientWidth: width, clientHeight: height } = this.host
    const world = ([x, y]: Point, up: number) => new THREE.Vector3(x / MM, up / MM, y / MM)
    return {
      side: this.side ?? 'top', width, height,
      project: (at, up) => {
        const point = world(at, up).project(this.camera)
        return point.z < 1 ? { x: (point.x + 1) / 2 * width, y: (1 - point.y) / 2 * height } : null
      },
      pixelsPerMm: (at, up) => 1 / (this.pixelSize(world(at, up).distanceTo(this.camera.position)) * MM),
    }
  }

  private readonly press = (event: PointerEvent) => {
    this.pointers.add(event.pointerId)
    this.pressed = this.pointers.size === 1 && event.button === 0 ? { id: event.pointerId, x: event.clientX, y: event.clientY } : null
  }

  private readonly hover = (event: PointerEvent) => {
    if (!this.shown || event.pointerType === 'touch') return
    const [x, y] = this.onCanvas(event)
    const isOver = event.type !== 'pointerleave' && !event.buttons
    const found = isOver ? this.marks.padAt(x, y, REACH_PIXELS.fine, this.marksLens()) : null
    if (this.marks.hover(found?.pad ?? null)) this.marks.place(this.marksLens())
  }

  private onCanvas({ clientX, clientY }: PointerEvent): Point {
    const canvas = this.renderer.domElement.getBoundingClientRect()
    return [clientX - canvas.left, clientY - canvas.top]
  }

  private readonly leave = (event: PointerEvent) => {
    this.pointers.delete(event.pointerId)
    this.pressed = null
  }

  private readonly release = (event: PointerEvent) => {
    const { pressed } = this
    this.leave(event)
    const isClick = pressed?.id === event.pointerId && Math.hypot(event.clientX - pressed.x, event.clientY - pressed.y) < DRAG_THRESHOLD_PX
    this.clickedWith = isClick ? event.pointerType : null
  }

  // Not while the pointer is released: the browser would take that for a click beside the actions just opened, and close them.
  private readonly click = ({ clientX, clientY }: MouseEvent): void => {
    const pointerType = this.clickedWith
    this.clickedWith = null
    if (!this.shown || pointerType === null) return
    const canvas = this.renderer.domElement.getBoundingClientRect()
    const [x, y] = [clientX - canvas.left, clientY - canvas.top]
    const found = this.marks.padAt(x, y, pointerType === 'touch' ? REACH_PIXELS.coarse : REACH_PIXELS.fine, this.marksLens())
    if (found) {
      const { ref, pad, net } = found.pad
      this.events.onPad({ ref, pad, net, x: canvas.left + found.x, y: canvas.top + found.y })
      return
    }
    const ray = new THREE.Raycaster()
    ray.setFromCamera(new THREE.Vector2(x / canvas.width * 2 - 1, 1 - y / canvas.height * 2), this.camera)
    const part = this.model.partAt(ray, this.shown.model)
    if (part) {
      this.events.onPart(part)
      return
    }
    const net = this.netAt(ray.ray, this.shown)
    if (net) {
      this.events.onNet(net)
      return
    }
    const { picture } = this.shown
    if (picture.heightMm === null || picture.missing) return
    const spot = this.placeOn(ray.ray, sliceHeight(picture.data.header.layers, picture.heightMm))
    if (spot && this.isOnBoard(spot)) this.events.onPad({ ref: '', pad: '', net: '', x: clientX, y: clientY, spot: [...spot, picture.heightMm] })
  }

  private placeOn(ray: THREE.Ray, heightMm: number): Point | null {
    const hit = ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0, 1, 0), -heightMm / MM), new THREE.Vector3())
    return hit && [hit.x * MM, hit.z * MM]
  }

  private isOnBoard([x, y]: Point): boolean {
    return x >= this.box.min.x * MM && x <= this.box.max.x * MM && y >= this.box.min.z * MM && y <= this.box.max.z * MM
  }

  /** The net of the copper under the pointer, the nearest layer first. Over a picture of planes only tracks count. */
  private netAt(ray: THREE.Ray, { picture, tracks, isCopperShown, focus }: ResultsShown): string | null {
    const facing = facingLayer(this.side ?? 'top')
    const layers = picture.data.header.layers.filter(layer => layerStrength(layer.name, focus, isCopperShown) > 0)
      .sort((a, b) => Number(b.name === facing) - Number(a.name === facing) || (this.side === 'bottom' ? a.model_z_mm - b.model_z_mm : b.model_z_mm - a.model_z_mm))
    const reach = this.pixelSize(this.camera.position.distanceTo(this.controls.target)) * MM * TRACK_REACH_PIXELS
    const places = layers.map(layer => ({ name: layer.name, at: this.placeOn(ray, layer.model_z_mm) })).filter(place => place.at !== null)
    for (const { name, at } of places) {
      const near = tracks.filter(track => track.layer === name).map(track => ({ track, far: besideTrack(track, at!).far - track.widthMm / 2 }))
        .reduce<{ track: FlowTrack; far: number } | null>((best, entry) => entry.far <= reach && (!best || entry.far < best.far) ? entry : best, null)
      if (near) return near.track.net
      const mesh = picture.data.copper.find(item => item.form === 'mesh' && item.layer === name && spotAt(item, at!))
      if (mesh) return mesh.net
    }
    if (picture.quantity !== 'voltage-drop' && picture.quantity !== 'current-density') return null
    for (const { name, at } of places) {
      const plane = picture.data.copper.find(item => item.form === 'raster' && item.layer === name && spotAt(item, at!))
      if (plane) return plane.net
    }
    return null
  }
}

/** How far a camera must stand from the middle of a box to see all its corners. The view is given as slopes of its edges. */
export function boxDistance(size: THREE.Vector3, towards: THREE.Vector3, { horizontal, vertical }: { horizontal: number; vertical: number }): number {
  const across = new THREE.Vector3(0, 1, 0).cross(towards).normalize()
  const upwards = towards.clone().cross(across)
  const signs = [-0.5, 0.5]
  return Math.max(...signs.flatMap(x => signs.flatMap(y => signs.map(z => {
    const corner = new THREE.Vector3(x * size.x, y * size.y, z * size.z)
    return corner.dot(towards) + Math.max(Math.abs(corner.dot(across)) / horizontal, Math.abs(corner.dot(upwards)) / vertical)
  }))))
}

interface Pose { target: THREE.Vector3; offset: THREE.Vector3 }

/** Between two views around the board, not through it. */
function turned(from: THREE.Vector3, to: THREE.Vector3, part: number): THREE.Vector3 {
  const [a, b] = [from, to].map(offset => new THREE.Spherical().setFromVector3(offset))
  const aside = Math.atan2(Math.sin(b.theta - a.theta), Math.cos(b.theta - a.theta))
  return new THREE.Vector3().setFromSpherical(new THREE.Spherical(
    a.radius + (b.radius - a.radius) * part, a.phi + (b.phi - a.phi) * part, a.theta + aside * part,
  ).makeSafe())
}

export class NoWebGlError extends Error {
  constructor() { super('3D needs WebGL, which is not available here. Layout, Places and probes still work.') }
}

function createRenderer(): THREE.WebGLRenderer {
  try {
    return new THREE.WebGLRenderer({ antialias: true, alpha: true })
  } catch {
    throw new NoWebGlError()
  }
}

/** KiCad's model: as it is, or as board and parts with few draw calls that can be translucent. */
class ModelParts {
  private merged: { board: THREE.Group; components: THREE.Group; materials: THREE.Material[] } | null = null
  private readonly depth = new THREE.MeshBasicMaterial({ colorWrite: false, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 })

  constructor(private readonly original: THREE.Object3D, private readonly scene: THREE.Scene) {
    original.updateMatrixWorld(true)
  }

  // KiCad names the board and its layers "board_PCB", "board_copper" and so on after the file; every part has its reference.
  private isBoard(node: THREE.Object3D): boolean {
    let isNamed = false
    node.traverse(child => { isNamed ||= child.name.startsWith('board_') })
    return isNamed
  }

  /** KiCad puts all parts below one node without a name. */
  private get nodes(): THREE.Object3D[] {
    let { children } = this.original
    while (children.length === 1 && !(children[0] instanceof THREE.Mesh)) children = children[0].children
    return children
  }

  private merge(): NonNullable<ModelParts['merged']> {
    const materials: THREE.Material[] = []
    const mergeAll = (nodes: THREE.Object3D[], shade: number) => {
      const byMaterial = new Map<THREE.Material, THREE.BufferGeometry[]>()
      nodes.forEach(node => node.traverse(child => {
        if (!(child instanceof THREE.Mesh)) return
        const source = child.geometry as THREE.BufferGeometry
        const geometry = new THREE.BufferGeometry()
        geometry.setAttribute('position', source.getAttribute('position').clone())
        if (source.getAttribute('normal')) geometry.setAttribute('normal', source.getAttribute('normal').clone())
        else geometry.computeVertexNormals()
        geometry.setIndex(source.getIndex()?.clone() ?? [...Array(source.getAttribute('position').count).keys()])
        geometry.applyMatrix4(child.matrixWorld)
        byMaterial.set(child.material, [...(byMaterial.get(child.material) ?? []), geometry])
      }))
      const group = new THREE.Group()
      for (const [material, geometries] of byMaterial) {
        const own = material.clone()
        own.userData.opacity = material.opacity
        own.transparent = true
        if (own instanceof THREE.MeshStandardMaterial) own.color.multiplyScalar(shade)
        materials.push(own)
        group.add(new THREE.Mesh(mergeGeometries(geometries), own))
        geometries.forEach(geometry => geometry.dispose())
      }
      this.scene.add(group)
      return group
    }
    const nodes = this.nodes
    return { board: mergeAll(nodes.filter(node => this.isBoard(node)), BOARD_SHADE), components: mergeAll(nodes.filter(node => !this.isBoard(node)), 1), materials }
  }

  private use({ board, components }: PartsShown) {
    this.merged ??= this.merge()
    this.original.visible = false
    this.merged.board.visible = board
    this.merged.components.visible = components
    return this.merged
  }

  useOriginal(shown: PartsShown = { board: true, components: true }): void {
    this.original.visible = shown.board || shown.components
    for (const node of this.nodes) node.visible = this.isBoard(node) ? shown.board : shown.components
    if (this.merged) this.merged.board.visible = this.merged.components.visible = false
  }

  /** Fills only the depth, a little behind the surface, so that the surface itself passes afterwards. */
  drawDepth(render: () => void, shown: PartsShown): void {
    this.use(shown)
    this.scene.overrideMaterial = this.depth
    render()
    this.scene.overrideMaterial = null
  }

  drawColour(render: () => void, shown: PartsShown, opacity: number): void {
    for (const material of this.use(shown).materials) {
      material.opacity = material.userData.opacity * opacity
      material.depthWrite = false
    }
    render()
  }

  /** The reference of the part under the pointer, unless the board hides it. */
  partAt(ray: THREE.Raycaster, { board, components }: PartsShown): string | null {
    if (!components) return null
    const nodes = this.nodes.filter(node => board || !this.isBoard(node))
    const hits = nodes.map(node => ({ node, distance: ray.intersectObject(node)[0]?.distance ?? Infinity }))
    const nearest = hits.reduce<{ node: THREE.Object3D; distance: number } | null>((best, hit) => hit.distance < (best?.distance ?? Infinity) ? hit : best, null)
    return nearest && !this.isBoard(nearest.node) ? nearest.node.userData.name ?? nearest.node.name : null
  }

  dispose(): void {
    const materials = new Set<THREE.Material>([this.depth, ...(this.merged?.materials ?? [])])
    this.scene.traverse(object => {
      if (!(object instanceof THREE.Mesh)) return
      object.geometry.dispose()
      for (const material of Array.isArray(object.material) ? object.material : [object.material]) materials.add(material)
    })
    materials.forEach(material => material.dispose())
  }
}
