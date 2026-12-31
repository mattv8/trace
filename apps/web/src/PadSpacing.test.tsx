import { expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { PadSpacing } from './PadSpacing'
import { isPadSpacing, padSpacingLead, gap } from './padSpacingData'

const data = {
  status: 'below', pairs: [
    { pads: ['2', '3'], side: 'top', gap_mm: 0.189999, exact: true, status: 'below' },
    { pads: ['3', '4'], side: 'top', gap_mm: 0.2, exact: false, status: 'unverified' },
  ], unmeasured_pads: [], choices: { process: null, outer_copper_oz: null, solder_mask_color: null }, minimum_mm: 0.22,
  limits: [], compatible_colors: ['green'], source: 'https://example.com', verified_on: '2026-12-31',
}

it('shows truncated gaps, alternative pairs and the below status', () => {
  const html = renderToStaticMarkup(<PadSpacing refName="IC1" value={data} />)
  expect(html).toContain('At least 0.20 mm')
  expect(html).toContain('Not verified')
  expect(html).toContain('Below minimum')
  expect(html).toContain('<details')
  expect(html).toContain('data-pad-spacing="IC1"')
})

it.each([[0.19, '0.19'], [0.189999, '0.1899'], [0.57, '0.57'], [0.1778, '0.1778'], [0.2, '0.20']])(
  'truncates %s without floating-point noise', (value, expected) => {
    expect(gap(value)).toBe(`${expected} mm`)
  },
)

it('names undecided target choices for a dependent finding', () => {
  const html = renderToStaticMarkup(<PadSpacing value={{ ...data, status: 'depends', compatible_colors: [] }} />)
  expect(html).toContain('process')
  expect(html).toContain('outer copper weight')
  expect(html).toContain('solder mask color')
  expect(html).toContain('Decide the process, outer copper weight and solder mask color.')
  expect(html).not.toContain('Ask PCBWay')
  const partial = renderToStaticMarkup(<PadSpacing value={{ ...data, status: 'depends',
    choices: { process: 'standard', outer_copper_oz: 1, solder_mask_color: null } }} />)
  expect(partial).toContain('Decide the solder mask color')
  expect(partial).not.toContain('Decide process')
})

it('offers PCBWay review for below and unverified findings', () => {
  const below = renderToStaticMarkup(<PadSpacing value={data} />)
  expect(below).toContain('Choose a green mask, or ask PCBWay to review the part.')
  const several = renderToStaticMarkup(<PadSpacing value={{ ...data, compatible_colors: ['green', 'blue', 'matte_black'] }} />)
  expect(several).toContain('Choose a green, blue or matte black mask, or ask PCBWay to review the part.')
  expect(below).toContain('or ask PCBWay to review the part')
  expect(renderToStaticMarkup(<PadSpacing value={{ ...data, compatible_colors: [] }} />)).toContain('Ask PCBWay to review the part')
  const unverified = renderToStaticMarkup(<PadSpacing value={{ ...data, status: 'unverified', pairs: [{ ...data.pairs[0], exact: false }] }} />)
  expect(unverified).toContain('0.22 mm')
  expect(unverified).toContain('outline around the pad')
  expect(unverified).toContain('Ask PCBWay to review the part')
})

it('rejects missing or invalid choices and supports unmeasured pads', () => {
  expect(renderToStaticMarkup(<PadSpacing value={{ ...data, choices: {} }} />)).toBe('')
  expect(renderToStaticMarkup(<PadSpacing value={{ ...data, choices: { ...data.choices, process: 'unknown' } }} />)).toBe('')
  const html = renderToStaticMarkup(<PadSpacing value={{ ...data, status: 'unverified', pairs: [], unmeasured_pads: ['5'] }} />)
  expect(html).toContain('Unmeasured pads')
  expect(html).toContain('5')
})

it('identifies the external source link and its new tab to assistive technology', () => {
  const html = renderToStaticMarkup(<PadSpacing value={data} />)
  expect(html).toContain('target="_blank"')
  expect(html).toContain('rel="noopener noreferrer"')
  expect(html).toContain('aria-label="PCBWay pad spacing source (opens in new tab)"')
})

it('summarizes long published limits and keeps their rows in details', () => {
  const limits = [0.1524, 0.19, 0.22, 0.35].map((minimum_mm, index) => ({
    process: 'standard', outer_copper_oz: 1, colors: [`color${index}`], minimum_mm,
  }))
  const html = renderToStaticMarkup(<PadSpacing value={{ ...data, minimum_mm: null, limits }} />)
  expect(html).toContain('0.1524 to 0.35 mm')
  expect(html).toMatch(/<details[^>]*><summary>[^<]*0\.1524 to 0\.35 mm/)
  expect(html.match(/data-pad-spacing-limit/g)).toHaveLength(4)
  const short = renderToStaticMarkup(<PadSpacing value={{ ...data, minimum_mm: null, limits: limits.slice(0, 1), pairs: [] }} />)
  expect(short).toContain('0.1524 mm · Standard PCB · 1 oz · color0')
  expect(short).not.toContain('<details')
})

it('validates pair status and gaps and shortens only valid finding leads', () => {
  for (const pair of [{ ...data.pairs[0], gap_mm: -1 }, { ...data.pairs[0], gap_mm: NaN }, { ...data.pairs[0], status: 'unknown' }]) {
    expect(isPadSpacing({ ...data, pairs: [pair] })).toBe(false)
  }
  expect(padSpacingLead({ code: 'pcbway_pad_spacing', message: 'Pads are 0.21 mm apart. PCBWay says more.', pad_spacing: data })).toBe('Pads are 0.21 mm apart.')
})

it('orders the facts and offers the target action only when useful', () => {
  const html = renderToStaticMarkup(<PadSpacing value={data} onOpenTarget={() => {}} />)
  expect(html.indexOf('Next step')).toBeLessThan(html.indexOf('Minimum for a mask bridge'))
  expect(html.indexOf('Minimum for a mask bridge')).toBeLessThan(html.indexOf('Source'))
  expect(html).toContain('data-open-stage="package"')
  expect(renderToStaticMarkup(<PadSpacing value={data} />)).not.toContain('data-open-stage')
  expect(renderToStaticMarkup(<PadSpacing value={{ ...data, status: 'depends', compatible_colors: [] }} onOpenTarget={() => {}} />)).toContain('data-open-stage')
  expect(renderToStaticMarkup(<PadSpacing value={{ ...data, compatible_colors: [] }} onOpenTarget={() => {}} />)).not.toContain('data-open-stage')
})

it('orders limits and names unlisted choices', () => {
  const limits = [
    { process: 'advanced', outer_copper_oz: 1, colors: ['black'], minimum_mm: 0.23 },
    { process: 'standard', outer_copper_oz: 2, colors: ['green'], minimum_mm: 0.2 },
    { process: 'standard', outer_copper_oz: 1, colors: ['green'], minimum_mm: 0.19 },
  ]
  const html = renderToStaticMarkup(<PadSpacing value={{ ...data, minimum_mm: null, limits }} />)
  expect(html).toContain('<ul><li')
  expect(html.indexOf('0.19 mm · Standard')).toBeLessThan(html.indexOf('0.20 mm · Standard'))
  expect(html.indexOf('0.20 mm · Standard')).toBeLessThan(html.indexOf('0.23 mm · Advanced'))
  const none = renderToStaticMarkup(<PadSpacing value={{ ...data, minimum_mm: null, choices: { process: 'advanced', outer_copper_oz: 1, solder_mask_color: 'blue' } }} />)
  expect(none).toContain('None published for Advanced PCB, 1 oz, Blue mask')
})

it('shows dependent and unverified statuses and ignores malformed payloads', () => {
  for (const [status, label] of [['depends', 'Depends on choices'], ['unverified', 'Not verified']]) {
    expect(renderToStaticMarkup(<PadSpacing refName="IC1" value={{ ...data, status }} />)).toContain(label)
  }
  expect(renderToStaticMarkup(<PadSpacing refName="IC1" value={{ status: 'below' }} />)).toBe('')
})
