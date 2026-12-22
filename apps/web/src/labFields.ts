import type { LabInfo, LabSettings } from './lab'

type NumberField = { key: string; label: string; min: number; max: number; step: number; unit: string }
type SelectField = { key: string; label: string; options: [string, string][] }
type NetField = { key: string; label: string }

export const garageNumbers: NumberField[] = [
  { key: 'voltage', label: 'Supply voltage', min: 0, max: 30, step: 0.1, unit: 'V' },
  { key: 'usb_voltage', label: 'USB voltage', min: 0, max: 5.25, step: 0.05, unit: 'V' },
  { key: 'load_ma', label: 'Load', min: 0, max: 1000, step: 10, unit: 'mA' },
  { key: 'tolerance_pct', label: 'Tolerance', min: 0, max: 20, step: 0.5, unit: '%' },
  { key: 'temperature_c', label: 'Temperature', min: -20, max: 80, step: 1, unit: '°C' },
]
export const passiveNumbers: NumberField[] = [
  { key: 'voltage', label: 'Supply voltage', min: 0.001, max: 1000, step: 0.001, unit: 'V' },
  { key: 'duration_s', label: 'Duration', min: 1e-9, max: 1000, step: 1e-9, unit: 's' },
]
export const ledNumbers: NumberField[] = [
  { key: 'voltage', label: 'Supply voltage', min: 0, max: 12, step: 0.1, unit: 'V' },
]
export const scenario: SelectField = { key: 'scenario', label: 'Scenario', options: [
  ['startup', 'Startup'], ['door', 'Door pulse'], ['light', 'Light pulse'], ['lock', 'Lock pulse'],
  ['brownout', 'Brownout'], ['decay', 'Slow power-down'], ['reset', 'Reset'], ['sweep', 'Supply sweep'], ['usb', 'USB only'],
  ['both', 'USB + supply'], ['handover', 'Accessory loss with USB'], ['crash', 'Crash/recovery'],
] }
export const fault: SelectField = { key: 'fault', label: 'Fault', options: [
  ['none', 'None'], ['open_led', 'Open LED'], ['open_fuse', 'Open fuse'],
] }
export const mode: SelectField = { key: 'mode', label: 'Mode', options: [
  ['op', 'Operating point'], ['dc', 'DC sweep'], ['tran', 'Transient'],
] }
export const netFields: NetField[] = [{ key: 'supply', label: 'Supply' }, { key: 'output', label: 'Output' }]

export function numberError(field: NumberField, value: string | number | undefined): string | undefined {
  if (value === undefined || String(value).trim() === '' || !Number.isFinite(Number(value)) || Number(value) < field.min || Number(value) > field.max) {
    return `${field.min}–${field.max} ${field.unit}`
  }
}

export function netError(value: string | number | undefined, nets: string[], key: string): string | undefined {
  if (typeof value !== 'string' || !nets.includes(value) || !/^[A-Za-z0-9_+./~-]{1,64}$/.test(value)) return 'Choose a net from this design.'
  if (key === 'supply' && value === 'GND') return 'Supply cannot be GND.'
}

export function selectError(field: SelectField, value: string | number | undefined): string | undefined {
  if (!field.options.some(([option]) => option === value)) return 'Choose an option.'
}

export function generalError(info: LabInfo, settings: LabSettings): { bench?: string; corner?: string } {
  const bench = info.benches?.find(item => item.id === settings.bench)
  if (!bench) return { bench: 'Choose a testbench.' }
  if (!bench.corners.includes(String(settings.corner))) return { corner: 'Choose a corner for this bench.' }
  return {}
}

export function retainGeneralSettings(info: LabInfo, previous: LabSettings): { settings: LabSettings; notice?: string } {
  const benches = info.benches ?? []
  const benchFor = (id: unknown) => benches.find(bench => bench.id === id)
  const bench = benchFor(previous.bench) ?? benchFor(info.defaults.bench) ?? benches[0]
  if (!bench) return { settings: {} }
  const corner = [previous.corner, info.defaults.corner].find(value => value !== undefined && bench.corners.includes(String(value))) ?? bench.corners[0]
  const settings = { bench: bench.id, corner }
  if (previous.bench !== undefined && previous.bench !== bench.id) {
    return { settings, notice: `Testbench "${previous.bench}" no longer exists; using "${bench.id}".` }
  }
  if (previous.corner !== undefined && previous.corner !== corner) {
    return { settings, notice: `Corner "${previous.corner}" is not in testbench "${bench.id}"; using "${corner}".` }
  }
  return { settings }
}

export function validSettings(info: LabInfo, settings: LabSettings, nets: string[]): boolean {
  if (info.profile === 'unsupported') return false
  if (info.profile === 'general') {
    const errors = generalError(info, settings)
    return !errors.bench && !errors.corner
  }
  const numbers = info.profile === 'garage' ? garageNumbers : info.profile === 'passive' ? passiveNumbers : ledNumbers
  if (numbers.some(field => numberError(field, settings[field.key]))) return false
  const selects = info.profile === 'garage' ? [scenario, fault] : info.profile === 'passive' ? [mode] : []
  if (selects.some(field => selectError(field, settings[field.key]))) return false
  return info.profile !== 'passive' || netFields.every(field => !netError(settings[field.key], nets, field.key))
}
