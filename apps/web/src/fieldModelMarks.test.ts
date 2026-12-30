import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as THREE from 'three'
import type { FieldData, FieldPad } from './fieldData'
import type { FieldPicture } from './fieldPicture'
import { BoardMarks, type MarksHintContext, type MarksLens, type MarksShown } from './fieldModelMarks'
import { hatchMaterial } from './fieldModelMaterials'
// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { hintConnectionTriangle, hintTrackHalfWidthPx, type BoardHint, type TagBox } from './boardHint'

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

  describe('the hint of a result', () => {
    type ResultHint = Extract<BoardHint, { kind: 'result' }>
    const pads = [
      { ref: 'J1', pad: '1', net: 'VCC', at_mm: [10, 10], layers: ['F.Cu'], voltage: 'v:J1.1', current: null },
      { ref: 'J2', pad: '2', net: 'OUT', at_mm: [30, 10], layers: ['B.Cu'], voltage: null, current: null },
    ] as FieldPad[]
    const place = { id: 'density-1', kind: 'density', net: 'VCC', layer: 'F.Cu', at: [20, 20], label: 'Density, VCC (12 A/mm²)' } satisfies ResultHint['place']
    const scope: ResultHint['scope'] = [
      { key: 'pad:J1.1', kind: 'pad', pin: ['J1', '1'], channels: [1, 2], label: 'J1.1', mono: true },
      { key: 'pad:J2.2', kind: 'pad', pin: ['J2', '2'], channels: [3], label: 'J2.2', mono: true },
      { key: 'spot:b:5,25,0.5', kind: 'spot', at: [5, 25], heightMm: 0.5, spotKind: 'b', channels: [4], label: 'B field, 0.5 mm', mono: false },
    ]
    const empty: ResultHint = { kind: 'result', resultId: 'run-1', scope: [], diffs: [], connections: [], place: null, declared: [] }
    const full: ResultHint = {
      ...empty, scope, place, diffs: [{ channel: 4, fromKey: 'pad:J1.1', toKey: 'pad:J2.2' }],
      connections: [{ id: 'gen', kind: 'generator', pins: [['J1', '1']], isGenerator: true, isLoad: false }, { id: 'load', kind: 'load', pins: [['J2', '2']], isGenerator: false, isLoad: true }],
    }
    const context: MarksHintContext = {
      pads, layers: data.header.layers, parts: [{ ref: 'U1', x: 10, y: 4, width: 4, height: 2 }], tracks: [{ net: 'VCC', layer: 'B.Cu', widthMm: 1, from: [1, 1], to: [9, 1] }], data: null,
    }
    const board = { ...data, header: { ...data.header, pads, places: [{ id: 'density-1', at_mm: [20, 20], layer: 'F.Cu' }], impedance: [], connections: [], nets: {} }, copper: [] } as unknown as FieldData
    const shown = {
      picture: { ...picture, data: board }, channels: [{ number: 1, shown: true, trace: 'v:J1.1' }], arePlacesShown: true, place: 'density-1', part: '', chosenNet: '', isCopperShown: () => true, focus: null,
    } as unknown as MarksShown

    const nodesOf = (node: TestElement): TestElement[] => [node, ...node.children.flatMap(nodesOf)]
    const drawnHint = (hint: BoardHint, view = lens, source = context) => {
      const marks = new BoardMarks()
      marks.show(null)
      marks.setHintContext(source)
      marks.setHint(hint)
      marks.place(view)
      return nodesOf((marks.element as unknown as TestElement).children.at(-1)!)
    }
    const partsOf = (nodes: TestElement[], part: string) => nodes.filter(node => node.attributes['data-board-hint-part'] === part)
    const withClass = (nodes: TestElement[], name: string) => nodes.filter(node => node.classList.contains(name))
    const texts = (nodes: TestElement[]) => withClass(nodes, 'board-hint-tag-text').map(node => node.textContent)
    const boxOf = ({ attributes: { x, y, width, height } }: TestElement): TagBox => ({ x: Number(x), y: Number(y), width: Number(width), height: Number(height) })
    const tagBox = (nodes: TestElement[], id: string) => boxOf(nodes.find(node => node.attributes['data-hint-tag'] === id)!.children[0])
    const ringBox = (nodes: TestElement[], name: string): TagBox => {
      const { cx, cy, r } = withClass(nodes, name)[0].attributes
      return { x: Number(cx) - Number(r), y: Number(cy) - Number(r), width: Number(r) * 2, height: Number(r) * 2 }
    }
    const overlaps = (a: TagBox, b: TagBox) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height

    it('draws its parts from bottom to top without a shown result', () => {
      const nodes = drawnHint(full)
      expect(nodes[1].attributes['data-board-hint']).toBe('result')
      expect(nodes[1].children.map(child => child.attributes['data-board-hint-part'] ?? child.className)).toEqual([
        'connection', 'connection', 'place', 'diff', 'scope', 'scope', 'scope', ...withClass(nodes, 'board-hint-tag').map(() => 'board-hint-tag'),
      ])
      expect(nodes.some(node => 'data-field-connection' in node.attributes || 'data-field-place' in node.attributes)).toBe(false)
    })

    it('shares one tag between the channels of a pad', () => {
      const nodes = drawnHint({ ...empty, scope: scope.slice(0, 1) })
      expect(partsOf(nodes, 'scope')[0].attributes).toMatchObject({ 'data-hint-pad': 'J1.1', 'data-hint-channels': '1 2' })
      const [tag] = withClass(nodes, 'board-hint-tag')
      const x = Number(tag.children[0].attributes.x)
      expect(tag.children.filter(node => node.attributes.fill).map(node => [node.attributes.fill, Number(node.attributes.x) - x])).toEqual([['var(--scope-1)', 6], ['var(--scope-2)', 23]])
      const [label] = withClass(nodes, 'board-hint-tag-text')
      expect([label.textContent, Number(label.attributes.x) - x]).toEqual(['J1.1', 42])
    })

    it('dashes far pads, names their side, and marks a spot with a dot', () => {
      const nodes = drawnHint({ ...empty, scope })
      const [near, far, spot] = partsOf(nodes, 'scope')
      expect(withClass(nodesOf(near), 'board-hint-far')).toHaveLength(0)
      expect(withClass(nodesOf(far), 'board-hint-far')).toHaveLength(1)
      expect(texts(nodes)).toContain('J2.2, bottom')
      expect(spot.attributes['data-hint-spot']).toBe('spot:b:5,25,0.5')
      expect(withClass(nodesOf(spot), 'board-hint-dot')).toHaveLength(1)
      expect(withClass(nodesOf(near), 'board-hint-dot')).toHaveLength(0)
    })

    it('projects pads at their copper and spots at their height', () => {
      const project = vi.fn(lens.project)
      drawnHint({ ...empty, scope }, { ...lens, project })
      expect(project.mock.calls).toEqual([[[10, 10], 1.5], [[30, 10], 0], [[5, 25], 2]])
    })

    it('puts the channel of a difference between its ends', () => {
      const [diff] = partsOf(drawnHint(full), 'diff')
      expect(diff.attributes['data-hint-channel']).toBe('4')
      expect(withClass(nodesOf(diff), 'board-hint-line').map(node => [node.attributes.x1, node.attributes.x2])).toEqual([['113', '281']])
      const [chip] = withClass(nodesOf(diff), 'board-hint-diff-chip')
      expect(chip.attributes).toMatchObject({ x: '192', y: '92', width: '16', height: '16', fill: 'var(--scope-4)' })
      expect(withClass(nodesOf(diff), 'board-hint-ch-text')[0].textContent).toBe('4')
    })

    it('points triangles to and from the connected pads', () => {
      const nodes = drawnHint(full)
      const connections = partsOf(nodes, 'connection')
      expect(connections.map(node => node.attributes['data-hint-connection'])).toEqual(['gen', 'load'])
      expect(connections.map(node => node.children[0].attributes.d)).toEqual([hintConnectionTriangle([100, 100], 200, false), hintConnectionTriangle([300, 100], 200, true)])
      expect(texts(nodes)).toContain('Generator')
    })

    it('rings the one place with its value, and leaves the value out on a narrow canvas', () => {
      const nodes = drawnHint({ ...empty, place })
      expect(withClass(nodes, 'board-hint-place-casing')).toHaveLength(1)
      expect(withClass(nodes, 'board-hint-place-ring').map(node => node.attributes.r)).toEqual(['15'])
      expect(texts(nodes)).toEqual([place.label])
      const narrow = drawnHint({ ...empty, place }, { ...lens, width: 359 })
      expect(withClass(narrow, 'board-hint-place-ring')).toHaveLength(1)
      expect(texts(narrow)).toEqual([])
    })

    it('grows the place ring with the zoom and marks a place on the far side', () => {
      const nodes = drawnHint({ ...empty, place }, { ...lens, side: 'bottom', pixelsPerMm: () => 20 })
      expect(withClass(nodes, 'board-hint-place-ring')[0].attributes.r).toBe('26')
      expect(withClass(nodes, 'board-hint-far')).toHaveLength(1)
      expect(texts(nodes)).toEqual([`${place.label}, top`])
    })

    it('points from the edge to a pad outside the canvas', () => {
      const nodes = drawnHint({ ...empty, scope: scope.slice(0, 1) }, { ...lens, project: () => ({ x: 900, y: 100 }) })
      expect(withClass(nodes, 'board-hint-arrow')).toHaveLength(1)
      expect(withClass(nodes, 'board-hint-ring')).toHaveLength(0)
    })

    it('leaves out connections and the place outside the canvas', () => {
      const nodes = drawnHint({ ...full, scope: [], diffs: [] }, { ...lens, project: () => ({ x: 900, y: 100 }) })
      expect(nodes[1].children).toHaveLength(0)
    })

    it('leaves out a difference between ends that nearly meet', () => {
      const nodes = drawnHint(full, { ...lens, project: ([x, y]) => ({ x: 100 + x / 2, y: 100 + y / 2 }) })
      expect(partsOf(nodes, 'diff')).toHaveLength(0)
      expect(partsOf(nodes, 'scope')).toHaveLength(3)
    })

    it('stops the line of a close difference at the rings, or leaves it out', () => {
      const linesAt = (distance: number) => {
        const [diff] = partsOf(drawnHint({ ...full, scope: scope.slice(0, 2) }, { ...lens, project: ([x]) => ({ x: x === 10 ? 100 : 100 + distance, y: 100 }) }), 'diff')
        expect(withClass(nodesOf(diff), 'board-hint-diff-chip')).toHaveLength(1)
        return withClass(nodesOf(diff), 'board-hint-line').map(({ attributes: { x1, x2 } }) => [x1, x2])
      }
      expect(linesAt(36)).toEqual([['113', '123']])
      expect(linesAt(26)).toEqual([])
    })

    it('keeps scope tags off the channel of a close diagonal difference near the edge', () => {
      const nodes = drawnHint({ ...empty, scope: scope.slice(0, 2), diffs: full.diffs }, { ...lens, project: ([x]) => x === 10 ? { x: 205, y: 20 } : { x: 226, y: 41 } })
      const chip = boxOf(withClass(nodes, 'board-hint-diff-chip')[0])
      for (const { key } of scope.slice(0, 2)) expect(overlaps(tagBox(nodes, key), chip)).toBe(false)
    })

    it('puts the tag of a zoomed-in place outside its ring', () => {
      const nodes = drawnHint({ ...empty, place }, { ...lens, pixelsPerMm: () => 20 })
      const ring = ringBox(nodes, 'board-hint-place-ring')
      expect(ring.width).toBe(52)
      expect(overlaps(tagBox(nodes, 'place:density-1'), ring)).toBe(false)
    })

    it('names a declared net without tracks at its first pad', () => {
      const distant = { ...pads[1], ref: 'J3', at_mm: [5, 25] } as FieldPad
      const nodes = drawnHint({ ...empty, declared: [{ id: 'net:OUT', kind: 'net', name: 'OUT' }] }, lens, { ...context, pads: [...pads, distant] })
      expect(tagBox(nodes, 'net:OUT')).toMatchObject({ x: 314, y: 110 })
    })

    it('keeps the tags of other probes off the ring of a declared part', () => {
      const beside = { ...pads[0], net: 'SIG', at_mm: [10, 3] } as FieldPad
      const nodes = drawnHint({ ...empty, declared: [{ id: 'net:SIG', kind: 'net', name: 'SIG' }, { id: 'part:U1', kind: 'part', name: 'U1' }] }, lens, { ...context, pads: [beside] })
      const ring = ringBox(nodes, 'board-hint-ring')
      expect(ring).toEqual({ x: 109, y: 39, width: 22, height: 22 })
      expect(overlaps(tagBox(nodes, 'net:SIG'), ring)).toBe(false)
    })

    it('outlines declared nets and rings declared parts', () => {
      const nodes = drawnHint({ ...empty, declared: [{ id: 'net:VCC', kind: 'net', name: 'VCC' }, { id: 'part:U1', kind: 'part', name: 'U1' }, { id: 'part:J2', kind: 'part', name: 'J2' }, { id: 'net:NONE', kind: 'net', name: 'NONE' }] })
      const probes = partsOf(nodes, 'probe')
      expect(probes.map(node => node.attributes['data-hint-probe'])).toEqual(['VCC', 'U1', 'J2'])
      expect(withClass(nodesOf(probes[0]), 'board-hint-line')).toHaveLength(2)
      expect(probes.slice(1).map(node => withClass(nodesOf(node), 'board-hint-ring')[0].attributes)).toMatchObject([{ cx: '120', cy: '50' }, { cx: '300', cy: '100' }])
      expect(texts(nodes)).toEqual(['VCC', 'U1', 'J2'])
    })

    it('hides the marks it replaces, dims the others, and gives them back', () => {
      const marks = new BoardMarks()
      marks.show(shown)
      const root = marks.element as unknown as TestElement
      const marksOf = (kind: string) => withClass(root.children, `board-mark-${kind}`)
      const having = (name: string) => ['flag', 'place', 'pad', 'gap', 'label'].filter(kind => marksOf(kind).length > 0 && marksOf(kind).every(node => node.classList.contains(name)))
      marks.setHint(full)
      expect(having('board-mark-hint-hidden')).toEqual(['flag', 'place'])
      expect(having('board-mark-dimmed')).toEqual(expect.arrayContaining(['pad', 'gap', 'label']))
      expect(marksOf('flag')[0].attributes['data-hint-active']).toBeUndefined()
      marks.setHint({ kind: 'pads', pins: [['J1', '1']], label: 'J1.1', channel: 1 })
      expect(having('board-mark-hint-hidden')).toEqual([])
      expect(marksOf('flag')[0].attributes['data-hint-active']).toBe('true')
      marks.setHint(null)
      expect(having('board-mark-dimmed')).toEqual([])
    })

    it('dims the gap of the selected place too', () => {
      const marks = new BoardMarks()
      marks.show({ ...shown, place: 'gap-1' })
      marks.setHint(full)
      expect(withClass((marks.element as unknown as TestElement).children, 'board-mark-gap')[0].classList.contains('board-mark-dimmed')).toBe(true)
    })

    it('needs layers from a result or the context', () => {
      const marks = new BoardMarks()
      marks.show(null)
      marks.setHint(full)
      marks.place(lens)
      const svg = (marks.element as unknown as TestElement).children.at(-1)!
      expect(svg.children).toHaveLength(0)
      marks.setHintContext(context)
      marks.place(lens)
      expect(svg.children).toHaveLength(1)
    })
  })
})

it('hatches in CSS pixels, whatever the screen', () => {
  const shared = { uPixelRatio: { value: 1 }, uCanvasHeight: { value: 1 }, uMmPerPixel: { value: 1 } }
  const { uniforms } = hatchMaterial(shared, new THREE.Color())
  shared.uPixelRatio.value = 2
  expect(uniforms.uPixelRatio.value).toBe(2)
})
