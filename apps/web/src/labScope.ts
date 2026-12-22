export type ScopeTrace = { name: string; unit: string; values: number[] }

export function format(value: number): string {
  return Number(value.toPrecision(5)).toString()
}

export function groupTraces(x: number[], traces: ScopeTrace[]) {
  const groups: { unit: string; traces: ScopeTrace[] }[] = []
  const omitted: { name: string; reason: string }[] = []
  for (const trace of traces) {
    if (trace.values.length !== x.length || trace.values.some(value => !Number.isFinite(value))) {
      omitted.push({ name: trace.name, reason: trace.values.length !== x.length ? 'sample count differs from axis' : 'non-finite value' })
      continue
    }
    let group = groups.find(item => item.unit === trace.unit)
    if (!group) {
      group = { unit: trace.unit, traces: [] }
      groups.push(group)
    }
    group.traces.push(trace)
  }
  return { groups, omitted }
}

export function nearestIndex(x: number[], value: number): number {
  return x.reduce((best, sample, index) =>
    Math.abs(sample - value) < Math.abs(x[best] - value) ? index : best, 0)
}

export const SI_UNITS = ['s', 'Hz', 'V', 'A', 'W']

const PREFIXES: [number, string][] = [[1e9, 'G'], [1e6, 'M'], [1e3, 'k'], [1, ''], [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n'], [1e-12, 'p']]

export function formatSi(value: number, unit: string): string {
  if (!Number.isFinite(value)) return `${value}\u00a0${unit}`
  if (value === 0) return `0\u00a0${unit}`
  const [scale, prefix] = PREFIXES.find(([factor]) => Math.abs(value) >= factor) ?? PREFIXES[PREFIXES.length - 1]
  return `${Number((value / scale).toPrecision(4))}\u00a0${prefix}${unit}`
}

export function initialTraceNames(traces: ScopeTrace[], scenario?: string | number, ordered = false): string[] {
  if (ordered) return traces.slice(0, 8).map(trace => trace.name)
  if (traces.length <= 8) return traces.map(trace => trace.name)
  if (scenario) {
    const channel = scenario === 'lock' || scenario === 'light' ? scenario.toUpperCase() : 'DOOR'
    const names = ['3V3', 'MCU running', `${channel} GPIO`, `${channel} LED current`, `${channel} contact`]
    if (['startup', 'usb', 'both', 'sweep'].includes(String(scenario))) {
      names.splice(2, 3, 'BUCK_3V3', 'USB_3V3', 'BUCK selected', 'Load current demand')
    }
    return names.filter(name => traces.some(trace => trace.name === name))
  }
  const ranked = [...traces].sort((a, b) => Number(/3v3|gpio|contact/i.test(b.name)) - Number(/3v3|gpio|contact/i.test(a.name)))
  return ranked.slice(0, 8).map(trace => trace.name)
}

export function tracePoints(x: number[], values: number[], xRange: [number, number], yRange: [number, number]): string {
  const scale = (value: number, [min, max]: [number, number]) => max === min ? 0.5 : (value - min) / (max - min)
  return values.map((value, index) => `${scale(x[index], xRange) * 100},${100 - scale(value, yRange) * 100}`).join(' ')
}
