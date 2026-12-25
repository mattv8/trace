import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as THREE from 'three'
import type { FieldData } from './fieldData'
import type { FieldPicture } from './fieldPicture'
import { BoardMarks, type MarksLens, type MarksShown } from './fieldModelMarks'
import { hatchMaterial } from './fieldModelMaterials'

/** As much of an element as the marks use. */
class TestElement {
  className = ''
  textContent = ''
  hidden = false
  dataset = {}
  style: Record<string, string> = {}
  children: TestElement[] = []
  offsetWidth = 50
  offsetHeight = 18
  classList = { contains: (name: string) => this.className.split(' ').includes(name), toggle() {} }
  setAttribute() {}
  append(child: TestElement) { this.children.push(child) }
  replaceChildren() { this.children = [] }
}

const layers = [{ name: 'F.Cu', model_z_mm: 1.5 }, { name: 'B.Cu', model_z_mm: 0 }]
const data = { header: { pads: [], places: [], layers } } as unknown as FieldData
const picture = {
  data, heightMm: 0, pieces: [], quantity: 'electric-stress', gaps: [{ place: 'gap-1', from: [10, 10], to: [11, 10], layer: 'F.Cu', label: '25 V/mm' }],
} as unknown as FieldPicture
const lens: MarksLens = { side: 'top', width: 400, height: 300, project: ([x, y]) => ({ x: x * 10, y: y * 10 }), pixelsPerMm: () => 10 }

function drawn(arePlacesShown: boolean): string[] {
  const marks = new BoardMarks()
  const shown: MarksShown = { picture, channels: null, arePlacesShown, place: null, pointed: null, part: '', chosenNet: '', isCopperShown: () => true, focus: null }
  marks.show(shown)
  marks.place(lens)
  return (marks.element as unknown as TestElement).children.map(child => child.textContent || child.className)
}

describe('marks over the model', () => {
  beforeEach(() => { vi.stubGlobal('document', { createElement: () => new TestElement() }) })
  afterEach(() => vi.unstubAllGlobals())

  it('ring the gaps and name the highest value', () => {
    expect(drawn(true)).toEqual(['board-mark board-mark-gap', '25 V/mm'])
  })
  it('leave out gaps and value with Places off, as in Layout', () => {
    expect(drawn(false)).toEqual([])
  })
})

it('hatches in CSS pixels, whatever the screen', () => {
  const shared = { uPixelRatio: { value: 1 }, uCanvasHeight: { value: 1 }, uMmPerPixel: { value: 1 } }
  const { uniforms } = hatchMaterial(shared, new THREE.Color())
  shared.uPixelRatio.value = 2
  expect(uniforms.uPixelRatio.value).toBe(2)
})
