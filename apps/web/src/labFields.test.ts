import { describe, expect, test } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabFields } from './LabFields.tsx'
import type { LabField, LabInfo, LabSettings } from './lab'
import { generalError, retainGeneralSettings, validSettings } from './labFields'

// The rows the server sends for each circuit model, written from the values the page used before.
const garageFields: LabField[] = [
  { key: 'scenario', label: 'Scenario', kind: 'select', options: [
    ['startup', 'Startup'], ['door', 'Door pulse'], ['light', 'Light pulse'], ['lock', 'Lock pulse'],
    ['brownout', 'Brownout'], ['decay', 'Slow power-down'], ['reset', 'Reset'], ['sweep', 'Supply sweep'], ['usb', 'USB only'],
    ['both', 'USB + supply'], ['handover', 'Accessory loss with USB'], ['crash', 'Crash/recovery'],
  ] },
  { key: 'voltage', label: 'Supply voltage', kind: 'number', min: 0, max: 30, step: 0.1, unit: 'V', when: { key: 'scenario', not_in: ['usb'] } },
  { key: 'usb_voltage', label: 'USB voltage', kind: 'number', min: 0, max: 5.25, step: 0.05, unit: 'V', when: { key: 'scenario', in: ['usb', 'both'] } },
  { key: 'load_ma', label: 'Load', kind: 'number', min: 0, max: 1000, step: 10, unit: 'mA' },
  { key: 'tolerance_pct', label: 'Tolerance', kind: 'number', min: 0, max: 20, step: 0.5, unit: '%' },
  { key: 'temperature_c', label: 'Temperature', kind: 'number', min: -20, max: 80, step: 1, unit: '°C' },
  { key: 'fault', label: 'Fault', kind: 'select', options: [['none', 'None'], ['open_led', 'Open LED'], ['open_fuse', 'Open fuse']] },
]
const passiveFields: LabField[] = [
  { key: 'mode', label: 'Mode', kind: 'select', options: [['op', 'Operating point'], ['dc', 'DC sweep'], ['tran', 'Transient']] },
  { key: 'supply', label: 'Supply', kind: 'net' },
  { key: 'output', label: 'Output', kind: 'net' },
  { key: 'voltage', label: 'Supply voltage', kind: 'number', min: 0.001, max: 1000, step: 0.001, unit: 'V' },
  { key: 'duration_s', label: 'Duration', kind: 'number', min: 1e-9, max: 1000, step: 1e-9, unit: 's', when: { key: 'mode', in: ['tran'] } },
]
const ledFields: LabField[] = [{ key: 'voltage', label: 'Supply voltage', kind: 'number', min: 0, max: 12, step: 0.1, unit: 'V' }]

const info = (profile: LabInfo['profile'], fields: LabField[] = []): LabInfo => ({ revision: 'r', label: profile, profile, fields, models: [], backends: [], defaults: {} })
const garageInfo = info('garage', garageFields)
const passiveInfo = info('passive', passiveFields)
const ledInfo = info('led', ledFields)
const garage: LabSettings = { scenario: 'startup', voltage: 20, usb_voltage: 5, load_ma: 100, tolerance_pct: 5, temperature_c: 25, fault: 'none' }
const passive: LabSettings = { mode: 'dc', supply: 'VIN', output: 'OUT', voltage: 3.3, duration_s: 0.01 }

const render = (lab: LabInfo, settings: LabSettings, nets: string[] = ['VIN', 'OUT']) => renderToStaticMarkup(createElement(LabFields, { info: lab, settings, nets, onChange: () => {} }))
const shownKeys = (html: string) => [...html.matchAll(/data-lab-field="([^"]+)"/g)].map(match => match[1])

test('groups diagnostic benches and retains or replaces selections', () => {
  const lab: LabInfo = { ...info('general'), defaults: { bench: 'release', corner: 'nominal' }, benches: [
    { id: 'release', corners: ['nominal'] }, { id: 'companion', corners: ['nominal'], purpose: 'diagnostic' },
  ] }
  const selected = { bench: 'companion', corner: 'nominal' }
  expect(retainGeneralSettings(lab, selected).settings).toEqual(selected)
  expect(retainGeneralSettings(lab, { bench: 'removed', corner: 'nominal' }).settings).toEqual(lab.defaults)
  const html = render(lab, selected)
  expect(html).toContain('<optgroup label="Release">')
  expect(html).toContain('<optgroup label="Diagnostic">')
  expect(html).toContain('data-bench-purpose="diagnostic"')
  expect(html).toMatch(/<select[^>]*aria-describedby="lab-bench-purpose"/)
  expect(html).toContain('Companion diagnostic suite. Does not gate manufacturing sign-off.')
  expect(render({ ...lab, benches: lab.benches?.slice(0, 1) }, lab.defaults)).not.toContain('<optgroup')
  expect(render(lab, lab.defaults)).not.toContain('aria-describedby="lab-bench-purpose"')
  expect(render(lab, { bench: 'missing', corner: 'nominal' })).toMatch(/<select[^>]*aria-describedby="[^"]*-bench-error"/)
})

