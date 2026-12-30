import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { allowedText, amountText, LabChecks, marginText, visibleDetail } from './LabChecks'
import type { LabCheck, LabReport } from './lab'

const plain = (text: string) => text.replace(/\u00a0/g, ' ')

const duration: LabCheck = { name: 'duration', status: 'pass', detail: 'measurement evaluated', requirement: 'firmware-contact-pulse', unit: 's', minimum: 2.195, maximum: 2.205, value: 2.1982037515, margin: 0.0032037515 }

function report(checks: LabCheck[], overrides: Partial<LabReport> = {}): LabReport {
  return { status: 'simulated', checks, ...overrides } as LabReport
}

function render(checks: LabCheck[], general = true, overrides: Partial<LabReport> = {}) {
  return renderToStaticMarkup(createElement(LabChecks, { report: report(checks, overrides), general }))
}

describe('amountText', () => {
  it('formats signed charge with SI prefixes', () => {
    expect(plain(amountText(-0.000001, 'C'))).toBe('−1 µC')
  })
  it('writes SI prefixes with four digits', () => {
    expect(plain(amountText(2.1982037515, 's'))).toBe('2.198 s')
  })

  it('writes a unit without a prefix with a space', () => {
    expect(plain(amountText(0.0125, 'V'))).toBe('12.5 mV')
  })

  it('writes an empty unit without a trailing space', () => {
    expect(amountText(1, '')).toBe('1')
    expect(amountText(1, null)).toBe('1')
  })

  it('writes a unit outside the SI list after the number', () => {
    expect(plain(amountText(3, 'ms'))).toBe('3 ms')
  })
})

describe('allowedText', () => {
  it('writes a lower limit as at least', () => {
    expect(plain(allowedText({ name: 'supply', status: 'fail', detail: '', unit: 'V', minimum: 3 } as LabCheck))).toBe('at least 3 V')
  })

  it('writes an upper limit as at most', () => {
    expect(plain(allowedText({ name: 'cross', status: 'pass', detail: '', unit: 'V', maximum: 0.1 } as LabCheck))).toBe('at most 100 mV')
  })

  it('writes a range with the unit once when both limits share the prefix', () => {
    expect(plain(allowedText(duration))).toBe('2.195 to 2.205 s')
  })

  it('writes both units when the prefixes differ', () => {
    expect(plain(allowedText({ name: 'span', status: 'pass', detail: '', unit: 'V', minimum: 0.002, maximum: 2 } as LabCheck))).toBe('2 mV to 2 V')
  })

  it('writes equal limits as exactly', () => {
    expect(allowedText({ name: 'one', status: 'pass', detail: '', unit: '', minimum: 1, maximum: 1 } as LabCheck)).toBe('exactly 1')
  })

  it('writes no limits when there are none', () => {
    expect(allowedText({ name: 'seen', status: 'pass', detail: '', value: 4 } as LabCheck)).toBe('No limits')
  })
})

describe('marginText', () => {
  it('writes a margin inside the limits with three digits', () => {
    expect(plain(marginText(duration))).toBe('3.2 ms')
  })

  it('writes a margin outside the limits with a real minus sign', () => {
    expect(plain(marginText({ name: 'supply-holds', status: 'fail', detail: '', unit: 'V', minimum: 3, value: 2.94, margin: -0.06 } as LabCheck))).toBe('−60 mV')
  })

  it('writes exact for a passed check with equal limits', () => {
    expect(marginText({ name: 'one-closure', status: 'pass', detail: '', unit: '', minimum: 1, maximum: 1, value: 1, margin: 0 } as LabCheck)).toBe('exact')
  })

  it('does not write exact for a failed check with equal limits', () => {
    expect(marginText({ name: 'one-closure', status: 'fail', detail: '', unit: '', minimum: 1, maximum: 1, value: 2, margin: -1 } as LabCheck)).toBe('−1')
  })

  it('writes a dash when the margin is missing', () => {
    expect(marginText({ name: 'seen', status: 'pass', detail: '', unit: 'V', value: 4 } as LabCheck)).toBe('—')
  })
})

