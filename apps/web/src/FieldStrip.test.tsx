// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeAll, describe, expect, it } from 'vitest'
import type { FieldAnalysis, FieldData } from './fieldData'
import { parseFieldData } from './fieldData'
import { fieldPicture, preparePicture } from './fieldPicture'
import { FieldStrip, heard, type FieldStripProps } from './FieldStrip.tsx'
import { placeQuantity, placeValue } from './fieldTexts'
import { testShown, testSummary, testView, type TestView } from './fieldTestView'

const fixture = readFileSync(new URL('../../../tests/data/fields/plane-feed.trcf', import.meta.url))
const parsed = parseFieldData(fixture.buffer.slice(fixture.byteOffset, fixture.byteOffset + fixture.byteLength) as ArrayBuffer)
if (!parsed.ok) throw new Error(parsed.error)
const { data } = parsed

const render = (field: TestView = {}, props: Partial<FieldStripProps> = {}) =>
  renderToStaticMarkup(<FieldStrip field={testView({ data, ...field })} tab="PCB" selectedNet="V5" canRun onOpenResults={() => {}} {...props} />)
const text = (html: string) => html.replace(/<[^>]+>/g, '').replace(/\u00a0/g, ' ')
const withAnalysis = (analysis: FieldAnalysis): FieldData => ({ ...data, header: { ...data.header, analysis } })

// A data set may leave the ends of its scales to the page, which then looks for them before it draws.
beforeAll(() => preparePicture(data, { quantity: 'voltage-drop', net: 'V5', heightMm: 0.5, scale: 'auto' }))

