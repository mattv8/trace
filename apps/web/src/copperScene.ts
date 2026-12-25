import type { BoardVia } from './boardGeometry'
import { isBehind, resultOpacity, resultTracks, toScreen, type BoardView } from './boardView'
import { layersOfVias, viaRings, viasOfEdges } from './copperOutline'
import { coveredPixels, outlineOf, shade, type CopperPixels } from './copperPixels'
import type { FieldMesh, Point } from './fieldData'
import {
  colourOf, isIdle, valueColours, type FieldColours, type FieldPicture, type FieldSurface, type FlowTrack, type ImpedancePiece, type ValueColours,
} from './fieldPicture'
import { shownWidth, trackGaps, widened, type TrackLens } from './trackWidths'

type Canvas = HTMLCanvasElement
type Pen = CanvasRenderingContext2D

export interface SceneRequest {
  picture: FieldPicture
  /** In device pixels. */
  view: BoardView
  /** Device pixels per CSS pixel. */
  ratio: number
  /** Copper layers with a result, the farthest first. */
  layers: string[]
  focus: string | null
  selectedNet: string
  tracks: FlowTrack[]
  vias: BoardVia[]
  colours: FieldColours
  ink: string
  ground: string
  none: string
}

export interface CopperScene {
  /** Draws the colours that the picture holds now, for a view that may have moved since the scene was made. */
  draw(pen: Pen, view: BoardView): void
}

/** Pale around copper that shows something, dark around copper that carries nothing. */
const OUTLINE_ALPHA = 0.33
const IDLE_OUTLINE_ALPHA = 0.7
const THIN = { width: 1.2, front: 0.6, behind: 0.4 }
/** The track whose return path is shown. */
const CHOSEN_TRACK_PX = 2.5
const OTHER_TRACKS_SHARE = 0.25
/** Copper on the far side is dashed. */
const DASH_MM = 1
const GAP_MM = 0.34
const LEAST_DASH_PX = 7.5
const HATCH_PX = 6

/** The pixels are mixed here and not by the graphics card, so they stay in memory instead of moving there and back. */
export const ON_CPU: CanvasRenderingContext2DSettings = { willReadFrequently: true }

function canvasOf(width: number, height: number): { canvas: Canvas; pen: Pen } {
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  return { canvas, pen: canvas.getContext('2d', ON_CPU)! }
}

const isMesh = (surface: FieldSurface): surface is FieldSurface & { geometry: FieldMesh } => 'triangles' in surface.geometry

function dashes(view: BoardView, ratio: number): number[] {
  const longer = Math.max(1, LEAST_DASH_PX * ratio / (DASH_MM * view.scale))
  return [DASH_MM * view.scale * longer, GAP_MM * view.scale * longer]
}

function line(pen: Pen, view: BoardView, from: Point, to: Point) {
  pen.beginPath()
  pen.moveTo(...toScreen(view, from))
  pen.lineTo(...toScreen(view, to))
  pen.stroke()
}

interface ShownTrack { track: FlowTrack; width: number }

/** Marks the gaps of dashed tracks on a layer behind the viewed side. */
function gapsOf(layer: string, { view, ratio }: SceneRequest, tracks: ShownTrack[]): Uint8Array {
  const { canvas, pen } = canvasOf(view.width, view.height)
  const [dash, gap] = dashes(view, ratio)
  pen.setLineDash([gap, dash])
  pen.lineDashOffset = -dash
  for (const { track, width } of tracks) {
    if (track.layer !== layer) continue
    pen.lineWidth = width + 2 * ratio
    line(pen, view, track.from, track.to)
  }
  const { data } = pen.getImageData(0, 0, canvas.width, canvas.height)
  return Uint8Array.from({ length: canvas.width * canvas.height }, (_, pixel) => data[pixel * 4 + 3] > 127 ? 1 : 0)
}

