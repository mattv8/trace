import { layerGroups, type LayoutLayer } from './layoutView'
import type { LayoutView } from './useLayoutView'

const layers: LayoutLayer[] = [
  { name: 'Edge.Cuts', file: 'edge', group: 'board' },
  { name: 'F.Silkscreen', file: 'silk', group: 'top' },
  { name: 'F.Cu', file: 'front', group: 'top' },
  { name: 'In1.Cu', file: 'inner', group: 'inner', noFillFile: 'inner-nofill' },
  { name: 'B.Cu', file: 'back', group: 'bottom' },
]

/** A view of a three layer board, for tests of what is drawn on it. */
export function testLayout(more: Partial<LayoutView> = {}): LayoutView {
  const nothing = () => {}
  return {
    layers, groups: layerGroups(layers), legacy: false, isVisible: () => true, setVisible: nothing, preset: null, applyPreset: nothing,
    fillShown: () => false, fillChoice: () => undefined, setFills: nothing, fillLayers: ['In1.Cu'], focus: null, toggleFocus: nothing, stepFocus: nothing,
    clearFocus: nothing, canFlip: true, flipped: false, setFlipped: nothing, labels: true, setLabels: nothing, measuring: false, points: [],
    startMeasure: nothing, addPoint: nothing, stopMeasure: nothing, reset: nothing, ...more,
  }
}
