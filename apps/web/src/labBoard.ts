import { touchesLayer, type BoardGeometry } from './boardGeometry'
import { clipToBoard } from './LayoutCanvas'
import { layerGroups, layoutLayers, type LayoutLayer } from './layoutView'
import type { IoReading } from './labHumanIo'
import type { Component, Project } from './types'
import type { LayoutView } from './useLayoutView'

export function boardJob(project: Project, revision: string): { jobId: string; files: string[] } | null {
  const job = project.jobs.find(item => item.kind === 'preview' && item.revision === revision
    && ['pcb-Edge_Cuts.svg', 'pcb-F_Cu.svg', 'board.kicad_pcb'].every(file => item.files.includes(file)))
  return job ? { jobId: job.id, files: job.files } : null
}

export function topLayers(files: string[]): LayoutLayer[] {
  return layoutLayers(files).filter(layer => ['F.Cu', 'F.Mask', 'F.Silkscreen', 'Edge.Cuts'].includes(layer.name))
}

export function staticView(layers: LayoutLayer[]): LayoutView {
  const noop = () => {}
  return {
    layers, groups: layerGroups(layers), legacy: false, isVisible: () => true, setVisible: noop,
    preset: 'all', applyPreset: noop, fillShown: () => true, setFills: noop, fillLayers: layers.filter(layer => layer.noFillFile).map(layer => layer.name),
    focus: null, toggleFocus: noop, stepFocus: noop, clearFocus: noop, canFlip: false, flipped: false, setFlipped: noop,
    labels: false, setLabels: noop, measuring: false, points: [], startMeasure: noop, addPoint: noop, stopMeasure: noop, reset: noop,
  }
}

export type Mark = { reading: IoReading; box: { x: number; y: number; width: number; height: number }; side: 'top' | 'bottom' }

export function marks(readings: IoReading[], board: BoardGeometry, viewBox: [number, number, number, number], components: Component[] = []): Mark[] {
  const boxes = new Map(board.parts.map(part => [part.ref, part]))
  const placements = new Map(components.map(part => [part.ref, part]))
  return readings.flatMap(reading => {
    const placement = placements.get(reading.part.ref)
    const part = boxes.get(reading.part.ref) ?? (placement && { x: placement.x - 1, y: placement.y - 1, width: 2, height: 2 })
    if (!part) return []
    const pads = board.pads.filter(pad => pad.ref === reading.part.ref)
    const bottom = pads.length > 0 && pads.every(pad => touchesLayer(pad.layers, 'B.Cu') && !touchesLayer(pad.layers, 'F.Cu'))
    const { x, y, width, height } = clipToBoard(part, viewBox)
    return [{ reading, box: { x, y, width, height }, side: bottom ? 'bottom' : 'top' }]
  })
}

export function labelLayouts(items: Mark[], viewBox: [number, number, number, number], pixelsPerUnit: number) {
  const scale = Math.max(pixelsPerUnit, 0.0001)
  const labelHeight = 18 / scale
  const layouts = items.map(mark => {
    const word = mark.reading.part.kind === 'reset' ? 'Reset' : mark.reading.word
    const text = [mark.reading.part.ref, word].filter(Boolean).join(' ')
    const width = (text.length * 7 + 8) / scale
    const box = mark.box
    const x = Math.max(viewBox[0] - labelHeight, Math.min(box.x + box.width / 2 - width / 2, viewBox[0] + viewBox[2] + labelHeight - width))
    const y = box.y + box.height + labelHeight > viewBox[1] + viewBox[3] ? box.y - labelHeight : box.y + box.height
    return { x, y, width, height: labelHeight, text }
  })
  const overlaps = new Set<number>()
  layouts.forEach((a, i) => layouts.slice(i + 1).forEach((b, j) => {
    if (a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height) {
      overlaps.add(i); overlaps.add(i + j + 1)
    }
  }))
  return layouts.map((layout, index) => {
    if (!overlaps.has(index)) return layout
    const text = items[index].reading.part.ref
    const width = (text.length * 7 + 8) / scale
    return { ...layout, x: layout.x + (layout.width - width) / 2, width, text }
  })
}

export function grow(box: Mark['box'], minimum: number): Mark['box'] {
  const width = Math.max(box.width, minimum), height = Math.max(box.height, minimum)
  return { x: box.x - (width - box.width) / 2, y: box.y - (height - box.height) / 2, width, height }
}

export function markName({ reading, side }: Mark): string {
  const { part, word, line, state } = reading
  const name = [part.ref, part.label].filter(Boolean).join(' ')
  const detail = [word, line].filter(Boolean).join('. ')
  const punctuation = state === 'untraced' ? '' : detail ? '.' : ''
  return `${name}: ${detail}${punctuation}${side === 'bottom' ? ' On the bottom side.' : ''}`
}