function drawOutline(pen: Pen, view: BoardView, edges: Uint32Array, positions: Float32Array, isShown: (edge: number) => boolean) {
  const at = (point: number) => toScreen(view, [positions[point * 2], positions[point * 2 + 1]])
  pen.beginPath()
  for (let edge = 0; edge < edges.length / 2; edge++) {
    if (!isShown(edge)) continue
    const [x0, y0] = at(edges[edge * 2]), [x1, y1] = at(edges[edge * 2 + 1])
    if (Math.max(x0, x1) < 0 || Math.min(x0, x1) > view.width || Math.max(y0, y1) < 0 || Math.min(y0, y1) > view.height) continue
    pen.moveTo(x0, y0)
    pen.lineTo(x1, y1)
  }
  pen.stroke()
}

function hatch(ratio: number, colour: string): CanvasPattern {
  const size = HATCH_PX * ratio
  const { canvas, pen } = canvasOf(size, size)
  pen.strokeStyle = colour
  pen.lineWidth = ratio
  pen.beginPath()
  for (const [x0, y0, x1, y1] of [[0, 0, size, size], [size, 0, 0, size]]) {
    pen.moveTo(x0, y0)
    pen.lineTo(x1, y1)
  }
  pen.stroke()
  return pen.createPattern(canvas, 'repeat')!
}

function fillMesh(pen: Pen, view: BoardView, { positions, triangles }: FieldMesh) {
  pen.beginPath()
  for (let t = 0; t < triangles.length; t += 3) {
    for (let corner = 0; corner < 3; corner++) {
      const point = triangles[t + corner]
      const at = toScreen(view, [positions[point * 2], positions[point * 2 + 1]])
      if (corner) pen.lineTo(...at)
      else pen.moveTo(...at)
    }
    pen.closePath()
  }
  pen.fill()
}

/** The outlines of all copper with a result. Idle copper comes first and is dark, so it does not compete with the colours. */
function drawOutlines(pen: Pen, request: SceneRequest, positionsOf: (mesh: FieldMesh) => Float32Array) {
  const { picture, view, layers, vias, ink, ground } = request
  const without = new Set(picture.netsWithoutValue)
  const surfaces = new Map(picture.surfaces.filter(surface => surface.look === 'copper').map(surface => [surface.geometry, surface]))
  const rings = viaRings(picture.data.vias, vias)
  const outlines = picture.data.copper.flatMap(mesh => {
    if (mesh.form !== 'mesh' || !layers.includes(mesh.layer)) return []
    const surface = surfaces.get(mesh)
    if (!surface && !without.has(mesh.net)) return []
    const edges = outlineOf(mesh)
    return [{ mesh, layer: mesh.layer, edges, vias: viasOfEdges(edges, mesh, rings), isQuiet: !!surface && isIdle(picture, surface) }]
  }).sort((a, b) => Number(b.isQuiet) - Number(a.isQuiet))
  const layerOf = layersOfVias(outlines, [...layers].reverse())
  for (const { mesh, edges, vias: viaOf, isQuiet } of outlines) {
    pen.strokeStyle = isQuiet ? ground : ink
    pen.globalAlpha = resultOpacity({ ...request, net: mesh.net, quantity: picture.quantity }) * (isQuiet ? IDLE_OUTLINE_ALPHA : OUTLINE_ALPHA)
    drawOutline(pen, view, edges, positionsOf(mesh), edge => viaOf[edge] < 0 || layerOf.get(viaOf[edge]) === mesh.layer)
  }
}

const tracksOfPieces = new WeakMap<ImpedancePiece[], FlowTrack[]>()

