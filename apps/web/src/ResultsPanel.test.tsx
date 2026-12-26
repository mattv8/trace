import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import type { FieldData } from './fieldData'
import { testPlace, testSummary, testView } from './fieldTestView'
import { testLayout } from './layoutTestView'
import { LayerPanel } from './LayerPanel'
import { ResultRows, ResultSettings, ResultsPanel } from './ResultsPanel'
import { pictureNet } from './useFieldPicture'
import { availableQuantities, choosePlace, placeBeside, type FieldView } from './useFieldView'

vi.mock('./fieldPicture', async original => ({ ...await original<object>(), fieldHeights: () => [-1, -0.5, 0, 0.5, 1] }))
vi.mock('./useFieldView', async original => ({ ...await original<object>(), availableQuantities: () => ['voltage-drop', 'current-density'] }))

const data = { header: testSummary } as unknown as FieldData
const rows = (field: FieldView, tab: 'PCB' | '3D' = 'PCB') => renderToStaticMarkup(<ResultRows field={field} tab={tab} />)
const settings = (field: FieldView, tab: 'PCB' | '3D' = 'PCB') => renderToStaticMarkup(<ResultSettings field={field} tab={tab} hasKicad />)
const row = (markup: string, name: string) => markup.match(new RegExp(`<label[^>]*data-field-layer="${name}".*?</label>`))![0]

