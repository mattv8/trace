import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { amountText } from './LabChecks'
import { LabStressAdvisories, stressSummaryCounts } from './LabStressAdvisories'
import type { LabReport, LabStressAdvisory } from './lab'

const base: LabStressAdvisory = {
  id: 'C1:reverse_voltage:nominal', ref: 'C1', mpn: 'CAP', kind: 'capacitor',
  quantity: 'reverse_voltage', terminals: ['C1.1', 'C1.2'], corner: 'nominal',
  source: 'https://example.com/data', status: 'exceeded', peak: 2, unit: 'V', allowed: 1, margin: -1,
}
const resistor: LabStressAdvisory = {
  ...base, id: 'R1:pulse_power:nominal', ref: 'R1', mpn: 'RES', kind: 'resistor', quantity: 'pulse_power',
  terminals: ['R1.1', 'R1.2'], peak: 5, unit: 'W', allowed: 10, margin: 5, peak_at_s: 0.001,
  peak_diff_v: 10, peak_current_a: 0.5, duration_s: 0.002, energy_j: 0.01, status: 'within_limit',
}
const render = (advisories?: LabStressAdvisory[], status: LabReport['status'] = 'simulated') =>
  renderToStaticMarkup(createElement(LabStressAdvisories, { report: { status, stress_advisories: advisories } as LabReport }))
/** Amounts use no-break or narrow spaces; compare with plain spaces. */
const plain = (html: string) => html.replace(/\u00a0/g, ' ')
const amount = (value: number, unit: string) => plain(amountText(value, unit))

describe('LabStressAdvisories', () => {
  it('hides absent, empty, and unavailable results', () => {
    expect(render()).toBe('')
    expect(render([])).toBe('')
    expect(render([base], 'unavailable')).toBe('')
  })

  it('counts and orders statuses and omits zero tallies', () => {
    const unverified = { ...base, id: 'unknown', status: 'insufficient_data' as const, peak: undefined, detail: 'Missing data' }
    const within = { ...base, id: 'within', status: 'within_limit' as const }
    expect(stressSummaryCounts([within, base, unverified])).toEqual({ exceeded: 1, unverified: 1, withinLimit: 1 })
    const html = render([within, unverified, base])
    expect(html.indexOf('data-stress-advisory="C1:')).toBeLessThan(html.indexOf('data-stress-advisory="unknown"'))
    expect(html.indexOf('data-stress-advisory="unknown"')).toBeLessThan(html.indexOf('data-stress-advisory="within"'))
    expect(html).toContain('colSpan="3" data-label="Allowed">Missing data')
    expect(render([base])).not.toContain('0 not verified')
    expect(render([base])).not.toContain('0 within limit')
  })

  it('deduplicates omitted protection by part and net', () => {
    const part = { ref: 'D1', value: 'TVS', net: 'VIN' }
    const html = render([{ ...base, omitted_protection: [part] }, { ...base, id: 'other', omitted_protection: [part] }])
    const banner = html.split('id="lab-stress-omitted"')[1].split('</div>')[0]
    expect(banner.match(/D1/g)).toHaveLength(1)
    expect(banner).toContain('TVS')
    expect(banner).toContain('VIN')
  })

  it('wraps the omitted-protection sentence in one span so the banner flex gap does not split it', () => {
    const html = render([{ ...base, omitted_protection: [{ ref: 'D1', net: 'VIN' }] }])
    expect(html).toMatch(/id="lab-stress-omitted" class="banner" data-tone="warning"><span>Left out of these peaks: /)
  })

  it('labels the section by its heading text alone, not the counts', () => {
    const html = render([base])
    expect(html).toContain('id="lab-stress-advisories-heading">Component stress</span>')
    expect(html).toContain('aria-labelledby="lab-stress-advisories-heading"')
  })

  it('explains the calculation without calling it a rating', () => {
    expect(render([base])).toContain("Calculated from this run&#x27;s simulated waveforms and compared with the cited limits. Not a measurement, and not a safety or reliability rating.")
  })

  it('renders routes, signed margins, and only HTTPS source links', () => {
    const html = render([base, { ...base, id: 'other', source: 'http://example.com/data' }])
    expect(html).toContain('C1.1')
    expect(html).toContain('C1.2')
    expect(html).toContain('→')
    expect(plain(html)).toContain('−1 V')
    expect(html).toContain('href="https://example.com/data"')
    expect(html).not.toContain('href="http://example.com/data"')
    expect(html).toContain('http://example.com/data')
    expect(html).not.toContain('data-check-name')
    expect(html).not.toMatch(/\b(Safe|Rated|Qualified|Pass)\b/)
  })

  it('shows the host as the source link text, with an accessible name that says it opens in a new tab', () => {
    const html = render([{ ...base, source: 'https://www.example.com/data' }])
    expect(html).toContain('>example.com</a>')
    expect(html).toContain('aria-label="Limit source for C1 (opens in new tab)"')
    expect(html).not.toContain('Datasheet')
  })

  it('leaves out an empty MPN from the part cell', () => {
    const html = render([{ ...base, mpn: '' }])
    expect(html).not.toContain('<span class="mono"></span>')
  })

  it('shows resistor peak voltage, peak current, pulse duration and energy', () => {
    const html = plain(render([resistor]))
    expect(html).toContain(amount(10, 'V'))
    expect(html).toContain(amount(0.5, 'A'))
    expect(html).toContain(`Pulse duration ${amount(0.002, 's')}`)
    expect(html).toContain(amount(0.01, 'J'))
  })

  it('shows a resistor energy curve with its energy as the peak and its pulse duration', () => {
    const energy: LabStressAdvisory = { ...resistor, id: 'R1:pulse_energy:nominal', quantity: 'pulse_energy', peak: 0.01, unit: 'J', allowed: 0.02, margin: 0.01 }
    const html = plain(render([energy]))
    expect(html).toContain(amount(0.01, 'J'))
    expect(html).toContain(`Pulse duration ${amount(0.002, 's')}`)
  })

  it('keeps calculated resistor measurements on an out-of-envelope pulse and shows the detail beside them', () => {
    const outside: LabStressAdvisory = { ...resistor, status: 'insufficient_data', detail: 'Outside the rated pulse envelope' }
    const html = plain(render([outside]))
    expect(html).toContain('data-label="Peak"')
    expect(html).toContain(amount(5, 'W'))
    expect(html).toContain(amount(10, 'V'))
    expect(html).toContain(amount(0.5, 'A'))
    expect(html).toContain(`Pulse duration ${amount(0.002, 's')}`)
    expect(html).toContain('colSpan="2" data-label="Allowed">Outside the rated pulse envelope')
  })

  it('omits a zero time above limit on a capacitor within its limit', () => {
    const within = { ...base, status: 'within_limit' as const, duration_s: 0 }
    expect(render([within])).not.toContain('Time above limit')
  })

  it('shows time above limit on a capacitor while the limit is exceeded', () => {
    const html = plain(render([{ ...base, duration_s: 0.001 }]))
    expect(html).toContain(`Time above limit ${amount(0.001, 's')}`)
  })
})
