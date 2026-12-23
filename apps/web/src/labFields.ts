import type { LabCondition, LabField, LabInfo, LabNumberField, LabSelectField, LabSettings } from './lab'

const KINDS = ['number', 'select', 'net']

export function numberRows(info: LabInfo): LabNumberField[] {
  return info.fields.filter((field): field is LabNumberField => field.kind === 'number')
}

export function numberError(field: LabNumberField, value: string | number | undefined): string | undefined {
  if (value === undefined || String(value).trim() === '' || !Number.isFinite(Number(value)) || Number(value) < field.min || Number(value) > field.max) {
    return `${field.min}–${field.max} ${field.unit}`
  }
}

export function netError(value: string | number | undefined, nets: string[], key: string): string | undefined {
  if (typeof value !== 'string' || !nets.includes(value) || !/^[A-Za-z0-9_+./~-]{1,64}$/.test(value)) return 'Choose a net from this design.'
  if (key === 'supply' && value === 'GND') return 'Supply cannot be GND.'
}

export function selectError(field: LabSelectField, value: string | number | undefined): string | undefined {
  if (!field.options.some(([option]) => option === value)) return 'Choose an option.'
}

function fieldError(field: LabField, value: string | number | undefined, nets: string[]): string | undefined {
  if (field.kind === 'number') return numberError(field, value)
  if (field.kind === 'select') return selectError(field, value)
  if (field.kind === 'net') return netError(value, nets, field.key)
}

function conditionHolds(when: LabCondition | undefined, settings: LabSettings): boolean {
  if (!when) return true
  const value = settings[when.key]
  if ('in' in when) return when.in.some(item => item === value)
  return !when.not_in.some(item => item === value)
}

// Rows of a known kind, in the server's order, that show now. An invalid row always shows, so its error can be read.
export function visibleFields(fields: LabField[], settings: LabSettings, nets: string[]): LabField[] {
  return fields.filter(field => KINDS.includes(field.kind)
    && (conditionHolds(field.when, settings) || fieldError(field, settings[field.key], nets) !== undefined))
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
  return info.fields.every(field => fieldError(field, settings[field.key], nets) === undefined)
}