function drawPieces(pen: Pen, request: SceneRequest, lens: TrackLens) {
  const { picture, view, ratio, layers, colours, ink } = request
  const { pieces, data } = picture
  const tracks = tracksOfPieces.get(pieces) ?? resultTracks(pieces)
  tracksOfPieces.set(pieces, tracks)
  const gaps = trackGaps(tracks, data.copper)
  const inOrder = pieces.map((piece, index) => ({ piece, track: tracks[index], width: shownWidth(piece.width_mm, gaps[index], lens) }))
    .filter(({ piece }) => layers.includes(piece.layer)).sort((a, b) => layers.indexOf(a.piece.layer) - layers.indexOf(b.piece.layer))
  for (const { piece, track, width } of inOrder) {
    const behind = isBehind(piece.layer, view.mirrored)
    const opacity = resultOpacity({ ...request, net: piece.net, quantity: picture.quantity })
    pen.strokeStyle = ink
    pen.globalAlpha = opacity * OUTLINE_ALPHA
    pen.lineWidth = width + 2 * ratio
    line(pen, view, track.from, track.to)
    pen.globalAlpha = opacity
    pen.strokeStyle = colourOf(piece, colours)
    pen.lineWidth = width
    pen.lineCap = behind ? 'butt' : 'round'
    pen.setLineDash(behind ? dashes(view, ratio) : [])
    line(pen, view, track.from, track.to)
    pen.lineCap = 'round'
    pen.setLineDash([])
  }
}

/** The tracks themselves over a picture that does not colour them. */
function drawThinTracks(pen: Pen, request: SceneRequest) {
  const { picture, view, ratio, layers, tracks, ink, selectedNet } = request
  const isReturn = picture.quantity === 'return-path'
  pen.strokeStyle = ink
  for (const track of tracks) {
    if (!layers.includes(track.layer)) continue
    const behind = isBehind(track.layer, view.mirrored)
    const isChosen = isReturn && track.net === selectedNet
    const share = isReturn && selectedNet ? OTHER_TRACKS_SHARE : 1
    pen.lineWidth = (isChosen ? CHOSEN_TRACK_PX : THIN.width) * ratio
    pen.globalAlpha = resultOpacity({ ...request, net: track.net, quantity: picture.quantity }) * (isChosen ? 1 : share * (behind ? THIN.behind : THIN.front))
    pen.setLineDash(behind ? [4 * ratio, 3 * ratio] : [])
    line(pen, view, track.from, track.to)
  }
}

/** Everything that stays the same while time moves: outlines, impedance, thin tracks and copper without a value. */
function drawStill(pen: Pen, request: SceneRequest, lens: TrackLens, positionsOf: (mesh: FieldMesh) => Float32Array) {
  const { picture, view, ratio, layers, none } = request
  pen.lineCap = 'round'
  pen.lineJoin = 'round'
  pen.lineWidth = ratio
  drawOutlines(pen, request, positionsOf)

  pen.fillStyle = hatch(ratio, none)
  for (const item of picture.data.copper) {
    if (item.form !== 'mesh' || !layers.includes(item.layer) || !picture.netsWithoutValue.includes(item.net)) continue
    pen.globalAlpha = resultOpacity({ ...request, net: item.net, quantity: picture.quantity })
    fillMesh(pen, view, item)
  }
  drawPieces(pen, request, lens)
  const isFieldPicture = picture.surfaces.length > 0 && picture.surfaces.every(surface => surface.look === 'sheer')
  if (isFieldPicture) drawThinTracks(pen, request)
}

interface CopperPart { covered: CopperPixels; values: Float32Array; colours: ValueColours; opacity: number }

