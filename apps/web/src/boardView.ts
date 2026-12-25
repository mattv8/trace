import type { BoardGeometry } from './boardGeometry'
import type { FieldQuantity } from './fieldApi'
import type { FieldImpedance, FieldPlace, Point } from './fieldData'
import type { FlowTrack } from './fieldPicture'
import type { Viewport } from './geometry'
import { isCopper, stackOrder } from './layoutView'
import type { LayoutView } from './useLayoutView'

export interface Size { width: number; height: number }

/** From board millimetres to pixels of the canvas. `mirrored` shows the board from below. */
export interface BoardView extends Size { scale: number; x: number; y: number; mirrored: boolean }

/** The part of the canvas that `.viewer-content` takes. */
const CONTENT_SHARE = 0.9

export function boardView(size: Size, [left, top, width, height]: [number, number, number, number], viewport: Viewport, mirrored: boolean): BoardView {
  const scale = Math.min(size.width / width, size.height / height) * CONTENT_SHARE * viewport.zoom
  const across = mirrored ? -scale : scale
  return {
    ...size, scale, mirrored,
    x: size.width / 2 + viewport.x - across * (left + width / 2),
    y: size.height / 2 + viewport.y - scale * (top + height / 2),
  }
}

export function toScreen({ scale, x, y, mirrored }: BoardView, at: Point): Point {
  return [x + (mirrored ? -scale : scale) * at[0], y + scale * at[1]]
}

export function toBoard({ scale, x, y, mirrored }: BoardView, at: Point): Point {
  return [(at[0] - x) / (mirrored ? -scale : scale), (at[1] - y) / scale]
}

/** Copper layers that show a result, the one farthest from the viewer first. */
export function shownCopper(view: LayoutView): string[] {
  const names = stackOrder(view.layers, view.flipped).map(layer => layer.name).filter(isCopper)
  if (view.focus && isCopper(view.focus)) return [view.focus]
  return names.filter(view.isVisible)
}

/** A chosen place on copper that is hidden, or behind another focused layer, needs its own layer in focus. The return path is on other layers than its place. */
export function needsFocus(place: FieldPlace, view: LayoutView): place is FieldPlace & { layer: string } {
  const { kind, layer } = place
  if (!layer || kind === 'detour' || !view.layers.some(item => item.name === layer)) return false
  return !shownCopper(view).includes(layer)
}

const BEHIND_FOCUS = 0.2
const BESIDE_NET = 0.25

/** KiCad's images under a result. */
export function kicadOpacity(name: string, focus: string | null, chosen: number): number {
  if (name === 'Edge.Cuts') return 1
  return focus && focus !== name ? BEHIND_FOCUS : chosen
}

/** The result itself. Return path is all about another net than the selected one, and field pictures belong to none. */
export function resultOpacity({ focus, selectedNet, net, quantity }: {
  focus: string | null; selectedNet: string; net: string | null; quantity: FieldQuantity
}): number {
  const behindFocus = focus && !isCopper(focus) ? BEHIND_FOCUS : 1
  const isOtherNet = !!selectedNet && net !== null && net !== selectedNet && quantity !== 'return-path'
  return behindFocus * (isOtherNet ? BESIDE_NET : 1)
}

const NUMBERS = /-?[\d.]+(?:e[-+]?\d+)?/gi

/** The tracks of the filled board. An arc counts as the line between its ends. */
export function boardTracks(board: BoardGeometry): FlowTrack[] {
  return board.tracks.map(({ net, layer, width, d }) => {
    const numbers = d.match(NUMBERS)!.map(Number)
    return { net, layer, widthMm: width, from: [numbers[0], numbers[1]], to: [numbers.at(-2)!, numbers.at(-1)!] }
  })
}

/** Without the board of its revision, a result still knows the longer tracks. */
export function resultTracks(pieces: FieldImpedance[]): FlowTrack[] {
  return pieces.map(({ net, layer, from_mm: from, to_mm: to, width_mm: widthMm }) => ({ net, layer, from, to, widthMm }))
}

export const isBehind = (layer: string, mirrored: boolean) => layer !== (mirrored ? 'B.Cu' : 'F.Cu')

interface Placeable { at: Point; text: string; order: number }

/** Labels that keep clear of each other; the first ones in `order` win. */
export function withoutOverlap<T extends Placeable>(labels: T[], gap: number): T[] {
  const kept: T[] = []
  const wide = (label: T) => label.text.length * 7 + 10
  for (const label of [...labels].sort((a, b) => a.order - b.order)) {
    const isFree = kept.every(other => Math.abs(other.at[0] - label.at[0]) > (wide(other) + wide(label)) / 2 + gap || Math.abs(other.at[1] - label.at[1]) > 18 + gap)
    if (isFree) kept.push(label)
  }
  return kept
}

/** Ring sizes that keep neighbouring pads apart. */
export function ringRadii(points: Point[], wanted: number, least: number): number[] {
  return points.map((at, index) => {
    let nearest = Infinity
    points.forEach((other, position) => { if (position !== index) nearest = Math.min(nearest, Math.hypot(other[0] - at[0], other[1] - at[1])) })
    return Math.max(least, Math.min(wanted, nearest / 2 - 1))
  })
}