describe('FieldStrip', () => {
  it('shows name, both ends of the scale, Play and the time', () => {
    const html = render()
    expect(html).toContain('id="field-name"')
    expect(html).toContain('aria-label="Voltage drop, choose a visualization"')
    expect(text(html)).toMatch(/^Voltage drop.*below J1\.1.*0 µs of 4 µs/)
    expect(html).toContain('aria-label="Play"')
    expect(html).toMatch(/id="field-time"[^>]*aria-label="Time"/)
  })
  it('leaves the name of the result to the select in Lab', () => {
    const html = render({}, { tab: 'Lab' })
    expect(html).not.toContain('id="field-name"')
    expect(text(html)).toContain('Voltage drop')
  })
  it('is absent without a result, and while off without finished fields', () => {
    expect(render({ result: null })).toBe('')
    expect(render({ shownIn: () => false, state: 'calculating', data: null, summary: null })).toBe('')
  })
  it('offers finished results that are off', () => {
    const html = render({ shownIn: () => false })
    expect(text(html)).toBe('Results available: load-step, nominalShow')
    expect(html).toContain('id="field-show"')
  })
  it('keeps picture, scale and time of the earlier fields, marked as such, under the line of the new calculation', () => {
    const shown = testShown({ data, isEarlier: true })
    const { legend } = fieldPicture(data, { quantity: 'voltage-drop', net: 'V5', heightMm: 0.5, scale: 'auto' })
    for (const tab of ['PCB', '3D'] as const) {
      const html = render({ shown, state: 'calculating', elapsedS: 12, progress: 0.4 }, { tab })
      expect(text(html)).toContain('Fields: calculating… 0:12')
      expect(text(html)).toContain('Stop')
      expect(text(html)).toContain('Earlier fields')
      expect(text(html)).toContain(legend.high.replaceAll('\u00a0', ' '))
      expect(html).toContain('id="field-time"')
      expect(html.match(/id="field-status"/g)).toHaveLength(1)
    }
    const lab = render({ shown, state: 'calculating' }, { tab: 'Lab' })
    expect(lab).toContain('>Earlier fields<')
    expect(lab).not.toContain('id="field-status"')
    expect(render()).not.toMatch(/Earlier fields|id="field-status"/)
  })
  it('keeps the accuracy of the earlier fields beside their tag', () => {
    const summary = { ...testSummary, limits: { ...testSummary.limits, mesh: { limited_by: 'time', error_pct: null } } }
    expect(text(render({ shown: testShown({ data, summary, isEarlier: true }), state: 'waiting' }))).toContain('Earlier fieldsAccuracy unknown')
  })
  it('tags memory-limited fields with the limit, and says accuracy unknown rather than a number', () => {
    const at = (error_pct: number | null) => render({ summary: { ...testSummary, limits: { ...testSummary.limits, mesh: { limited_by: 'memory', error_pct } } } })
    expect(at(null)).toMatch(/data-status="warning" data-field-limited="true" data-limited-by="memory">Accuracy unknown</)
    expect(at(null)).not.toMatch(/0\u00a0% (off|error)/)
    expect(at(4.2)).toMatch(/data-field-limited="true" data-limited-by="memory">Up to 4\.2\u00a0% off</)
  })
  it('counts new fields as ready for the announcement only once they are shown', () => {
    const stateWhile = (more: TestView) => heard(testView({ data, ...more }), true).state
    expect(stateWhile({ shown: testShown({ data, isEarlier: true }) })).toBe('calculating')
    expect(stateWhile({ shown: testShown({ data, isEarlier: true }), dataFailed: true })).toBe('ready')
    expect(stateWhile({})).toBe('ready')
  })
  it('offers to load new fields again above the earlier ones', () => {
    const html = text(render({ shown: testShown({ data, isEarlier: true }), dataFailed: true }))
    expect(html).toMatch(/^Could not load the fields\.Try again.*Earlier fields/)
  })
  it('offers earlier fields too where results are off', () => {
    expect(text(render({ shownIn: () => false, state: 'calculating', shown: testShown({ data, isEarlier: true }) }))).toContain('Results available')
  })
  it('shows the state in place of the time, but not in Lab', () => {
    const running: TestView = { data: null, state: 'calculating', elapsedS: 12, progress: 0.4 }
    expect(render(running)).toMatch(/id="field-status">.*Fields: calculating… 0:12/)
    expect(render(running)).not.toContain('field-time')
    expect(render(running, { tab: 'Lab' })).toContain('id="field-time"')
    expect(render(running, { tab: 'Lab' })).not.toContain('field-status')
  })
  it('marks fields that the time limit ended, in every tab and in place of Approximate', () => {
    const at = (error_pct: number | null) => ({ summary: { ...testSummary, limits: { ...testSummary.limits, mesh: { limited_by: 'time', error_pct } } } })
    for (const tab of ['PCB', '3D', 'Lab'] as const) {
      const html = render(at(7.94321), { tab })
      expect(html).toMatch(/data-status="warning" data-field-limited="true" data-limited-by="time">Up to 7\.94\u00a0% off</)
      expect(html).not.toContain('Approximate')
      expect(render(at(null), { tab })).toContain('>Accuracy unknown<')
      expect(render({}, { tab })).not.toContain('data-field-limited')
    }
  })
  it('says in every tab why a file cannot be read', () => {
    const reason = 'The field data cannot be used: format version 2 is not supported.'
    for (const tab of ['PCB', '3D', 'Lab'] as const) expect(text(render({ data: null, dataFailed: true, reason }, { tab }))).toContain(reason)
    expect(text(render({ data: null, dataFailed: true }))).toContain('Could not load the fields.')
  })
  it('has no time for impedance and an operating point', () => {
    const impedance = render({ quantity: 'impedance' })
    expect(text(impedance)).toMatch(/[\d.]+ Ω usual to [\d.]+ Ω/)
    expect(text(impedance)).not.toContain('From geometry, independent of time')
    expect(impedance).not.toContain('field-time')
    const point = render({ data: withAnalysis('op') })
    expect(text(point)).not.toContain('Operating point, no time axis')
    expect(point).not.toContain('field-time')
    expect(point).not.toContain('data-field-controls-row')
    expect(impedance).not.toContain('data-field-controls-row')
    expect(impedance).toContain('data-reserve-controls')
    expect(render({ data: withAnalysis('op'), quantity: 'impedance' })).not.toContain('data-reserve-controls')
    expect(render()).toContain('data-field-controls-row')
  })
  it('omits controls for an earlier operating point using its own summary', () => {
    const shown = testShown({ data: null, summary: { ...testSummary, analysis: 'op' }, isEarlier: true })
    const html = render({ shown }, { tab: 'Lab' })
    expect(html).not.toContain('data-field-controls-row')
  })
  it('keeps viewer status when the result has no loaded data', () => {
    const html = render({ shown: null, state: 'calculating' })
    expect(html).toContain('id="field-status"')
    expect(html).not.toContain('data-field-controls-row')
  })
  it('disables time for the peak over the run', () => {
    const html = render({ peak: true })
    expect(text(html)).toContain('Highest over the run')
    expect(html).toMatch(/id="field-play"[^>]*disabled/)
    expect(html).toMatch(/id="field-time"[^>]*disabled/)
    expect(html).toMatch(/id="field-peak"[^>]*aria-pressed="true"/)
  })
  it('moves along a sweep', () => {
    const result = { ...testView().result!, axis: { unit: 'V', from: 0, to: 5 } }
    const html = render({ data: withAnalysis('dc'), result })
    expect(html).toContain('aria-label="Swept value"')
    expect(text(html)).toContain('0 V, from 0 V to 5 V')
  })
  it('marks frequencies above the valid one', () => {
    const field = testView({ data: withAnalysis('ac'), quantity: 'impedance', result: { ...testView().result!, axis: { unit: 'Hz', from: 1e4, to: 1e9 } } })
    const strip = () => renderToStaticMarkup(<FieldStrip field={field} tab="PCB" selectedNet="V5" canRun onOpenResults={() => {}} />)
    field.clock.set(1e6)
    expect(strip()).not.toContain('data-invalid')
    field.clock.set(5e8)
    expect(strip()).toContain('data-invalid="true"')
    expect(text(strip())).toMatch(/Above \d+ MHz: not valid for this board\./)
  })
  it('writes a frequency as Validity does', () => {
    const limits = { ...data.header.limits, highest_hz: 5e5 }
    const field = testView({ data: { ...data, header: { ...data.header, analysis: 'ac', limits } }, quantity: 'impedance' })
    field.clock.set(1e6)
    expect(text(renderToStaticMarkup(<FieldStrip field={field} tab="PCB" selectedNet="V5" canRun onOpenResults={() => {}} />))).toContain('Above 500 kHz: not valid for this board.')
  })
  it('names the height of an electric field that is not at the top copper', () => {
    expect(text(render({ quantity: 'electric-stress', sliceMm: -0.5 }))).toContain('Field 0.5 mm below the board')
    expect(text(render({ quantity: 'electric-stress', sliceMm: 0 }))).not.toContain('top copper')
  })
  it('ends the peak of a sweep where the fields hold', () => {
    const sweep = (axis: number[]) => ({ ...withAnalysis('ac'), axis: Float64Array.from(axis) })
    const result = { ...testView().result!, axis: { unit: 'Hz', from: 1e6, to: 1e9 } }
    const peak = (axis: number[]) => {
      const field = testView({ data: sweep(axis), peak: true, quantity: 'impedance', result })
      field.clock.set(1e9)
      return renderToStaticMarkup(<FieldStrip field={field} tab="PCB" selectedNet="V5" canRun onOpenResults={() => {}} />)
    }
    expect(peak([1e6, 1e8, 1e9])).not.toContain('data-invalid')
    expect(peak([5e8, 1e9])).toContain('data-invalid="true"')
    expect(text(render({ data: sweep([1e6, 1e8, 1e9]), peak: true, result }))).toMatch(/Highest up to \d+ MHz/)
    expect(text(render({ data: sweep([1e6, 1e7]), peak: true, result }))).toContain('Highest over the run')
  })
  it('asks for a net while the return path is that of several', () => {
    const nets = { ...data.header.nets, CLK: { state: 'ok' as const, return: data.header.nets.V5.return } }
    const field = { data: { ...data, header: { ...data.header, nets } }, quantity: 'return-path' as const }
    expect(text(render(field, { selectedNet: '' }))).toContain('all nets together')
    expect(text(render(field, { selectedNet: '' }))).toContain('Select a net to see its return path.')
    expect(text(render(field))).not.toContain('Select a net')
    expect(text(render({ quantity: 'return-path' }, { selectedNet: '' }))).not.toContain('Select a net')
  })
  it('says what is missing', () => {
    const noReturns = { ...data, header: { ...data.header, nets: { V5: { state: 'ok' as const } } } }
    expect(text(render({ data: noReturns, quantity: 'return-path' }, { selectedNet: '' }))).toContain('Select a net to see its return path.')
    expect(text(render({ data: { ...data, magnetic: null }, quantity: 'magnetic-field' }))).toContain('Not in this result.')
    const nets = { ...data.header.nets, GND: { state: 'missing' as const } }
    expect(text(render({ data: { ...data, header: { ...data.header, nets } } }))).toContain('No value: 1 net')
    expect(text(render({}, { selectedNet: 'GND' }))).toContain('Approximate')
  })
})

describe('the high end of the legend', () => {
  it.each(['drop', 'density', 'impedance', 'gap', 'magnetic'] as const)('equals the first %s place', kind => {
    const place = data.header.places.find(item => item.kind === kind)
    expect(place).toBeDefined()
    if (!place) throw new Error(`Missing ${kind} place in fixture`)
    const { legend } = fieldPicture(data, { quantity: placeQuantity(kind), net: 'V5', heightMm: 0.5, scale: 'auto' })
    expect(legend.high.startsWith(placeValue(place))).toBe(true)
  })
})
