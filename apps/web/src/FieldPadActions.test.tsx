import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { FieldTrace } from './fieldApi'
import type { FieldData, FieldPad } from './fieldData'
import { FieldPadActions, fieldProbe, type PadTarget } from './FieldPadActions.tsx'
import { testSummary, testView, type TestView } from './fieldTestView'
import type { FieldView } from './useFieldView'

const trace = (id: string): FieldTrace => ({ id, label: id, unit: 'V', net: 'V5', ref: 'J2', pad: '1', report_name: null, default: null, points: 1, complex: false })
const both = [trace('v:J2.1'), trace('i:J2.1')]
const pad: PadTarget = { ref: 'J2', pad: '1', net: 'V5', x: 0, y: 0 }
const beside: PadTarget = { ref: '', pad: '', net: '', x: 0, y: 0, spot: [24.123, 9.8, 0.5] }
const data = { header: { nets: {}, pads: [{ ref: 'J2', pad: '1', at_mm: [44, 10] } as FieldPad] }, magnetic: {}, electric: {} } as unknown as FieldData
const render = (more: TestView, canRun = true, target = pad) => renderToStaticMarkup(
  <FieldPadActions field={testView({ traces: both, ...more })} target={target} canRun={canRun} onClose={() => {}} onConnectGenerator={() => {}} />)
const button = (html: string, name: string) => new RegExp(`<button([^>]*)>${name}</button>`).exec(html)?.[1]

describe('FieldPadActions', () => {
  it('offers both probes and the generator', () => {
    const html = render({})
    expect(html).toContain('J2 pad 1, V5')
    for (const name of ['Probe voltage', 'Probe current', 'Connect generator']) expect(button(html, name)).not.toContain('disabled')
    expect(button(html, 'Probe field here')).toBeUndefined()
  })
  it('says why a current is unknown', () => {
    const nets = { V5: { state: 'missing' as const, reason: 'U1 has no model.' } }
    const html = render({ traces: [trace('v:J2.1')], summary: { ...testSummary, nets } })
    expect(button(html, 'Probe current')).toContain('disabled')
    expect(html).toContain('This pad&#x27;s current is not known: U1 has no model.')
  })
  it('names the channel that already shows the trace, and offers a hidden one', () => {
    const channel = (number: 1 | 3, id: string, shown: boolean) => ({ number, trace: id, label: id, unit: 'V', shown })
    const html = render({ channels: [channel(3, 'v:J2.1', true), channel(1, 'i:J2.1', false)] })
    expect(button(html, 'Probe voltage')).toMatch(/disabled=""[^>]*aria-describedby="field-pad-reason-probe-voltage"/)
    expect(html).toContain('<p id="field-pad-reason-probe-voltage">On channel 3.</p>')
    expect(button(html, 'Probe current')).not.toContain('disabled')
    expect(html).not.toContain('On channel 1.')
    const field = render({ data, quantity: 'magnetic-field', channels: [channel(1, 'b:24.12,9.8,0.5', true)] }, true, beside)
    expect(button(field, 'Probe field here')).toContain('disabled')
    expect(field).toContain('On channel 1.')
  })
  it('lets viewers probe but not run', () => {
    const html = render({}, false)
    expect(button(html, 'Probe voltage')).not.toContain('disabled')
    expect(button(html, 'Connect generator')).toContain('disabled')
    expect(html).toContain('Viewers cannot run simulations.')
  })
  it('offers to load the pads again', () => {
    expect(render({ tracesState: 'failed', traces: [] })).toContain('Could not load the pads.')
  })
  it('probes a field beside pads on the two field pictures only', () => {
    const magnetic = render({ data, quantity: 'magnetic-field' }, true, beside)
    expect(button(magnetic, 'Probe field here')).not.toContain('disabled')
    expect(magnetic).not.toMatch(/Probe voltage|Connect generator/)
    const id = (quantity: FieldView['quantity'], target: PadTarget) => fieldProbe(testView({ data, quantity }), target)
    expect(id('magnetic-field', beside)).toBe('b:24.12,9.8,0.5')
    expect(id('electric-stress', pad)).toBe('e:44,10,0.5')
    expect(id('voltage-drop', pad)).toBeNull()
  })
})
