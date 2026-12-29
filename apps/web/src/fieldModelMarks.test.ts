import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as THREE from 'three'
import type { FieldData } from './fieldData'
import type { FieldPicture } from './fieldPicture'
import { BoardMarks, type MarksLens, type MarksShown } from './fieldModelMarks'
import { hatchMaterial } from './fieldModelMaterials'
// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { hintTrackHalfWidthPx, type BoardHint } from './boardHint'

/** As much of an element as the marks use. */
class TestElement {
  className = ''
  textContent = ''
  hidden = false
  dataset = {}
  attributes: Record<string, string> = {}
  style: Record<string, string> = {}
  children: TestElement[] = []
  offsetWidth = 50
  offsetHeight = 18
  classList = {
    contains: (name: string) => this.className.split(' ').includes(name),
    toggle: (name: string, force?: boolean) => {
      const classes = new Set(this.className.split(' ').filter(Boolean))
      if (force ?? !classes.has(name)) classes.add(name); else classes.delete(name)
      this.className = [...classes].join(' ')
    },
  }
  setAttribute(name: string, value: string) { this.attributes[name] = value; if (name === 'class') this.className = value }
  removeAttribute(name: string) { delete this.attributes[name] }
  append(...children: TestElement[]) { this.children.push(...children) }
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
  const shown: MarksShown = { picture, channels: null, arePlacesShown, place: null, part: '', chosenNet: '', isCopperShown: () => true, focus: null }
  marks.show(shown)
  marks.place(lens)
  return (marks.element as unknown as TestElement).children.filter(child => child.className !== 'board-hint-svg').map(child => child.textContent || child.className)
}

