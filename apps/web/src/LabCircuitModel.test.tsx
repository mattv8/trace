import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { LabCircuitModel } from './LabCircuitModel'
import type { LabInfo } from './lab'

it('places packaged part details below the model and verification badge', () => {
  const info: LabInfo = {
    revision: 'r', profile: 'general', label: 'General', fields: [], defaults: {}, backends: [],
    models: [{ ref: 'U1', model: 'supervisor', fidelity: 'behavioral', source: 'packaged', verified: false, mpn: 'part', footprint: 'SOT' },
      { ref: 'U2', model: 'other', fidelity: 'behavioral', source: 'packaged', mpn: null, footprint: null }],
  }
  const html = renderToStaticMarkup(<LabCircuitModel info={info} coverage={undefined} />)
  expect(html).toContain('Unverified</span><div class="muted">')
  expect(html).toContain('<span class="mono">part</span>')
  expect(html).toContain('SOT')
})

it('shows pin-only bindings and declared bench elements separately', () => {
  const info: LabInfo = {
    revision: 'r', profile: 'general', label: 'General', fields: [], defaults: {}, backends: [],
    models: [{ ref: 'U1', model: 'pin map', fidelity: 'port', source: 'declared' }],
  }
  const port_only = { total: 2, boundary: 1, unresolved: 1, on_probed_rails: 1, items: [
    { ref: 'J1', nets: ['GND'], role: 'boundary' as const, probed_rails: [] },
    { ref: 'U1', nets: ['VCC'], role: 'unresolved' as const, probed_rails: ['VCC'] },
  ] }
  const html = renderToStaticMarkup(<LabCircuitModel info={info} coverage={{ port_only }} benchElements={[{ id: 'load', kind: 'load', net: 'VCC', summary: '1 mA' }]} />)
  expect(html).toContain('id="lab-ports-table"')
  expect(html.indexOf('data-port-ref="U1"')).toBeLessThan(html.indexOf('data-port-ref="J1"'))
  expect(html).toContain('Pin map only')
  expect(html).toContain('Ports without device behavior')
  expect(html).toContain('<span class="badge" data-status="neutral">Boundary</span>')
  expect(html).toContain('<span class="badge" data-status="warning">Pin map only</span>')
  expect(html).toContain('<div class="record-row" data-bench-source="load"><span class="badge" data-status="neutral" data-variant="tag">Load</span><div><span class="mono">load</span> — 1 mA</div><span class="mono muted">VCC</span></div>')
  expect(html).toContain('data-bench-source="load"')
})
