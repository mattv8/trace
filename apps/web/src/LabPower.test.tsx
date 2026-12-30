import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { LabPower } from './LabPower.tsx'
import { LabRecord } from './LabRecord.tsx'
import { powerView } from './labPower'

const power = powerView({ phase: 'off', elapsedMs: null, limitMs: 60000, awaited: '', isLost: false, lastSession: '', otherOn: false, hasFirmware: true, issues: [], available: true, canWrite: true, current: true, busy: false })
const render = (view = power, problem = '') => renderToStaticMarkup(<LabPower mcuRef="U1" power={view} problem={problem} isOwnPress onPower={() => {}} onAllow={() => {}} />)

describe('LabPower', () => {
  it('puts the device summary before its controls and status', () => {
    const html = renderToStaticMarkup(<LabPower mcuRef="U1" power={power} problem="" isOwnPress onPower={() => {}} onAllow={() => {}} deviceSummary={<strong>Device model</strong>} />)
    expect(html.indexOf('Device model')).toBeLessThan(html.indexOf('data-power-button'))
    expect(html.indexOf('Device model')).toBeLessThan(html.indexOf('data-power-status'))
  })
  it('marks stopping as on and keeps clock outside the live region', () => {
    const html = render({ ...power, action: null, label: 'Power off', status: 'On', clock: '0:12 of 1:00' })
    expect(html).toContain('data-on="true"')
    expect(html).toMatch(/data-power-status[^>]*>On<\/span><span[^>]*aria-hidden="true"/)
  })
  it('says below its text why the last press failed', () => {
    expect(render(power, 'Connection lost. Try again.')).toMatch(/data-power-status.*role="alert"[^>]*>Connection lost\. Try again\.</)
    expect(render()).not.toContain('role="alert"')
  })
  it('has the green dot only beside a clock, and Allow only near the limit', () => {
    expect(render({ ...power, action: 'off', label: 'Power off', status: 'Starting…' })).not.toContain('status-dot')
    const html = render({ ...power, action: 'off', label: 'Power off', status: 'On', clock: '8:24 of 10:00', allowS: 1200 })
    expect(html).toContain('status-dot')
    expect(html).toMatch(/data-power-allow[^>]*>Allow 20 minutes</)
    expect(render()).not.toContain('data-power-allow')
  })
})

describe('LabRecord', () => {
  const record = (more: object = {}) => renderToStaticMarkup(<LabRecord mcuRef="U1" text="10" onText={() => {}} longestNs={2 ** 53 - 1} isBlocked={false} isBusy={false} isOn={false} places={7} refusal="" onRecord={() => {}} {...more} />)
  it('ties the note to button and input', () => {
    expect(record().match(/aria-describedby="lab-record-note-U1"/g)).toHaveLength(2)
    expect(record()).toContain('id="lab-record-note-U1" class="muted">Runs the firmware from power-on for 10 s of')
  })
  it('has no field for an older server, which records only its own time', () => {
    const html = record({ longestNs: null })
    expect(html).not.toContain('<input')
    expect(html).toContain('Runs the firmware from power-on for 10 s of')
    expect(record()).toContain('<input')
  })
  it('says in place of the note why the server refused, without blaming the field', () => {
    const html = record({ refusal: 'You already have as many open runs.' })
    expect(html).toMatch(/id="lab-record-note-U1" role="alert"[^>]*>You already have/)
    expect(html).not.toContain('Runs the firmware')
    expect(html).not.toContain('aria-invalid')
    expect(html.match(/aria-describedby="lab-record-note-U1"/g)).toHaveLength(2)
  })
  it('leaves the note out where the power bar says why it cannot record', () => {
    const html = record({ isBlocked: true })
    expect(html).not.toContain('lab-record-note')
    expect(html).toMatch(/data-record-button[^>]*aria-disabled="true"/)
  })
})
