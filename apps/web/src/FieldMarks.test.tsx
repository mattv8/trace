// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { BoardGeometry } from './boardGeometry'
import type { FieldData, FieldPad } from './fieldData'
import type { FieldPicture } from './fieldPicture'
import { FieldMarks } from './FieldMarks'
import { testSummary, testView } from './fieldTestView'
import { createBoardHintStore, type BoardHint, type TagBox } from './boardHint'
import type { FlowTrack } from './fieldPicture'

const pads = [['J1', 5], ['J2', 44]].map(([ref, x]) => ({ ref, pad: '1', net: 'V5', at_mm: [x, 10], layers: ['F.Cu'], voltage: `v:${ref}.1`, current: `i:${ref}.1` }))
const data = { header: { pads, connections: testSummary.connections, places: [], layers: [] } } as unknown as FieldData
const picture = { data, gaps: [{ place: 'gap-1', from: [10, 10], to: [11, 10], layer: 'F.Cu', label: '25 V/mm' }], pieces: [], quantity: 'electric-stress' } as unknown as FieldPicture
const draw = (places: boolean) => renderToStaticMarkup(<FieldMarks field={testView({ data, display: { ...testView().display, places } })} picture={picture}
  view={{ width: 1000, height: 400, scale: 20, x: 0, y: 0, mirrored: false }} layers={['F.Cu']} selected="" chosenNet="" hovered={null} />)

function drawHint(hint: BoardHint, tracks: FlowTrack[] = [], hidden = false, place = '', shownPicture = picture) {
  const store = createBoardHintStore()
  store.set(hint)
  const field = testView({ data, hint: store, place, channels: [{ number: 1, trace: 'v:J1.1', label: 'J1', unit: 'V', shown: true }], display: { ...testView().display, places: !hidden, probes: !hidden } })
  return renderToStaticMarkup(<FieldMarks field={field} picture={shownPicture} view={{ width: 1000, height: 400, scale: 20, x: 0, y: 0, mirrored: false }} layers={['F.Cu']} tracks={tracks} selected="" chosenNet="" hovered={null} />)
}