describe('the Results group', () => {
  it('comes first and is missing without results', () => {
    const panel = (results?: FieldView) => renderToStaticMarkup(<LayerPanel view={testLayout()} states={{}} latest onRetry={() => {}} results={results} />)
    expect([...panel(testView()).matchAll(/data-layer-group="([^"]+)"/g)].map(match => match[1])[0]).toBe('results')
    expect(panel()).not.toContain('results')
  })
  it('has six results in one radio group and three marks', () => {
    const markup = rows(testView())
    expect(markup.match(/type="radio"/g)).toHaveLength(6)
    expect(markup.match(/name="field-result"/g)).toHaveLength(6)
    expect(markup).toContain('role="radiogroup" aria-label="Result"')
    expect(['Show Results layers', 'Show Current flow', 'Show Places', 'Show Probes'].every(label => markup.includes(`aria-label="${label}"`))).toBe(true)
  })
  it('says which results are not in this one', () => {
    const markup = rows(testView({ data }))
    expect(row(markup, 'magnetic-field')).toContain('Not in this result.')
    expect(row(markup, 'magnetic-field')).toContain('disabled=""')
    expect(row(markup, 'voltage-drop')).not.toContain('disabled=""')
    expect(availableQuantities(data)).toHaveLength(2)
  })
  it('names the unit and marks the shown result', () => {
    const chosen = row(rows(testView({ quantity: 'magnetic-field' })), 'magnetic-field')
    expect(chosen).toContain('checked=""')
    expect(chosen).toContain('µT')
  })
  it('keeps its marks out of reach while results are off', () => {
    expect(row(rows(testView({ shownIn: () => false })), 'flow')).toContain('disabled=""')
  })
})

describe('the settings of a result', () => {
  it('start with KiCad at 35 % in Layout and its model at 85 % in 3D View', () => {
    expect(settings(testView())).toContain('aria-valuetext="35 %"')
    expect(settings(testView(), '3D')).toContain('aria-valuetext="85 %"')
  })
  it('leave out KiCad in Layout where none of its layers is drawn', () => {
    const data = { header: testSummary } as unknown as FieldData
    const field = testView({ data, quantity: 'magnetic-field' })
    const layers = (isOlder: boolean) => renderToStaticMarkup(<LayerPanel view={testLayout()} states={{}} latest onRetry={() => {}} results={field} isOlder={isOlder} />)
    const bare = (tab: 'PCB' | '3D') => renderToStaticMarkup(<ResultsPanel field={field} tab={tab} view={testLayout({ layers: [] })} states={{}} onRetry={() => {}} />)
    expect(layers(false)).toContain('KiCad layers')
    for (const html of [layers(true), bare('PCB')]) {
      expect(html).not.toContain('field-opacity')
      expect(html).toContain('id="field-scale"')
      expect(html).toContain('id="field-slice"')
    }
    expect(bare('3D')).toContain('KiCad model')
  })
  it('offer the heights of the viewed side in Layout and all of them in 3D View', () => {
    const field = testView({ data, quantity: 'magnetic-field', sliceMm: 0.5 })
    expect(settings(field)).toContain('max="2"')
    expect(settings(field)).toContain('0.5\u00a0mm above the board')
    expect(settings({ ...field, sliceMm: -1 })).toContain('1\u00a0mm below the board')
    expect(settings(field, '3D')).toContain('max="4"')
    expect(settings(testView({ data }))).not.toContain('field-slice')
  })
  it('have no scale for impedance', () => {
    expect(settings(testView())).toContain('id="field-scale"')
    expect(settings(testView({ quantity: 'impedance' }))).not.toContain('id="field-scale"')
  })
})

describe('the View drawer of 3D View', () => {
  const panel = (field: FieldView) => renderToStaticMarkup(<ResultsPanel field={field} tab="3D" view={testLayout()} states={{}} onRetry={() => {}} />)
  it('has Results, Copper and KiCad model', () => {
    const markup = panel(testView())
    expect([...markup.matchAll(/data-layer-group="([^"]+)"/g)].map(match => match[1])).toEqual(['results', 'copper', 'model'])
    expect([...markup.matchAll(/data-layer="([^"]+)"/g)].map(match => match[1])).toEqual(['F.Cu', 'In1.Cu', 'B.Cu'])
    expect([...markup.matchAll(/data-model-layer="([^"]+)"/g)].map(match => match[1])).toEqual(['board', 'components'])
  })
  it('has Results only while they are off', () => {
    expect([...panel(testView({ shownIn: () => false })).matchAll(/data-layer-group="([^"]+)"/g)].map(match => match[1])).toEqual(['results'])
  })
})

describe('places', () => {
  const places = [testPlace({ id: 'a' }), testPlace({ id: 'b' }), testPlace({ id: 'c' })]
  it('follow each other round the ends', () => {
    expect(placeBeside(places, 'a', 1)?.id).toBe('b')
    expect(placeBeside(places, 'c', 1)?.id).toBe('a')
    expect(placeBeside(places, 'a', -1)?.id).toBe('c')
    expect([placeBeside(places, null, 1)?.id, placeBeside(places, null, -1)?.id, placeBeside([], null, 1)]).toEqual(['a', 'c', undefined])
  })
  it('bring their result and leave the peak view for their moment', () => {
    const field = { setQuantity: vi.fn(), setPeak: vi.fn(), setPlace: vi.fn() }
    choosePlace(field, testPlace({ id: 'gap', kind: 'gap', at: null }))
    expect(field.setQuantity).toHaveBeenCalledWith('electric-stress')
    expect(field.setPeak).not.toHaveBeenCalled()
    choosePlace(field, testPlace({ id: 'drop' }))
    expect(field.setPeak).toHaveBeenCalledWith(false)
    expect(field.setPlace).toHaveBeenLastCalledWith('drop')
  })
})

describe('the net of a picture', () => {
  const board = { header: { places: [testPlace({ id: 'plane', net: 'GND' }), testPlace({ id: 'edge', net: 'SIGNAL' })], nets: { GND: {}, SIGNAL: { return: { net: 'GND' } } } } } as unknown as FieldData
  it('is the selected one, else that of the chosen place, else the first with a return path', () => {
    expect(pictureNet({ quantity: 'return-path', shown: { data: board }, place: null }, 'V5')).toBe('V5')
    expect(pictureNet({ quantity: 'return-path', shown: { data: board }, place: 'edge' }, '')).toBe('SIGNAL')
    expect(pictureNet({ quantity: 'return-path', shown: { data: board }, place: 'plane' }, '')).toBe('SIGNAL')
    expect(pictureNet({ quantity: 'impedance', shown: { data: board }, place: 'edge' }, '')).toBe('')
    expect(pictureNet({ quantity: 'return-path', shown: null, place: null }, '')).toBe('')
  })
})
