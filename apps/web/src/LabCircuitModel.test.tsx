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