describe('marks over the model', () => {
  beforeEach(() => { vi.stubGlobal('document', { createElement: () => new TestElement(), createElementNS: () => new TestElement() }) })
  afterEach(() => vi.unstubAllGlobals())

  it('ring the gaps and name the highest value', () => {
    expect(drawn(true)).toEqual(['board-mark board-mark-gap', '25 V/mm'])
  })
  it('leave out gaps and value with Places off, as in Layout', () => {
    expect(drawn(false)).toEqual([])
  })

  it('updates hints and dimming without rebuilding marks', () => {
    const marks = new BoardMarks()
    marks.show({ picture, channels: null, arePlacesShown: true, place: null, part: '', chosenNet: '', isCopperShown: () => true, focus: null })
    const root = marks.element as unknown as TestElement
    const gap = root.children[0], svg = root.children.at(-1)!
    const show = vi.spyOn(marks, 'show')
    const hint: BoardHint = { kind: 'point', at: [10, 10], label: 'Point' }
    expect(marks.setHint(hint)).toBe(true)
    marks.place(lens)
    expect(show).not.toHaveBeenCalled()
    expect(gap.classList.contains('board-mark-dimmed')).toBe(true)
    expect(svg.children[0].attributes['data-board-hint']).toBe('point')
    expect(marks.setHint(hint)).toBe(false)
    marks.setHint(null)
    expect(svg.children).toHaveLength(0)
    expect(gap.classList.contains('board-mark-dimmed')).toBe(false)
  })

  it('projects a far-side pad at its layer and labels it', () => {
    const pad = { ref: 'U1', pad: '1', layers: ['B.Cu'], at_mm: [10, 10] }
    const board = { ...data, header: { ...data.header, pads: [pad] } } as unknown as FieldData
    const marks = new BoardMarks()
    marks.show({ picture: { ...picture, data: board }, channels: null, arePlacesShown: false, place: null, part: '', chosenNet: '', isCopperShown: () => true, focus: null })
    const project = vi.fn(lens.project)
    marks.setHint({ kind: 'pads', pins: [['U1', '1']], label: 'U1.1' })
    marks.place({ ...lens, project })
    const svg = (marks.element as unknown as TestElement).children.at(-1)!
    const descendants = (node: TestElement): TestElement[] => [node, ...node.children.flatMap(descendants)]
    expect(project).toHaveBeenCalledWith([10, 10], 0)
    expect(descendants(svg).some(node => node.classList.contains('board-hint-far'))).toBe(true)
    expect(descendants(svg).some(node => node.textContent.includes('bottom'))).toBe(true)
  })

  it('renders spans, segments, nets and active channel flags', () => {
    const marks = new BoardMarks()
    const board = { ...data, header: { ...data.header, impedance: [], connections: [] }, copper: [] } as unknown as FieldData
    const channels = [{ number: 1, shown: true, trace: 'b:10,10,0' }] as MarksShown['channels']
    marks.show({ picture: { ...picture, data: board }, channels, arePlacesShown: false, place: null, part: '', chosenNet: '', isCopperShown: () => true, focus: null, tracks: [{ net: 'VCC', layer: 'F.Cu', widthMm: 1, from: [1, 1], to: [8, 1] }] })
    const root = marks.element as unknown as TestElement
    const svg = root.children.at(-1)!
    marks.setHint({ kind: 'span', from: { at: [1, 1], label: 'A', channel: 1 }, to: { at: [8, 1], label: 'B' }, channels: [1, 2] })
    marks.place(lens)
    expect(root.children.some(child => child.attributes['data-hint-active'] === 'true')).toBe(true)
    expect(svg.children[0].children.filter(child => child.attributes['data-board-hint-end']).map(child => child.attributes['data-board-hint-end'])).toEqual(['from', 'to'])
    marks.setHint({ kind: 'segment', from: [1, 1], to: [8, 1], widthMm: 1, layer: 'F.Cu', label: 'Track' })
    marks.place(lens)
    expect(svg.children[0].attributes['data-board-hint']).toBe('segment')
    expect(svg.children[0].children.length).toBeGreaterThan(4)
    marks.setHint({ kind: 'net', net: 'VCC', at: [3, 1], label: 'VCC' })
    marks.place(lens)
    expect(svg.children[0].attributes['data-board-hint']).toBe('net')
    expect(svg.children[0].children.length).toBeGreaterThan(2)
  })

  it('uses dark overlay tokens without literal colours', () => {
    const css = readFileSync(new URL('./BoardModel.css', import.meta.url), 'utf8') as string
    expect(css).not.toMatch(/\.board-marks\s*\{[^}]*color-scheme/)
    expect(css).toMatch(/\.board-mark-gap, \.board-mark-place, \.board-mark-label, \.board-hint-svg\s*\{[^}]*color-scheme:\s*dark/)
    expect(css).toMatch(/\.board-hint-far\s*\{[^}]*opacity:\s*0\.6/)
    expect(css).toMatch(/\.board-hint-far \.board-hint-ring, \.board-hint-far \.board-hint-line\s*\{[^}]*stroke-dasharray:\s*4 2/)
    expect(css).not.toMatch(/#[0-9a-f]{3,8}\b|\b(?:rgb|hsl)a?\(/i)
  })

  it('cases targets and dots, displays channel digits, and clamps edge tags', () => {
    const marks = new BoardMarks()
    marks.show({ picture, channels: null, arePlacesShown: false, place: null, part: '', chosenNet: '', isCopperShown: () => true, focus: null })
    const svg = (marks.element as unknown as TestElement).children.at(-1)!
    const descendants = (node: TestElement): TestElement[] => [node, ...node.children.flatMap(descendants)]
    marks.setHint({ kind: 'span', from: { at: [37, 28], label: 'Start', channel: 2 }, to: { at: [38, 28], label: 'End' } })
    marks.place(lens)
    const nodes = descendants(svg)
    for (const name of ['board-hint-ring', 'board-hint-dot']) {
      const casing = name === 'board-hint-ring' ? 'board-hint-casing' : 'board-hint-dot-casing'
      const parent = nodes.find(node => node.children.some(child => child.classList.contains(name)))!
      expect(parent.children.findIndex(child => child.classList.contains(casing))).toBeLessThan(parent.children.findIndex(child => child.classList.contains(name)))
    }
    const digit = nodes.find(node => node.classList.contains('board-hint-ch-text'))!
    const square = nodes.find(node => node.attributes.fill === 'var(--scope-2)')!
    expect(square.attributes.rx).toBe('2')
    expect(digit.textContent).toBe('2')
    expect(Number(digit.attributes.x)).toBe(Number(square.attributes.x) + 7)
    expect(Number(digit.attributes.y)).toBe(Number(square.attributes.y) + 7)
    for (const at of [[39, 29], [45, 35]] as [number, number][]) {
      marks.setHint({ kind: 'point', at, label: 'Right edge' })
      marks.place(lens)
      const rect = descendants(svg).find(node => node.classList.contains('board-hint-tag-bg'))!
      expect(Number(rect.attributes.x) + Number(rect.attributes.width)).toBeLessThanOrEqual(lens.width - 4)
      expect(Number(rect.attributes.y) + Number(rect.attributes.height)).toBeLessThanOrEqual(lens.height - 4)
    }
  })

  it('marks far-side tracks, collapsed spans and edge arrows and keeps outlines outside copper', () => {
    const marks = new BoardMarks()
    const tracks = [{ net: 'VCC', layer: 'B.Cu', widthMm: 1, from: [1, 1] as [number, number], to: [8, 1] as [number, number] }]
    marks.show({ picture, tracks, channels: null, arePlacesShown: true, place: 'gap-1', part: '', chosenNet: '', isCopperShown: () => true, focus: null })
    const root = marks.element as unknown as TestElement, svg = root.children.at(-1)!
    const descendants = (node: TestElement): TestElement[] => [node, ...node.children.flatMap(descendants)]
    for (const hint of [
      { kind: 'segment', from: [1, 1], to: [8, 1], widthMm: 1, layer: 'B.Cu', label: 'Track' },
      { kind: 'net', net: 'VCC', at: [3, 1], label: 'VCC' },
      { kind: 'span', from: { at: [1, 1], layer: 'B.Cu', label: 'A' }, to: { at: [1.1, 1], layer: 'B.Cu', label: 'B' }, collapsedLabel: 'Gap' },
      { kind: 'point', at: [45, 35], layer: 'B.Cu', label: 'Edge' },
    ] as BoardHint[]) {
      marks.setHint(hint)
      marks.place(lens)
      const nodes = descendants(svg)
      expect(nodes.some(node => node.classList.contains('board-hint-far'))).toBe(true)
      expect(nodes.some(node => node.textContent.endsWith(', bottom'))).toBe(true)
      if (hint.kind === 'segment') {
        const line = nodes.find(node => node.classList.contains('board-hint-line'))!
        expect(Math.abs(Number(line.attributes.y1) - 10)).toBe(hintTrackHalfWidthPx(1, 10))
      }
      if (hint.kind === 'span') expect(nodes.some(node => node.classList.contains('board-hint-mono'))).toBe(true)
      if (hint.kind === 'point') expect(nodes.some(node => node.classList.contains('board-hint-arrow') && node.classList.contains('board-hint-far'))).toBe(true)
    }
    expect(root.children[0].classList.contains('board-mark-dimmed')).toBe(false)
    marks.setHint({ kind: 'segment', from: [1, 1], to: [8, 1], widthMm: 1, layer: 'F.Cu', label: 'Track' })
    marks.place({ ...lens, side: 'bottom' })
    expect(descendants(svg).some(node => node.textContent.endsWith(', top'))).toBe(true)
    expect(descendants(svg).some(node => node.classList.contains('board-hint-far'))).toBe(true)
  })
})

it('hatches in CSS pixels, whatever the screen', () => {
  const shared = { uPixelRatio: { value: 1 }, uCanvasHeight: { value: 1 }, uMmPerPixel: { value: 1 } }
  const { uniforms } = hatchMaterial(shared, new THREE.Color())
  shared.uPixelRatio.value = 2
  expect(uniforms.uPixelRatio.value).toBe(2)
})
