import { describe, expect, test } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabFields } from './LabFields.tsx'
import type { LabInfo, LabSettings } from './lab'
import { generalError, retainGeneralSettings, validSettings } from './labFields'

const info = (profile: LabInfo['profile']): LabInfo => ({ revision: 'r', profile, models: [], backends: [], defaults: {} })
const garage: LabSettings = { scenario: 'startup', voltage: 20, usb_voltage: 5, load_ma: 100, tolerance_pct: 5, temperature_c: 25, fault: 'none' }
const passive: LabSettings = { mode: 'dc', supply: 'VIN', output: 'OUT', voltage: 3.3, duration_s: 0.01 }

describe('lab settings validation', () => {
  test.each([
    ['voltage', 0, 30], ['usb_voltage', 0, 5.25], ['load_ma', 0, 1000],
    ['tolerance_pct', 0, 20], ['temperature_c', -20, 80],
  ])('checks garage %s bounds', (key, min, max) => {
    expect(validSettings(info('garage'), { ...garage, [key]: min }, [])).toBe(true)
    expect(validSettings(info('garage'), { ...garage, [key]: max }, [])).toBe(true)
    expect(validSettings(info('garage'), { ...garage, [key]: min - 0.001 }, [])).toBe(false)
    expect(validSettings(info('garage'), { ...garage, [key]: max + 0.001 }, [])).toBe(false)
    expect(validSettings(info('garage'), { ...garage, [key]: '' }, [])).toBe(false)
  })
  test('rejects invalid enum and non-finite values including hidden values', () => {
    expect(validSettings(info('garage'), { ...garage, scenario: 'usb', voltage: Infinity }, [])).toBe(false)
    expect(validSettings(info('garage'), { ...garage, fault: 'bad' }, [])).toBe(false)
    expect(validSettings(info('garage'), { ...garage, scenario: 'bad' }, [])).toBe(false)
  })
  test('checks passive bounds and net choices', () => {
    const nets = ['VIN', 'OUT']
    expect(validSettings(info('passive'), passive, nets)).toBe(true)
    for (const voltage of [0.001, 1000]) expect(validSettings(info('passive'), { ...passive, voltage }, nets)).toBe(true)
    for (const duration_s of [1e-9, 1000]) expect(validSettings(info('passive'), { ...passive, duration_s }, nets)).toBe(true)
    expect(validSettings(info('passive'), { ...passive, voltage: 0 }, nets)).toBe(false)
    expect(validSettings(info('passive'), { ...passive, duration_s: 0 }, nets)).toBe(false)
    expect(validSettings(info('passive'), { ...passive, output: 'MISSING' }, nets)).toBe(false)
    expect(validSettings(info('passive'), { ...passive, mode: 'bad' }, nets)).toBe(false)
  })
  test('rejects ground as supply but permits it as output', () => {
    const nets = ['VIN', 'OUT', 'GND']
    expect(validSettings(info('passive'), { ...passive, supply: 'GND' }, nets)).toBe(false)
    expect(validSettings(info('passive'), { ...passive, output: 'GND' }, nets)).toBe(true)
    const html = renderToStaticMarkup(createElement(LabFields, { info: info('passive'), settings: { ...passive, supply: 'GND', output: 'GND' }, nets, onChange: () => {} }))
    expect(html).toMatch(/data-lab-field="supply"[\s\S]*?aria-invalid="true"/)
    expect(html).toContain('Supply cannot be GND.')
    expect(html).toMatch(/data-lab-field="output"[\s\S]*?aria-invalid="false"/)
  })
  test('validates LED and unsupported profiles', () => {
    expect(validSettings(info('led'), { voltage: 0 }, [])).toBe(true)
    expect(validSettings(info('led'), { voltage: 12 }, [])).toBe(true)
    expect(validSettings(info('led'), { voltage: 12.1 }, [])).toBe(false)
    expect(validSettings(info('unsupported'), {}, [])).toBe(false)
  })
  test('renders scenario and mode dependent fields with inline errors', () => {
    const render = (profile: LabInfo['profile'], settings: LabSettings) => renderToStaticMarkup(createElement(LabFields, { info: info(profile), settings, nets: ['VIN', 'OUT'], onChange: () => {} }))
    const usb = render('garage', { ...garage, scenario: 'usb' })
    expect(usb).toContain('data-lab-field="usb_voltage"')
    expect(usb).not.toContain('data-lab-field="voltage"')
    expect(render('garage', garage)).not.toContain('data-lab-field="usb_voltage"')
    expect(render('passive', passive)).not.toContain('data-lab-field="duration_s"')
    expect(render('passive', { ...passive, mode: 'tran' })).toContain('data-lab-field="duration_s"')
    const invalid = render('garage', { ...garage, scenario: 'usb', voltage: -1 })
    expect(invalid).toContain('data-lab-field="voltage"')
    expect(invalid).toContain('aria-invalid="true"')
    expect(invalid).toContain('0–30 V')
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
