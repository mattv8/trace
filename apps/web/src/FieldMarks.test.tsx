// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { FieldData } from './fieldData'
import type { FieldPicture } from './fieldPicture'
import { FieldMarks } from './FieldMarks'
import { testSummary, testView } from './fieldTestView'
import { createBoardHintStore, type BoardHint } from './boardHint'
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