describe('lab settings validation', () => {
  test.each([
    ['voltage', 0, 30], ['usb_voltage', 0, 5.25], ['load_ma', 0, 1000],
    ['tolerance_pct', 0, 20], ['temperature_c', -20, 80],
  ])('checks garage %s bounds', (key, min, max) => {
    expect(validSettings(garageInfo, { ...garage, [key]: min }, [])).toBe(true)
    expect(validSettings(garageInfo, { ...garage, [key]: max }, [])).toBe(true)
    expect(validSettings(garageInfo, { ...garage, [key]: min - 0.001 }, [])).toBe(false)
    expect(validSettings(garageInfo, { ...garage, [key]: max + 0.001 }, [])).toBe(false)
    expect(validSettings(garageInfo, { ...garage, [key]: '' }, [])).toBe(false)
  })
  test('rejects invalid enum and non-finite values including hidden values', () => {
    expect(validSettings(garageInfo, { ...garage, scenario: 'usb', voltage: Infinity }, [])).toBe(false)
    expect(validSettings(garageInfo, { ...garage, fault: 'bad' }, [])).toBe(false)
    expect(validSettings(garageInfo, { ...garage, scenario: 'bad' }, [])).toBe(false)
  })
  test('checks passive bounds and net choices', () => {
    const nets = ['VIN', 'OUT']
    expect(validSettings(passiveInfo, passive, nets)).toBe(true)
    for (const voltage of [0.001, 1000]) expect(validSettings(passiveInfo, { ...passive, voltage }, nets)).toBe(true)
    for (const duration_s of [1e-9, 1000]) expect(validSettings(passiveInfo, { ...passive, duration_s }, nets)).toBe(true)
    expect(validSettings(passiveInfo, { ...passive, voltage: 0 }, nets)).toBe(false)
    expect(validSettings(passiveInfo, { ...passive, duration_s: 0 }, nets)).toBe(false)
    expect(validSettings(passiveInfo, { ...passive, output: 'MISSING' }, nets)).toBe(false)
    expect(validSettings(passiveInfo, { ...passive, mode: 'bad' }, nets)).toBe(false)
  })
  test('rejects ground as supply but permits it as output', () => {
    const nets = ['VIN', 'OUT', 'GND']
    expect(validSettings(passiveInfo, { ...passive, supply: 'GND' }, nets)).toBe(false)
    expect(validSettings(passiveInfo, { ...passive, output: 'GND' }, nets)).toBe(true)
    const html = render(passiveInfo, { ...passive, supply: 'GND', output: 'GND' }, nets)
    expect(html).toMatch(/data-lab-field="supply"[\s\S]*?aria-invalid="true"/)
    expect(html).toContain('Supply cannot be GND.')
    expect(html).toMatch(/data-lab-field="output"[\s\S]*?aria-invalid="false"/)
  })
  test('validates LED and unsupported profiles', () => {
    expect(validSettings(ledInfo, { voltage: 0 }, [])).toBe(true)
    expect(validSettings(ledInfo, { voltage: 12 }, [])).toBe(true)
    expect(validSettings(ledInfo, { voltage: 12.1 }, [])).toBe(false)
    expect(validSettings(info('unsupported'), {}, [])).toBe(false)
  })
  test('renders scenario and mode dependent fields with inline errors', () => {
    const usb = render(garageInfo, { ...garage, scenario: 'usb' })
    expect(usb).toContain('data-lab-field="usb_voltage"')
    expect(usb).not.toContain('data-lab-field="voltage"')
    expect(render(garageInfo, garage)).not.toContain('data-lab-field="usb_voltage"')
    expect(render(passiveInfo, passive)).not.toContain('data-lab-field="duration_s"')
    expect(render(passiveInfo, { ...passive, mode: 'tran' })).toContain('data-lab-field="duration_s"')
    const invalid = render(garageInfo, { ...garage, scenario: 'usb', voltage: -1 })
    expect(invalid).toContain('data-lab-field="voltage"')
    expect(invalid).toContain('aria-invalid="true"')
    expect(invalid).toContain('0–30 V')
  })
  test('shows a row whose condition is not met only when its own value is invalid', () => {
    expect(shownKeys(render(garageInfo, { ...garage, scenario: 'startup', usb_voltage: 5 }))).not.toContain('usb_voltage')
    expect(shownKeys(render(garageInfo, { ...garage, scenario: 'startup', usb_voltage: 9 }))).toContain('usb_voltage')
  })
  test('shows rows in the server order', () => {
    expect(shownKeys(render(passiveInfo, passive))).toEqual(['mode', 'supply', 'output', 'voltage'])
    expect(shownKeys(render(passiveInfo, { ...passive, mode: 'tran' }))).toEqual(['mode', 'supply', 'output', 'voltage', 'duration_s'])
  })
  test('ignores a row of an unknown kind without failing', () => {
    const lab = info('led', [{ key: 'gain', label: 'Gain', kind: 'slider' } as unknown as LabField, ...ledFields])
    expect(shownKeys(render(lab, { voltage: 3, gain: 1 }))).toEqual(['voltage'])
    expect(validSettings(lab, { voltage: 3 }, [])).toBe(true)
  })
  test('takes bounds, labels and units from the rows of any project', () => {
    const gain: LabField[] = [{ key: 'gain', label: 'Gain', kind: 'number', min: 1, max: 10, step: 1, unit: 'x' }]
    const lab = info('led', gain)
    expect(validSettings(lab, { gain: 10 }, [])).toBe(true)
    expect(validSettings(lab, { gain: 11 }, [])).toBe(false)
    expect(render(lab, { gain: 11 })).toContain('1–10 x')
    expect(render(lab, { gain: 2 })).toContain('Gain <span class="lab-field-unit">(x)</span>')
  })
})

