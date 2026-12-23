import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { LabPower } from './LabPower.tsx'
import { powerView } from './labPower'

const power = powerView({ phase: 'off', elapsedMs: null, limitMs: 60000, lastSession: '', recording: false, otherOn: false, hasFirmware: true, issues: [], available: true, canWrite: true, current: true, busy: false })
const render = (view = power) => renderToStaticMarkup(<LabPower mcuRef="U1" power={view} onPower={() => {}} onRecord={() => {}} />)

describe('LabPower', () => {
  it('explains recording and ties it to its button', () => {
    expect(render()).toContain('Record 10 s runs the first 10 s of device time quickly, to replay. Not evidence.')
    expect(render()).toContain('aria-describedby=')
  })
  it('marks stopping as on and keeps clock outside the live region', () => {
    const html = render({ ...power, action: null, label: 'Power off', status: 'On', clock: '0:12 of 1:00' })
    expect(html).toContain('data-on="true"')
    expect(html).toMatch(/data-power-status[^>]*>On<\/span><span[^>]*aria-hidden="true"/)
  })
})