export function copperScene(request: SceneRequest): CopperScene {
  const { picture, view, ratio, layers, tracks, vias, ground } = request
  const lens = { pixelsPerMm: view.scale, ratio }
  const freeGaps = trackGaps(tracks, picture.data.copper)
  const shownTracks = tracks.map((track, index) => ({ track, width: shownWidth(track.widthMm, freeGaps[index], lens) }))
  const positionsOf = (mesh: FieldMesh) => widened(mesh, tracks, freeGaps, lens)
  const opacityOf = (net: string | null) => resultOpacity({ ...request, net, quantity: picture.quantity })
  const inOrder = picture.surfaces.filter(surface => surface.layer === null || layers.includes(surface.layer))
    .sort((a, b) => layers.indexOf(a.layer!) - layers.indexOf(b.layer!))
  // The selected net comes last, so nothing that is dimmed covers it.
  const meshes = inOrder.filter(isMesh).sort((a, b) => opacityOf(a.net) - opacityOf(b.net))
  const planes = inOrder.filter(surface => !isMesh(surface)).map(surface => {
    const [columns, rows] = 'size' in surface.geometry ? surface.geometry.size : [0, 0]
    return { surface, ...canvasOf(columns, rows), image: new ImageData(surface.colours, columns, rows) }
  })

  const gaps = new Map(layers.filter(layer => isBehind(layer, view.mirrored) && meshes.some(mesh => mesh.layer === layer && mesh.look === 'copper'))
    .map(layer => [layer, gapsOf(layer, request, shownTracks)]))
  const tables = { copper: valueColours(picture, 'copper', request.colours), sheer: valueColours(picture, 'sheer', request.colours) }
  const parts: CopperPart[] = meshes.map(mesh => ({
    covered: coveredPixels(mesh.look === 'copper' ? { ...mesh.geometry, positions: positionsOf(mesh.geometry) } : mesh.geometry, view, mesh.look === 'copper' ? gaps.get(mesh.layer!) ?? null : null),
    values: mesh.values, colours: tables[mesh.look], opacity: opacityOf(mesh.net),
  })).filter(part => part.covered.pixels.length)

  const copper = parts.length ? canvasOf(view.width, view.height) : null
  const image = copper?.pen.createImageData(view.width, view.height)
  const words = image && new Uint32Array(image.data.buffer)
  const still = canvasOf(view.width, view.height)
  drawStill(still.pen, request, lens, positionsOf)

  const barrels = (picture.barrels?.vias ?? []).map((via, index) => {
    const size = vias.find(item => Math.hypot(item.x - via.at_mm[0], item.y - via.at_mm[1]) < 0.01)?.size ?? via.drill_mm * 2
    return { via, index, size, opacity: opacityOf(via.net), isShown: layers.includes(via.from) || layers.includes(via.to) }
  }).filter(barrel => barrel.isShown)

  function drawBarrels(pen: Pen, now: BoardView) {
    const colours = picture.barrels!.colours
    for (const { via, index, size, opacity } of barrels) {
      const [x, y] = toScreen(now, via.at_mm)
      pen.globalAlpha = opacity
      pen.fillStyle = `rgb(${colours[index * 4]}, ${colours[index * 4 + 1]}, ${colours[index * 4 + 2]})`
      pen.beginPath()
      pen.arc(x, y, size / 2 * now.scale, 0, 2 * Math.PI)
      pen.fill()
      pen.fillStyle = ground
      pen.beginPath()
      pen.arc(x, y, via.drill_mm / 2 * now.scale, 0, 2 * Math.PI)
      pen.fill()
    }
    pen.globalAlpha = 1
  }

  return {
    draw(pen, now) {
      pen.setTransform(1, 0, 0, 1, 0, 0)
      pen.clearRect(0, 0, now.width, now.height)
      for (const { surface, canvas, pen: own, image: cells } of planes) {
        if (!('size' in surface.geometry)) continue
        const { origin_mm: origin, pitch_mm: pitch, size } = surface.geometry
        own.putImageData(cells, 0, 0)
        const [x, y] = toScreen(now, origin)
        pen.setTransform((now.mirrored ? -1 : 1) * now.scale * pitch, 0, 0, now.scale * pitch, x, y)
        pen.globalAlpha = opacityOf(surface.net)
        pen.imageSmoothingQuality = 'high'
        pen.drawImage(canvas, 0, 0, size[0], size[1])
      }
      pen.globalAlpha = 1
      const grown = now.scale / view.scale
      pen.setTransform(grown, 0, 0, grown, now.x - view.x * grown, now.y - view.y * grown)
      if (copper && image && words) {
        for (const { covered, values, colours, opacity } of parts) shade(words, covered, values, colours, opacity)
        copper.pen.putImageData(image, 0, 0)
        pen.drawImage(copper.canvas, 0, 0)
      }
      if (barrels.length) {
        pen.setTransform(1, 0, 0, 1, 0, 0)
        drawBarrels(pen, now)
        pen.setTransform(grown, 0, 0, grown, now.x - view.x * grown, now.y - view.y * grown)
      }
      pen.drawImage(still.canvas, 0, 0)
    },
  }
}
