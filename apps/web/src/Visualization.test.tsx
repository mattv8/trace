import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { FieldData } from './fieldData'
import { testSummary, testView } from './fieldTestView'
import type { FieldView } from './useFieldView'
import { Visualization, visualizationValue } from './Visualization'
import { availableQuantities } from './useFieldView'

const data = {
  header: { ...testSummary, nets: {}, impedance: [], places: [] },
  copper: [{ potential: [1], density: [1] }],
  magnetic: [{ heights_mm: [-1, -0.5, 0, 0.5, 1] }],
} as unknown as FieldData
const html = (field: FieldView, tab: 'PCB' | '3D' = 'PCB', hasKicad = true) => renderToStaticMarkup(<Visualization field={field} tab={tab} hasKicad={hasKicad} />)
const row = (markup: string, name: string) => markup.match(new RegExp(`<label[^>]*data-field-layer="${name}".*?</label>`))![0]

describe('the visualization', () => {
  it('says that memory left out the electric stress, and keeps the plain reason for the rest', () => {
    const omitted = { ...testSummary, limits: { ...testSummary.limits, availability: { electric_field: { state: 'omitted' as const, reason: 'memory' } } } }
    const markup = html(testView({ summary: omitted, data: { ...data, magnetic: [] } }))
    expect(row(markup, 'electric-stress')).toContain('Not calculated: not enough memory.')
    expect(row(markup, 'magnetic-field')).toContain('Not in this result.')
  })
  it('shows the quantity or Off', () => {
    expect(visualizationValue(testView(), 'PCB')).toBe('Voltage drop')
    expect(visualizationValue(testView({ shownIn: () => false }), '3D')).toBe('Off')
  })
  it('has six quantities in one radio group', () => {
    const markup = html(testView())
    expect(markup.match(/type="radio"/g)).toHaveLength(6)
    expect(markup.match(/name="field-result"/g)).toHaveLength(6)
    expect(markup).toContain('role="radiogroup" aria-label="Visualization"')
  })
  it('says which quantities are not in this result', () => {
    const markup = html(testView({ data: { ...data, magnetic: [] } }))
    expect(row(markup, 'magnetic-field')).toContain('Not in this result.')
    expect(row(markup, 'magnetic-field')).toContain('disabled=""')
    expect(row(markup, 'voltage-drop')).not.toContain('disabled=""')
  })
  it('marks the shown quantity, without units', () => {
    const chosen = row(html(testView({ quantity: 'magnetic-field' })), 'magnetic-field')
    expect(chosen).toContain('checked=""')
    expect(chosen).not.toContain('µT')
  })
  it('has three marks, each named and with its words beside the box', () => {
    const markup = html(testView())
    for (const label of ['Current flow', 'Places', 'Probes']) {
      expect(markup).toContain(`aria-label="Show ${label}"`)
      expect(markup).toContain(` ${label}</label>`)
    }
  })
  it('shows the box for the board and keeps the marks out of reach while results are off', () => {
    const off = html(testView({ shownIn: () => false }), '3D')
    expect(off).toMatch(/id="visualization-shown"[^>]*\/>/)
    expect(off).not.toMatch(/id="visualization-shown"[^>]*checked/)
    expect(row(off, 'flow')).toContain('disabled=""')
    expect(off).not.toContain('field-opacity')
    expect(off).not.toContain('field-scale')
  })
  it('has no settings while results are off', () => {
    const off = html(testView({ data, quantity: 'magnetic-field', shownIn: () => false }))
    expect(off).not.toContain('field-slice')
    expect(off).not.toContain('field-scale')
  })
})

it('derives available quantities from actual result data', () => {
  const empty = { ...data, copper: [], magnetic: [] }
  expect(availableQuantities(empty)).toEqual([])
  expect(availableQuantities(data)).toEqual(['voltage-drop', 'current-density', 'magnetic-field'])
})

describe('the settings of a result', () => {
  it('start with KiCad at 35 % in Layout and its model at 85 % in 3D View', () => {
    expect(html(testView())).toContain('aria-valuetext="35 %"')
    expect(html(testView(), '3D')).toContain('aria-valuetext="85 %"')
  })
  it('leave out KiCad where none of its layers is drawn', () => {
    const field = testView({ data, quantity: 'magnetic-field' })
    expect(html(field, 'PCB', false)).not.toContain('field-opacity')
    expect(html(field, 'PCB', false)).toContain('id="field-scale"')
    expect(html(field, 'PCB', false)).toContain('id="field-slice"')
  })
  it('offer the heights of the viewed side in Layout and all of them in 3D View', () => {
    const field = testView({ data, quantity: 'magnetic-field', sliceMm: 0.5 })
    expect(html(field)).toContain('max="2"')
    expect(html(field)).toContain('0.5\u00a0mm above the board')
    expect(html({ ...field, sliceMm: -1 })).toContain('1\u00a0mm below the board')
    expect(html(field, '3D')).toContain('max="4"')
    expect(html(testView({ data }))).not.toContain('field-slice')
  })
  it('have no scale for impedance', () => {
    expect(html(testView())).toContain('id="field-scale"')
    expect(html(testView({ quantity: 'impedance' }))).not.toContain('id="field-scale"')
  })
})
