import { afterEach, describe, expect, test, vi } from 'vitest'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { ReleaseDecisionVisual, canRenderReleaseDecisionVisual } from './ReleaseDecisionVisual'
import { createTestPage } from './reactTestPage'
import type { ConverterSlopeVisual, FirmwareChecksVisual, ParameterRangeVisual, ReleaseDecisionVisual as Visual, SolverStepVisual } from './types'

const range: ParameterRangeVisual = {
  type: 'parameter_range', ref: 'U1', part_label: 'Part', parameter: 'voltage', unit: 'V',
  basis: 'fact', low: 0, high: 10, typical: 5,
  points: [{ value: 11, position: 'above', origins: [{ kind: 'binding' }, { kind: 'corner', bench: 'startup', corner: 'hot' }] }],
}
const slope: ConverterSlopeVisual = {
  type: 'converter_slope', ref: 'U2', part_label: 'Converter', switching_frequency_hz: 100000,
  period_s: 0.00001, peak_limit_a: 5, valley_limit_a: 1, reference_slope_a_per_period: 1,
  model_upper_slope_a_per_period: 2, configured_slopes: [{ slope_a_per_s: 200000, slope_a_per_period: 2, origins: [{ kind: 'default' }] }],
}
const solver: SolverStepVisual = {
  type: 'solver_step', ref: 'U3', part_label: 'Supervisor', glitch_immunity_s: null,
  assertion_delay_s: 0.001, guide_step_s: 0.0001, benches: [{ bench: 'unset', step_s: 0.01, max_step_s: null }, { bench: 'coarse', step_s: 0.01, max_step_s: 0.001 }],
}
const firmware: FirmwareChecksVisual = {
  type: 'firmware_checks', ref: 'U4', scenario: 'startup', end_ns: 10000, observe_from_ns: 0,
  checks: [
    { kind: 'serial', status: 'pass', detail: 'Found', gpio: null, observe_from_ns: 0, after_ns: null, min_ns: null, max_ns: null, serial_match: null },
    { kind: 'pulse', status: 'fail', detail: 'Missing pulse', gpio: 4, observe_from_ns: 1, after_ns: null, min_ns: 2, max_ns: 4, serial_match: null },
    { kind: 'quiet', status: 'unknown', detail: 'No evidence', gpio: 5, observe_from_ns: 0, after_ns: null, min_ns: null, max_ns: null, serial_match: null },
  ],
}
const html = (visual?: Visual) => renderToStaticMarkup(<ReleaseDecisionVisual visual={visual} captionId="caption" />)

test('rejects missing, unknown and invalid numeric data', () => {
  for (const visual of [undefined, { type: 'unknown', ref: 'U1' }, { ...range, low: NaN }, { ...range, low: 11 }, { ...slope, period_s: 0 }, { ...solver, guide_step_s: Infinity }, { ...firmware, end_ns: 0 }]) {
    expect(canRenderReleaseDecisionVisual(visual as Visual)).toBe(false)
    expect(html(visual as Visual)).toBe('')
  }
})

