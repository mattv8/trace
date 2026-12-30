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
  for (const visual of [undefined, { type: 'unknown', ref: 'U1' }, { ...range, low: NaN }, { ...range, low: 11 }, { ...slope, period_s: 0 }, { ...solver, guide_step_s: Infinity }, { ...solver, benches: [{ bench: 'invalid', step_s: 0, max_step_s: null }] }, { ...firmware, end_ns: 0 }]) {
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
  expect(html({ ...range, low: null })).toContain('no documented minimum')
  expect(html({ ...range, high: null })).toContain('no documented maximum')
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
  expect(noGlitch).toContain('bench step')
  expect(noGlitch).toContain('1 unset, 1 coarse')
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
  expect(result).toContain('approximately <span class="num">30</span> steps')
  expect(result).toContain('fewer than 1 step')
})

test('renders range boundaries, breaks, lanes and exact ranges', () => {
  const points: ParameterRangeVisual['points'] = [
    { value: -50, position: 'below', origins: [{ kind: 'binding' }] },
    { value: 100, position: 'above', origins: [{ kind: 'binding' }] },
    { value: 5, position: 'inside', origins: [{ kind: 'binding' }] },
    { value: 5.01, position: 'inside', origins: [{ kind: 'binding' }] },
  ]
  const result = html({ ...range, points })
  expect(result).toContain('>0 V</text>')
  expect(result).toContain('>10 V</text>')
  expect(result.match(/l 3 8 l 3 -8 l 3 8/g)).toHaveLength(2)
  expect(result).toContain('cy="19"')
  expect(result).toContain('class="meta-row"')
  const exact = html({ ...range, low: 5, high: 5, typical: 5, points: [] })
  expect(exact).toContain('exactly 5 V')
  expect(exact.match(/>5 V<\/text>/g)).toHaveLength(1)
  expect(exact).not.toContain('typical')
})

test('renders solver references and firmware serial match without unsafe literals', () => {
  const benches = Array.from({ length: 16 }, (_, index) => ({ bench: `bench${index}`, step_s: 0.01, max_step_s: null }))
  const result = html({ ...solver, glitch_immunity_s: 0.001, benches })
  expect(result).toContain('16 unset')
  expect(result).not.toContain('16 coarse')
  expect(result).toContain('Show 12 more')
  expect(result).toContain('>Glitch</text>')
  expect(result).toContain('>Assert</text>')
  expect(result.match(/class="risk-warning"/g)).toHaveLength(1)
  const single = html({ ...solver, benches: [{ bench: 'one', step_s: 0.001, max_step_s: null }] })
  expect(single).toContain('approximately <span class="num">1</span> step')
  const serial = { ...firmware.checks[0], serial_match: { mode: 'contains' as const, text: 'READY' } }
  expect(html({ ...firmware, checks: [serial] })).toContain('contains &quot;READY&quot;')
  expect(html({ ...firmware, checks: Array.from({ length: 7 }, () => serial) })).toContain('Show 1 more')
  const slopes = Array.from({ length: 5 }, (_, index) => ({ slope_a_per_s: index, slope_a_per_period: index + 1, origins: [{ kind: 'default' as const }] }))
  expect(html({ ...slope, reference_slope_a_per_period: 1e-7, configured_slopes: slopes })).toContain('Show 1 more')
  expect(html({ ...slope, reference_slope_a_per_period: 1e-7 })).not.toContain('e−')
  for (const visual of [range, slope, solver, firmware]) {
    expect(html(visual)).not.toMatch(/[·•|]|#[0-9a-f]{3,8}(?:[";]|$)/i)
  }
})

test('anchors edge boundary labels inside the axis and keeps the solver disclosure last', () => {
  const edge = html({ ...range, points: [] })
  expect(edge).toContain('text-anchor="start"')
  expect(edge).toContain('text-anchor="end"')
  const benches = Array.from({ length: 16 }, (_, index) => ({ bench: `bench${index}`, step_s: 0.01, max_step_s: null }))
  const solverMarkup = html({ ...solver, benches })
  expect(solverMarkup.indexOf('Ripple period not checked.')).toBeLessThan(solverMarkup.indexOf('Show 12 more'))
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
  test('expands solver benches', async () => {
    const page = createTestPage()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    const root = createRoot(page.place as unknown as Element)
    const benches = Array.from({ length: 16 }, (_, index) => ({ bench: `bench${index}`, step_s: 0.01, max_step_s: null }))
    root.render(<ReleaseDecisionVisual visual={{ ...solver, benches }} captionId="caption" />)
    await page.someTasks()
    page.press('Show 12 more')
    await page.someTasks()
    expect(page.place.text).toContain('bench15')
    expect(page.place.text).toContain('Show fewer')
    root.unmount()
    await page.someTasks()
  })
})