describe('general profile', () => {
  const benches = [{ id: 'door', corners: ['nominal', 'hot'] }, { id: 'lock', corners: ['nominal'] }]
  const generalInfo: LabInfo = { ...info('general'), benches, defaults: { bench: 'door', corner: 'nominal' } }
  const pair: LabSettings = { bench: 'door', corner: 'hot' }

  test('accepts a listed bench and one of its corners only', () => {
    expect(validSettings(generalInfo, pair, [])).toBe(true)
    expect(validSettings(generalInfo, { bench: 'nope', corner: 'nominal' }, [])).toBe(false)
    expect(validSettings(generalInfo, { bench: 'lock', corner: 'hot' }, [])).toBe(false)
    expect(validSettings(generalInfo, { bench: 'door' }, [])).toBe(false)
  })

  test('rejects every selection when the design has no benches', () => {
    const empty = { ...info('general'), benches: [] }
    expect(validSettings(empty, pair, [])).toBe(false)
    expect(validSettings({ ...info('general') }, pair, [])).toBe(false)
  })

  test('reports the bench and corner errors with the chosen wording', () => {
    expect(generalError(generalInfo, { bench: 'nope' })).toEqual({ bench: 'Choose a testbench.' })
    expect(generalError(generalInfo, { bench: 'lock', corner: 'hot' })).toEqual({ corner: 'Choose a corner for this bench.' })
    expect(generalError(generalInfo, pair)).toEqual({})
  })

  test('keeps a still-valid bench and corner on revision change', () => {
    expect(retainGeneralSettings(generalInfo, { bench: 'door', corner: 'hot' })).toEqual({ settings: pair })
  })

  test('falls back and explains a dropped bench', () => {
    const result = retainGeneralSettings(generalInfo, { bench: 'gone', corner: 'hot' })
    expect(result.settings).toEqual({ bench: 'door', corner: 'hot' })
    expect(result.notice).toBe('Testbench "gone" no longer exists; using "door".')
  })

  test('falls back and explains a dropped corner on the same bench', () => {
    const result = retainGeneralSettings(generalInfo, { bench: 'door', corner: 'cold' })
    expect(result.settings).toEqual({ bench: 'door', corner: 'nominal' })
    expect(result.notice).toBe('Corner "cold" is not in testbench "door"; using "nominal".')
  })

  test('does not announce a fallback on first load', () => {
    expect(retainGeneralSettings(generalInfo, {})).toEqual({ settings: { bench: 'door', corner: 'nominal' } })
  })

  test('renders bench and corner selects and an empty-benches note', () => {
    const render = (benchList: LabInfo['benches'], settings: LabSettings) => renderToStaticMarkup(createElement(LabFields, { info: { ...info('general'), benches: benchList }, settings, nets: [], onChange: () => {} }))
    const html = render(benches, pair)
    expect(html).toContain('data-lab-field="bench"')
    expect(html).toContain('data-lab-field="corner"')
    expect(html).toContain('Testbench')
    expect(render([], {})).not.toContain('data-lab-field="bench"')
  })
})
