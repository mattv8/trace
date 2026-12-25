// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { FieldData } from './fieldData'
import type { FieldPicture } from './fieldPicture'
import { FieldMarks } from './FieldMarks'
import { testSummary, testView } from './fieldTestView'

const pads = [['J1', 5], ['J2', 44]].map(([ref, x]) => ({ ref, pad: '1', net: 'V5', at_mm: [x, 10], layers: ['F.Cu'], voltage: `v:${ref}.1`, current: `i:${ref}.1` }))
const data = { header: { pads, connections: testSummary.connections, places: [], layers: [] } } as unknown as FieldData
const picture = { data, gaps: [{ place: 'gap-1', from: [10, 10], to: [11, 10], layer: 'F.Cu', label: '25 V/mm' }], pieces: [], quantity: 'electric-stress' } as unknown as FieldPicture
const draw = (places: boolean) => renderToStaticMarkup(<FieldMarks field={testView({ data, display: { ...testView().display, places } })} picture={picture}
  view={{ width: 1000, height: 400, scale: 20, x: 0, y: 0, mirrored: false }} layers={['F.Cu']} selected="" chosenNet="" hovered={null} />)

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
    expect(readFileSync(new URL('./FieldCopper.css', import.meta.url), 'utf8')).not.toMatch(/rgba?\(|hsla?\(|#[\da-f]{3}/i)
  })
})