describe('LabChecks', () => {
  it('shows resolved delay crossings and only narrowed windows in both layouts', () => {
    const check = { ...duration, metric: 'delay', probe: 'EN', reference: 'VIN', threshold: 2.475, threshold_unit: 'V', reference_threshold: 2.475, reference_threshold_inherited: true, direction: 'rising', reference_direction: 'rising', window_s: [0, 1] } as unknown as LabCheck
    for (const general of [true, false]) {
      const full = plain(render([check], general, { x: [0, 1] }))
      expect(full).toContain('data-check-crossing="resolved"')
      expect(full).toContain('2.475 V')
      expect(full).toContain('(from <span class="mono">EN</span>)')
      expect(full).not.toContain('0 to 1 s')
      const narrowed = plain(render([{ ...check, window_s: [0.1, 0.9], reference_threshold: 3, threshold: 0.6, reference_direction: 'falling', direction: 'falling' } as LabCheck], general, { x: [0, 1] }))
      expect(narrowed).toContain('3 V')
      expect(narrowed).toContain('600 mV')
      expect(narrowed).toContain('falling')
      expect(narrowed).toContain('100 to 900 ms')
      const zero = plain(render([{ ...check, threshold: 0, reference_threshold: 0 }], general))
      expect(zero.match(/0 V/g)).toHaveLength(2)
      expect(plain(render([check], general, { x: [] }))).toContain('0 to 1 s')
    }
  })

  it('marks older delay settings as unknown, without guessing a direction or unit', () => {
    expect(render([{ ...duration, metric: 'delay' }])).toContain('data-check-crossing="unknown"')
    const settled = { ...duration, metric: 'delay', probe: 'EN', reference: 'VIN', threshold: 2, reference_threshold: 2, direction: 'rising', reference_direction: 'rising' } as unknown as LabCheck
    expect(render([{ ...settled, direction: undefined }])).toContain('Crossing settings not stored.')
    expect(render([{ ...settled, reference_direction: undefined }])).toContain('Crossing settings not stored.')
    expect(render([{ ...settled, unit: undefined, threshold_unit: undefined }])).toContain('Crossing settings not stored.')
    expect(render([{ ...settled, reference: null }])).not.toContain('rising')
  })

  it('shows an empty unit as a unitless crossing, which is still stored', () => {
    const check = { ...duration, metric: 'delay', probe: 'EN', reference: 'VIN', threshold: 2, threshold_unit: '', reference_threshold: 2, direction: 'rising', reference_direction: 'rising' } as unknown as LabCheck
    expect(render([check])).toContain('data-check-crossing="resolved"')
  })

  it('shows only above-continuous device loading without changing check counts', () => {
    const item = { ref: 'F1', model: 'fuse', observable: 'current', quantity: 'current', steady_value: 2, peak_value: 3, unit: 'A', rating: { min: null, max: 1, unit: 'A' }, regime: 'above_continuous', message: 'above', conditions: '25 C', source: 'datasheet', mpn: 'PART' }
    const above = render([duration], true, { device_loading: [item] } as unknown as Partial<LabReport>)
    expect(above).toContain('id="lab-device-loading"')
    expect(above).toContain('data-loading-ref="F1"')
    expect(above).toContain('1 pass')
    expect(above).toContain('25 C')
    expect(above).toContain('datasheet')
    expect(above).toContain('>Above rating</span>')
    expect(above).not.toContain('Above continuous rating')
    for (const regime of ['within_continuous', 'transient_only']) {
      expect(render([duration], true, { device_loading: [{ ...item, regime }] } as unknown as Partial<LabReport>)).not.toContain('id="lab-device-loading"')
    }
  })
  it('shows charge kind, window and sign in both layouts', () => {
    const check: LabCheck = { ...duration, metric: 'excess_charge', threshold: 0.002, unit: 'C', value: -0.000001, window_s: [0.001, 0.002], sign_convention: 'Positive: probe reference' }
    for (const html of [render([check]), render([check], false)]) {
      expect(plain(html)).toContain('Excess above 2 mA')
      expect(plain(html)).toContain('1 to 2 ms')
      expect(html).toContain('Positive: probe reference')
    }
  })
  it('shows the stated requirement and its assumption without changing a failed verdict', () => {
    const check: LabCheck = { ...duration, status: 'fail', requirement_text: 'Provisional limit', assumed: true }
    for (const html of [render([check]), render([check], false)]) {
      expect(html).toContain('Provisional limit')
      expect(html).toContain('Assumed limit')
      expect(html).toContain('Fail')
    }
    expect(render([{ ...check, assumed: false }])).not.toContain('Assumed limit')
  })

  it('renders a table with value, allowed and margin for a general run', () => {
    const html = render([duration])
    expect(html).toContain('id="lab-checks"')
    expect(html).toContain('data-check-name="duration"')
    expect(html).toContain('data-reflow="cards"')
    expect(plain(html)).toContain('2.198 s')
    expect(plain(html)).toContain('2.195 to 2.205 s')
    expect(html).toContain('firmware-contact-pulse')
    expect(html).not.toContain('measurement evaluated')
    expect(html).not.toContain('Measured')
  })

  it('shows the detail across the value, allowed and margin cells when there is no value', () => {
    const html = render([duration, { name: 'closed-during-command', status: 'unknown', detail: 'measurement unavailable' }])
    expect(html).toContain('colSpan="3"')
    expect(html).toContain('measurement unavailable')
    expect(html).toContain('Not verified')
  })

  it('leaves out the stock details of a check with a value', () => {
    const html = render([duration, { ...duration, name: 'bounds', detail: 'no acceptance bounds', minimum: undefined, maximum: undefined }])
    expect(html).not.toContain('measurement evaluated')
    expect(html).not.toContain('no acceptance bounds')
    expect(visibleDetail(duration)).toBeUndefined()
  })

  it('keeps any other detail of a check with a value in view under its name', () => {
    const detail = 'Stayed high for three cycles.'
    const html = render([{ ...duration, detail }])
    expect(visibleDetail({ ...duration, detail })).toBe(detail)
    expect(html).toContain(`<span class="muted lab-checks-note">${detail}</span>`)
  })

  it('does not write exact for an unverified check with equal limits', () => {
    expect(marginText({ name: 'one', status: 'unknown', detail: '', unit: '', minimum: 1, maximum: 1, value: 1, margin: 0 } as LabCheck)).toBe('0')
  })

  it('shows Not verified, not a pass, for an unverified check inside its limits', () => {
    const html = render([{ name: 'supply', status: 'unknown', detail: 'not run', unit: 'V', minimum: 3, maximum: 5, value: 4, margin: 1 }])
    expect(html).toContain('Not verified')
    expect(html).not.toContain('Pass')
    expect(html).not.toContain('exact')
    expect(plain(html)).toContain('1 V')
  })

  it('draws the table in its own wrapper, without the panel box of table-scroll', () => {
    const html = render([duration])
    expect(html).toContain('class="lab-checks-scroll"')
    expect(html).not.toContain('table-scroll"')
  })

  it('shows the value and No limits when the check has a value but no bounds', () => {
    const html = render([{ name: 'seen', status: 'pass', detail: 'no acceptance bounds', value: 4, unit: 'V' } as LabCheck])
    expect(plain(html)).toContain('4 V')
    expect(html).toContain('No limits')
  })

  it('lists failed checks first, then not verified, then passed', () => {
    const html = render([
      { name: 'a-pass', status: 'pass', detail: '', value: 1, unit: '' } as LabCheck,
      { name: 'b-unknown', status: 'unknown', detail: 'measurement unavailable' } as LabCheck,
      { name: 'c-fail', status: 'fail', detail: '', value: 2, unit: '', maximum: 1 } as LabCheck,
    ])
    expect([...html.matchAll(/data-check-name="([^"]+)"/g)].map(match => match[1])).toEqual(['c-fail', 'b-unknown', 'a-pass'])
  })

  it('keeps the rows of a built-in circuit', () => {
    const html = render([{ name: 'rail', status: 'pass', detail: 'ok', requirement: 'REQ-1', margin: 0.2 } as LabCheck], false)
    expect(html).toContain('REQ-1')
    expect(html).toContain('Margin 0.2.')
    expect(html).toContain('record-row')
    expect(html).not.toContain('data-reflow')
  })

  it('keeps the rows of an old general report without the new keys', () => {
    const html = render([{ name: 'rail', status: 'pass', detail: 'measurement evaluated', requirement: 'REQ-1', margin: 0.2 } as LabCheck])
    expect(html).toContain('record-row')
    expect(html).toContain('Margin 0.2.')
    expect(html).not.toContain('data-reflow')
  })

  it('says exploration only when a general run has no assertions', () => {
    expect(render([])).toContain('Exploration only; nothing is verified.')
  })

  it('says nothing about assertions for a built-in circuit without checks', () => {
    expect(render([], false)).not.toContain('Exploration only')
  })

  it('suppresses the exploration message on an unavailable run', () => {
    expect(render([], true, { status: 'unavailable' })).not.toContain('Exploration only')
  })

  it('shows the caveat of a generator run', () => {
    const generator = { text: 'Signal generator' } as LabReport['generator']
    expect(render([duration], true, { generator })).toContain('These checks do not count as evidence for the design.')
  })

  it('shows the three counts in the heading', () => {
    const html = render([duration, { name: 'x', status: 'fail', detail: '' } as LabCheck])
    expect(html).toContain('1 fail')
    expect(html).toContain('0 not verified')
    expect(html).toContain('1 pass')
  })
})