describe('marks on the traces', () => {
  it('have no tooltip, because the drawing takes no pointer', () => {
    expect(draw(true)).toContain('field-connection-mark')
    expect(draw(true)).not.toContain('<title>')
  })
  it('show the gaps with Places only', () => {
    expect(draw(true)).toContain('25 V/mm')
    expect(draw(false)).not.toMatch(/25 V\/mm|field-gap-ring/)
  })
  it('take their colours from the tokens', () => {
    const css = readFileSync(new URL('./FieldCopper.css', import.meta.url), 'utf8')
    expect(css).not.toMatch(/rgba?\(|hsla?\(|#[\da-f]{3}|var\([^)]*,/i)
    expect(css).toMatch(/\.field-marks-dimmed\s*\{\s*opacity:\s*0\.4\s*;/)
    const hintRules = css.match(/\.field-hint[^{}]*\{[^}]*\}/g)?.join('\n') ?? ''
    expect(hintRules).toContain('var(--text-sm)')
    expect(hintRules).toContain('var(--text-xs)')
    expect(hintRules).not.toMatch(/\b(?:11|12)px\b/)
  })
  it('draws spans and collapses close endpoints', () => {
    const hint: BoardHint = { kind: 'span', from: { at: [5, 5], label: 'from' }, to: { at: [10, 5], label: 'to' }, collapsedLabel: 'combined' }
    const markup = drawHint(hint)
    expect(markup).toContain('data-board-hint="span"')
    expect(markup).toContain('data-board-hint-end="from"')
    expect(markup).toContain('data-board-hint-end="to"')
    expect(markup).toContain('field-hint-arrow')
    const collapsed = drawHint({ ...hint, to: { at: [5.5, 5], label: 'to' } })
    expect(collapsed).toContain('combined')
    expect(collapsed.match(/class="field-hint-ring"/g)).toHaveLength(1)
  })
  it('draws segments, nets, pads and active channels', () => {
    expect(drawHint({ kind: 'segment', from: [1, 1], to: [5, 1], widthMm: 0.2, layer: 'F.Cu', label: 'track' })).toContain('data-board-hint="segment"')
    const track: FlowTrack = { net: 'V5', from: [1, 1], to: [5, 1], widthMm: 0.2, layer: 'F.Cu' }
    expect(drawHint({ kind: 'net', net: 'V5', at: [3, 1], label: 'V5' }, [track])).toContain('field-hint-line')
    const markup = drawHint({ kind: 'pads', pins: [['J1', '1']], label: 'J1', channel: 1 })
    expect(markup).toContain('data-board-hint="pads"')
    expect(markup).toContain('class="field-hint-mono"')
    expect(markup).toContain('class="field-hint-ring" cx="100" cy="200" r="11"')
    expect(markup).toContain('data-hint-active="true"')
    expect(markup).toContain('var(--scope-1)')
  })
  it('draws far and off-canvas points without passive marks', () => {
    const markup = drawHint({ kind: 'point', at: [100, 5], layer: 'B.Cu', label: 'point' }, [], true)
    expect(markup).toContain('data-board-hint="point"')
    expect(markup).toContain('field-hint-far')
    expect(markup).toContain(', bottom')
    expect(markup).toContain('class="field-hint-arrow"')
    expect(markup).not.toContain('data-hint-edge')
    expect(markup).not.toMatch(/<title|data-field-place|data-probe-id/)
    const css = readFileSync(new URL('./FieldCopper.css', import.meta.url), 'utf8')
    expect(css).toMatch(/field-hint-far \.field-hint-ring[^}]*stroke-dasharray:\s*4 2/)
  })
  it('keeps the selected gap and its label undimmed', () => {
    const gaps = [...picture.gaps, { ...picture.gaps[0], place: 'gap-2', label: 'selected gap' }]
    const markup = drawHint({ kind: 'point', at: [5, 5], label: 'point' }, [], false, 'gap-2', { ...picture, gaps })
    expect(markup).toMatch(/<g data-field-place="gap-1" class="field-marks-dimmed">.*?25 V\/mm/)
    expect(markup).toMatch(/<g data-field-place="gap-2"><circle class="field-gap-ring".*?selected gap/)
  })
})

type ResultHint = Extract<BoardHint, { kind: 'result' }>
const resultHint = (more: Partial<ResultHint> = {}): ResultHint => ({ kind: 'result', resultId: 'r1', scope: [], diffs: [], connections: [], place: null, declared: [], ...more })
const padScope = (ref: string, channels: ResultHint['scope'][number]['channels']): ResultHint['scope'][number] =>
  ({ key: `pad:${ref}.1`, kind: 'pad', pin: [ref, '1'], channels, label: `${ref}.1`, mono: true })
const dropPlace: ResultHint['place'] = { id: 'drop-1', kind: 'drop', net: 'V5', layer: 'F.Cu', at: [25, 15], label: 'Drop, V5 (203 mV)' }
const connections: ResultHint['connections'] = [
  { id: 'generator', kind: 'generator', pins: [['J1', '1']], isGenerator: true, isLoad: false },
  { id: 'load:device', kind: 'load', pins: [['J2', '1']], isGenerator: false, isLoad: true },
]
const board: BoardGeometry = {
  tracks: [], vias: [], zones: [], parts: [{ ref: 'U1', x: 20, y: 8, width: 4, height: 2 }],
  pads: [{ net: 'V5', ref: 'J1', number: '1', layers: ['F.Cu', 'F.Mask'], x: 5, y: 10, d: '' }, { net: 'OUT', ref: 'J3', number: '1', layers: ['F.Cu'], x: 30, y: 10, d: '' }],
}

interface ResultDrawing { data?: FieldData | null; picture?: FieldPicture | null; width?: number; layers?: string[]; tracks?: FlowTrack[]; board?: BoardGeometry; place?: string }
function drawResult(hint: BoardHint | null, { data: shown = data, picture: shownPicture = picture, width = 1000, layers = ['F.Cu', 'B.Cu'], tracks, board: shownBoard, place = 'gap-1' }: ResultDrawing = {}) {
  const store = createBoardHintStore()
  store.set(hint)
  const field = testView({ data: shown, hint: store, place, channels: [{ number: 1, trace: 'v:J1.1', label: 'J1', unit: 'V', shown: true }] })
  return renderToStaticMarkup(<FieldMarks field={shown ? field : { ...field, shown: null }} picture={shownPicture} view={{ width, height: 400, scale: 20, x: 0, y: 0, mirrored: false }}
    layers={layers} tracks={tracks} selected="" chosenNet="" hovered={null} board={shownBoard} />)
}
const partsOf = (markup: string) => [...markup.matchAll(/data-board-hint-part="(\w+)"/g)].map(([, part]) => part)
const tagOf = (markup: string, id: string) => markup.split(`data-hint-tag="${id}"`)[1]?.split('data-hint-tag')[0] ?? ''
function tagBoxOf(markup: string, id: string): TagBox {
  const found = /translate\(([-\d.]+) ([-\d.]+)\)"><rect class="field-hint-tag-bg" width="([\d.]+)" height="([\d.]+)"/.exec(tagOf(markup, id))
  if (!found) throw new Error(`No tag ${id}`)
  const [x, y, width, height] = found.slice(1).map(Number)
  return { x, y, width, height }
}
const overlaps = (a: TagBox, b: TagBox) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height
const withHeader = (header: object) => ({ header: { ...data.header, ...header } }) as unknown as FieldData

describe('the marks of a whole result', () => {
  it('rings a pad once with the numbers of all its channels', () => {
    const markup = drawResult(resultHint({ scope: [padScope('J1', [1, 2])] }))
    expect(markup).toContain('data-hint-pad="J1.1" data-hint-channels="1 2"')
    expect(markup.match(/class="field-hint-ring"/g)).toHaveLength(1)
    const tag = tagOf(markup, 'pad:J1.1')
    expect(tag).toMatch(/x="6" y="3" width="14" height="14" rx="2" fill="var\(--scope-1\)".*x="23" y="3" width="14" height="14" rx="2" fill="var\(--scope-2\)"/)
    expect(tag).toContain('<text class="field-hint-mono" x="42" y="10">J1.1</text>')
  })
  it('puts a dot on a field spot', () => {
    const markup = drawResult(resultHint({ scope: [{ key: 'spot:b:10,5,0.5', kind: 'spot', at: [10, 5], heightMm: 0.5, spotKind: 'b', channels: [3], label: 'B field, 0.5 mm', mono: false }] }))
    expect(markup).toContain('data-hint-spot="spot:b:10,5,0.5" data-hint-channels="3"')
    expect(markup).toContain('class="field-hint-dot" cx="200" cy="100"')
    expect(tagOf(markup, 'spot:b:10,5,0.5')).toContain('class="field-hint-tag-text" x="25" y="10">B field, 0.5 mm')
  })
  it('names the far side of a pad and skips a pad that is not there', () => {
    const farPads = [{ ...pads[0], layers: ['B.Cu'] }] as FieldPad[]
    const markup = drawResult(resultHint({ scope: [padScope('J1', [1]), padScope('J9', [2])] }), { data: withHeader({ pads: farPads }) })
    expect(markup).toContain('data-hint-channels="1"><g class="field-hint-far"><circle class="field-hint-casing"')
    expect(markup).toContain('J1.1, bottom')
    expect(markup).not.toContain('J9')
  })
  it('points at a pad outside the canvas', () => {
    const markup = drawResult(resultHint({ scope: [padScope('J2', [1])] }), { width: 600 })
    expect(markup).toMatch(/data-hint-pad="J2\.1"[^>]*><g><path class="field-hint-arrow"/)
    expect(tagOf(markup, 'pad:J2.1')).toContain('J2.1')
  })
  it('joins the ends of a difference with its number in the middle', () => {
    const scope = [padScope('J1', [1]), padScope('J2', [2])]
    const markup = drawResult(resultHint({ scope, diffs: [{ channel: 3, fromKey: scope[0].key, toKey: scope[1].key }] }))
    expect(markup).toMatch(/data-board-hint-part="diff" data-hint-channel="3"><line class="field-hint-line-casing"/)
    expect(markup).toContain('<rect class="field-hint-diff-chip" x="482" y="192" width="16" height="16" rx="2" fill="var(--scope-3)"></rect><text class="field-hint-ch-text" x="490" y="200">3</text>')
  })
  it.each([[15, false, false], [21, false, true], [25, false, true], [30, true, true]])('fits a difference of %i px', (distance, hasLine, hasChip) => {
    const near = [pads[0], { ...pads[1], at_mm: [5 + distance / 20, 10] }] as FieldPad[]
    const scope = [padScope('J1', [1]), padScope('J2', [2])]
    const markup = drawResult(resultHint({ scope, diffs: [{ channel: 3, fromKey: scope[0].key, toKey: scope[1].key }] }), { data: withHeader({ pads: near }) })
    expect(markup.includes('field-hint-line')).toBe(hasLine)
    expect(markup.includes('field-hint-diff-chip')).toBe(hasChip)
  })
  it('ends the line of a close difference at the rings', () => {
    const near = [pads[0], { ...pads[1], at_mm: [6.5, 10] }] as FieldPad[]
    const scope = [padScope('J1', [1]), padScope('J2', [2])]
    const markup = drawResult(resultHint({ scope, diffs: [{ channel: 3, fromKey: scope[0].key, toKey: scope[1].key }] }), { data: withHeader({ pads: near }) })
    expect(markup).toContain('class="field-hint-line" x1="113" y1="200" x2="117" y2="200"')
  })
  // At 44 px down the ring of the other end no longer keeps the tag away, only the number does.
  it.each([[30, 207], [44, 214]])('keeps the tags off the number of a difference 30 px across and %i px down', (down, chipY) => {
    const near = [pads[0], { ...pads[1], at_mm: [6.5, 10 + down / 20] }] as FieldPad[]
    const scope = [padScope('J1', [1]), padScope('J2', [2])]
    const markup = drawResult(resultHint({ scope, diffs: [{ channel: 3, fromKey: scope[0].key, toKey: scope[1].key }] }), { data: withHeader({ pads: near }) })
    expect(markup).toContain(`class="field-hint-diff-chip" x="107" y="${chipY}" width="16" height="16"`)
    for (const { key } of scope) expect(overlaps(tagBoxOf(markup, key), { x: 107, y: chipY, width: 16, height: 16 })).toBe(false)
  })
  it('draws connections as triangles and names the generator only', () => {
    const markup = drawResult(resultHint({ connections }))
    expect(partsOf(markup)).toEqual(['connection', 'connection'])
    expect(markup).toContain('data-hint-connection="load:device"><path class="field-hint-connection"')
    expect(markup.match(/data-hint-tag=/g)).toHaveLength(1)
    expect(tagOf(markup, 'connection:generator')).toContain('Generator')
    expect(partsOf(drawResult(resultHint({ connections }), { width: 600 }))).toEqual(['connection'])
  })
  it('draws one Place with its value, but no arrow to a Place outside the canvas', () => {
    const markup = drawResult(resultHint({ place: dropPlace }))
    expect(markup).toContain('data-board-hint-part="place" data-hint-place="drop-1"><circle class="field-hint-place-casing" cx="500" cy="300" r="26"></circle><circle class="field-hint-place-ring"')
    expect(tagOf(markup, 'place:drop-1')).toContain('Drop, V5 (203 mV)')
    expect(drawResult(resultHint({ place: { ...dropPlace, layer: 'B.Cu' } }))).toMatch(/data-hint-place="drop-1" class="field-hint-far".*Drop, V5 \(203 mV\), bottom/)
    expect(drawResult(resultHint({ place: { ...dropPlace, at: [90, 10] } }))).toContain('<g data-board-hint="result"></g>')
  })
  it('puts the tag of a Place outside its ring', () => {
    const markup = drawResult(resultHint({ place: dropPlace }))
    expect(markup).toContain('class="field-hint-place-ring" cx="500" cy="300" r="26"')
    expect(tagBoxOf(markup, 'place:drop-1')).toMatchObject({ x: 528, y: 328 })
  })
  it('keeps the ring of the Place but not its tag on a narrow canvas', () => {
    const markup = drawResult(resultHint({ place: { ...dropPlace, at: [10, 10] } }), { width: 359 })
    expect(markup).toContain('field-hint-place-ring')
    expect(markup).not.toContain('Drop, V5')
  })
  it('stacks the kinds of marks below the tags', () => {
    const scope = [padScope('J1', [1]), padScope('J2', [2])]
    const markup = drawResult(resultHint({ scope, connections, place: dropPlace, diffs: [{ channel: 3, fromKey: scope[0].key, toKey: scope[1].key }], declared: [{ id: 'part:J1', kind: 'part', name: 'J1' }] }))
    expect(partsOf(markup)).toEqual(['probe', 'connection', 'connection', 'place', 'diff', 'scope', 'scope'])
    expect(markup.lastIndexOf('data-board-hint-part')).toBeLessThan(markup.indexOf('data-hint-tag'))
  })
  it('hides the marks it draws again and dims all others', () => {
    const shown = withHeader({ places: [{ id: 'gap-1', at_mm: [10, 10] }] })
    const labelled = { ...picture, impedanceNet: 'V5', pieces: [{ net: 'V5', layer: 'F.Cu', from_mm: [5, 15], to_mm: [15, 15], label: '50 ohm' }] } as unknown as FieldPicture
    const passive = drawResult(null, { data: shown, picture: labelled })
    expect(passive).toContain('field-flag')
    expect(passive).toContain('data-field-connection')
    expect(passive).toContain('field-place-ring')
    expect(passive).not.toContain('field-marks-dimmed')
    const markup = drawResult(resultHint({ connections, place: dropPlace }), { data: shown, picture: labelled })
    expect(markup).not.toMatch(/field-flag|data-field-connection|field-connection-mark|class="field-place-ring"/)
    expect(markup).toContain('<g class="field-marks-dimmed"><circle class="field-pad-ring"')
    expect(markup).toMatch(/<g class="field-marks-dimmed"><g class="field-label"[^>]*><rect[^>]*><\/rect><text>50 ohm/)
    expect(markup).toContain('<g data-field-place="gap-1" class="field-marks-dimmed">')
  })
  it('adds no gold rings to a dense board', () => {
    const dense = withHeader({ pads: Array.from({ length: 20 }, (_, index) => ({ ...pads[0], ref: `J${index + 1}`, at_mm: [index + 1, 10] })), connections: [] })
    const goldRings = (hint: BoardHint | null) => [...drawResult(hint, { data: dense }).matchAll(/data-field-pad="([^"]+)"/g)].map(([, key]) => key)
    expect(goldRings(null)).toEqual(['J1.1'])
    expect(goldRings(resultHint({ connections, scope: [padScope('J5', [1])] }))).toEqual(['J1.1'])
  })
  it('shows the nets and parts that a bench names, without channel numbers', () => {
    const tracks: FlowTrack[] = [{ net: 'OUT', from: [10, 5], to: [20, 5], widthMm: 0.2, layer: 'F.Cu' }]
    const markup = drawResult(resultHint({ declared: [{ id: 'net:OUT', kind: 'net', name: 'OUT' }, { id: 'part:J2', kind: 'part', name: 'J2' }] }), { tracks })
    expect(markup.split('data-hint-probe="OUT"')[1].split('data-hint-probe')[0].match(/class="field-hint-line"/g)).toHaveLength(2)
    expect(markup).toContain('data-hint-probe="J2"><g><circle class="field-hint-casing" cx="880" cy="200" r="11"')
    expect(tagOf(markup, 'net:OUT')).toContain('field-hint-mono')
    expect(tagOf(markup, 'part:J2')).toContain('J2')
    expect(markup).not.toContain('--scope-')
  })
  it('keeps the tag of a declared net off the ring of a declared part', () => {
    const tracks: FlowTrack[] = [{ net: 'OUT', from: [42, 9.25], to: [44, 9.25], widthMm: 0.2, layer: 'F.Cu' }]
    const markup = drawResult(resultHint({ declared: [{ id: 'net:OUT', kind: 'net', name: 'OUT' }, { id: 'part:J2', kind: 'part', name: 'J2' }] }), { tracks })
    expect(markup).toContain('class="field-hint-ring" cx="880" cy="200" r="11"')
    expect(overlaps(tagBoxOf(markup, 'net:OUT'), { x: 869, y: 189, width: 22, height: 22 })).toBe(false)
  })
  it('finds pads and parts on the board while there is no field data', () => {
    const noFields: ResultDrawing = { data: null, picture: null, layers: [], board }
    const hint = resultHint({ connections, scope: [padScope('J1', [1])], declared: [{ id: 'part:U1', kind: 'part', name: 'U1' }, { id: 'net:OUT', kind: 'net', name: 'OUT' }] })
    const markup = drawResult(hint, noFields)
    expect(partsOf(markup)).toEqual(['probe', 'probe', 'connection', 'scope'])
    expect(markup).toContain('data-hint-probe="U1"><g><circle class="field-hint-casing" cx="440" cy="180" r="11"')
    expect(markup).toContain('class="field-hint-ring" cx="100" cy="200"')
    expect(markup).toContain('>OUT</text>')
    expect(markup).not.toMatch(/field-hint-far|field-pad-ring|field-flag|data-field-/)
    expect(drawResult(null, noFields)).toBe('')
  })
})