test('shows fact and assumed ranges, open ends, offsets and merged origins', () => {
  const fact = html(range)
  expect(fact).toContain('Datasheet limit')
  expect(fact).toContain('×2')
  expect(fact).toContain('startup, hot')
  expect(fact).toContain('data-range-position="above"')
  expect(html({ ...range, basis: 'assumption' })).toContain('fill="url(#')
  expect(html({ ...range, low: null })).toContain('No documented minimum')
  expect(html({ ...range, high: null })).toContain('No documented maximum')
  expect(fact).not.toContain('·')
  expect(fact).not.toMatch(/#[0-9a-f]{3,8}(?:[";]|$)/i)
})

test('nudges a near-edge marker and shortens extreme axes', () => {
  expect(html({ ...range, points: [{ ...range.points[0], value: 10.001 }] })).toContain('Near edge')
  const extreme = html({ ...range, points: [{ ...range.points[0], value: 100 }] })
  expect(extreme).toContain('data-axis-break="true"')
  expect(extreme).toContain('Axis shortened.')
})

test('renders converter and solver references without a timing verdict', () => {
  const converter = html(slope)
  expect(converter).toContain('Unrecovered ramp droop')
  expect(converter).toContain('Above reference')
  expect(converter).toContain('per period')
  const noGlitch = html(solver)
  expect(noGlitch).toContain('Not set: the solver chooses')
  expect(noGlitch).toContain('Ripple period not checked.')
  expect(noGlitch).toContain('not a timing verdict')
  expect(noGlitch).not.toContain('Pass')
  expect(html({ ...solver, glitch_immunity_s: 0.0005 })).not.toBe(noGlitch)
})

test('labels figures and describes converter values consistently', () => {
  for (const visual of [range, slope, solver, firmware]) {
    const result = html(visual)
    expect(result).toContain('aria-labelledby="caption-title"')
    expect(result).toContain('aria-describedby="caption"')
    expect(result).not.toContain('<figcaption')
  }
  const result = html({ ...slope, reference_slope_a_per_period: 0.8, model_upper_slope_a_per_period: 1.6, configured_slopes: [{ slope_a_per_s: 1, slope_a_per_period: 1.6, origins: [{ kind: 'default' }, { kind: 'binding' }, { kind: 'corner', bench: 'startup', corner: 'hot' }] }] })
  expect(result).toContain('0.8 A')
  expect(result).toContain('1.6 A')
  expect(result).not.toContain('800 mA')
  expect(result).not.toContain('TI ')
  for (const label of ['Peak limit', 'Valley limit', 'Period', 'Default', 'Design binding', 'startup, hot']) expect(result).toContain(label)
})

test('rounds solver steps and describes sub-step windows', () => {
  const result = html({ ...solver, assertion_delay_s: 3e-7, benches: [{ bench: 'precise', step_s: 1e-8, max_step_s: 1e-8 }, { bench: 'large', step_s: 1e-6, max_step_s: 1e-6 }] })
  expect(result).toContain('approximately 30 steps')
  expect(result).toContain('fewer than 1 step')
})

test('sorts and describes emulated firmware checks', () => {
  const result = html(firmware)
  expect(result).toContain('Emulated qualification')
  expect(result.indexOf('Missing pulse')).toBeLessThan(result.indexOf('Found'))
  expect(result).toContain('Not verified')
  expect(result).toContain('data-status="warning">Not verified')
  expect(canRenderReleaseDecisionVisual({ ...firmware, checks: [{ ...firmware.checks[1], gpio: null }] })).toBe(false)
  const withLink = renderToStaticMarkup(<ReleaseDecisionVisual visual={firmware} captionId="caption" onOpenFirmwareLab={() => {}} />)
  expect(withLink.indexOf('</ul>')).toBeLessThan(withLink.indexOf('Open Firmware Lab'))
  expect(result).not.toMatch(/measured|simulated|·/i)
})

describe('visual interactions', () => {
  afterEach(() => vi.unstubAllGlobals())
  test('expands range points and opens Firmware Lab', async () => {
    const page = createTestPage()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    const root = createRoot(page.place as unknown as Element)
    const points = Array.from({ length: 5 }, (_, value) => ({ value, position: 'inside' as const, origins: [{ kind: 'binding' as const }] }))
    root.render(<ReleaseDecisionVisual visual={{ ...range, points }} captionId="caption" />)
    await page.someTasks()
    expect(page.place.all().find(node => node.text === 'Show 1 more')?.handlers['aria-expanded']).toBe(false)
    page.press('Show 1 more')
    await page.someTasks()
    expect(page.place.all().find(node => node.text === 'Show fewer')?.handlers['aria-expanded']).toBe(true)
    expect(page.place.text).toContain('Show fewer')
    page.press('Show fewer')
    await page.someTasks()
    expect(page.place.text).toContain('Show 1 more')
    const open = vi.fn()
    root.render(<ReleaseDecisionVisual visual={firmware} captionId="caption" onOpenFirmwareLab={open} />)
    await page.someTasks()
    page.press('Open Firmware Lab →')
    expect(open).toHaveBeenCalledOnce()
    root.unmount()
    await page.someTasks()
  })
})
