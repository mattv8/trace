import type { LabBench, LabBenchSource, LabDiagnostic, LabSettings, LabSimulationSpec } from './lab'
import { formatSi } from './labScope'

// What the form of the signal generator holds, and how it becomes the `gen_*` settings of a run.
// tracecad/sim/generator.py decides what a run accepts. This file refuses the same input earlier.

export type GeneratorWave = 'square' | 'sine' | 'pulse' | 'dc' | 'points'
export type GeneratorOutput = 'voltage' | 'current'
export type GeneratorNumber = 'gen_frequency_hz' | 'gen_period_s' | 'gen_low' | 'gen_high' | 'gen_amplitude' | 'gen_offset' | 'gen_level'
  | 'gen_rise_s' | 'gen_fall_s' | 'gen_delay_s' | 'gen_width_s' | 'gen_duty_pct' | 'gen_resistance_ohm'
type GeneratorField = GeneratorNumber | 'gen_wave' | 'gen_points' | 'gen_net' | 'gen_return'

export type Generator = {
  on: boolean
  wave: GeneratorWave
  output: GeneratorOutput
  target: string
  returnNet: string
  replaces: string
  numbers: Record<GeneratorNumber, string>
  points: string
  // Time fields count in 10^timeExponent seconds, and frequency in the inverse of 1000 of those: ns and MHz, µs and kHz, or ms and Hz.
  timeExponent: number
}

export type GeneratorTarget = { net: string; ref?: string; pad?: string }

export type GeneratorSource = { id: string; net: string; returnNet: string; value: number | null; resistanceOhm: number; holdsNet: boolean; canBeReplaced: boolean }

export type GeneratorBench = {
  id: string
  analysis: string
  durationS: number
  recordedS: number
  stepS: number
  ground: string
  sources: GeneratorSource[]
  targets: Map<string, GeneratorTarget>
}

export type GeneratorProblem = { field: GeneratorField; message: string; blocks: boolean }

type Quantity = 'frequency' | 'time' | 'level' | 'percent' | 'resistance'

export const WAVE_LABELS: Record<GeneratorWave, string> = { square: 'Square', sine: 'Sine', pulse: 'Pulse', dc: 'DC', points: 'Points' }
const WAVES = Object.keys(WAVE_LABELS) as GeneratorWave[]
const WAVE_NUMBERS: Record<GeneratorWave, GeneratorNumber[]> = {
  square: ['gen_frequency_hz', 'gen_low', 'gen_high', 'gen_rise_s', 'gen_fall_s', 'gen_duty_pct'],
  sine: ['gen_frequency_hz', 'gen_amplitude', 'gen_offset'],
  pulse: ['gen_period_s', 'gen_low', 'gen_high', 'gen_rise_s', 'gen_fall_s', 'gen_delay_s', 'gen_width_s'],
  dc: ['gen_level'],
  points: [],
}
const NUMBERS: Record<GeneratorNumber, { label: string; quantity: Quantity; initial?: string; above?: number }> = {
  gen_frequency_hz: { label: 'Frequency', quantity: 'frequency', initial: '10', above: 0 },
  gen_period_s: { label: 'Repeat every', quantity: 'time', above: 0 },
  gen_low: { label: 'Low', quantity: 'level' },
  gen_high: { label: 'High', quantity: 'level' },
  gen_amplitude: { label: 'Amplitude', quantity: 'level', above: 0 },
  gen_offset: { label: 'Offset', quantity: 'level' },
  gen_level: { label: 'Level', quantity: 'level' },
  gen_rise_s: { label: 'Rise', quantity: 'time', initial: '2', above: 0 },
  gen_fall_s: { label: 'Fall', quantity: 'time', initial: '2', above: 0 },
  gen_delay_s: { label: 'Delay', quantity: 'time', initial: '100' },
  gen_width_s: { label: 'Width', quantity: 'time', initial: '100', above: 0 },
  gen_duty_pct: { label: 'Duty', quantity: 'percent', initial: '50' },
  gen_resistance_ohm: { label: 'Source resistance', quantity: 'resistance', initial: '50', above: 0 },
}
const INITIAL_LEVELS: Record<GeneratorOutput, Partial<Generator['numbers']>> = {
  voltage: { gen_low: '0', gen_high: '3.3', gen_level: '3.3', gen_amplitude: '1', gen_offset: '0' },
  current: { gen_low: '0', gen_high: '0.1', gen_level: '0.1', gen_amplitude: '0.05', gen_offset: '0' },
}

const MAX_POINTS = 4096
/** Of a new generator, so that a first run does not take long. */
const MOST_INITIAL_PERIODS = 1000
const SAMPLES_PER_PERIOD = 100
const INITIAL_FREQUENCY = 10
const HOLDS_A_NET_OHM = 1000
const FIT_TOLERANCE = 1 + 1e-9
const PREVIEW_PERIODS = 3
const SINE_STEPS = 48
const EDGE_SHARE = 0.01
const SAVED_DIGITS = 12

const PREFIX_EXPONENTS: Record<string, number> = { f: -15, p: -12, n: -9, u: -6, µ: -6, μ: -6, m: -3, '': 0, k: 3, K: 3, M: 6, G: 9 }
const NUMBER = /^([+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+))(?:[eE]([+-]?\d+))?\s*(.*)$/
const THOUSANDS = /^[+-]?[1-9]\d{0,2},\d{3}$/

function si(value: number, unit: string): string {
  return formatSi(Number(value.toPrecision(4)), unit).replace('\u00a0', ' ')
}

/** The signal of a run in a few words, such as "sine 3.1 GHz". Empty without a generator. */
export function signalName(settings: LabSettings | null): string {
  const named = (word: string, key: GeneratorNumber, unit: string) => settings![key] === undefined ? word : `${word} ${formatSi(Number(settings![key]), unit)}`
  switch (settings?.gen_wave) {
    case undefined: case '': return ''
    case 'sine': case 'square': return named(settings.gen_wave, 'gen_frequency_hz', 'Hz')
    case 'pulse': return named('pulse', 'gen_width_s', 's')
    case 'dc': return named('DC', 'gen_level', settings.gen_output === 'current' ? 'A' : 'V')
    case 'points': return 'own points'
    default: return 'with generator'
  }
}

/** A typed number in SI units. Without a unit of its own it counts in 10^exponent; "1,000" could mean 1 or 1000 and is refused. */
export function parseQuantity(text: string, unit: string, exponent: number): number | null {
  const match = NUMBER.exec(text.trim())
  if (!match || THOUSANDS.test(match[1])) return null
  const [, digits, power = '0', suffix] = match
  const scale = suffix ? suffixExponent(suffix, unit) : exponent
  if (scale === null) return null
  const value = Number(`${digits.replace(',', '.')}e${Number(power) + scale}`)
  return Number.isFinite(value) ? value : null
}

function suffixExponent(suffix: string, unit: string): number | null {
  const prefix = suffix.endsWith(unit) ? suffix.slice(0, suffix.length - unit.length) : suffix
  if (unit === '%' && prefix !== '') return null
  return PREFIX_EXPONENTS[prefix] ?? null
}

function unitOf(generator: Pick<Generator, 'output' | 'timeExponent'>, quantity: Quantity): { symbol: string; prefix: string; exponent: number } {
  const step = (generator.timeExponent + 9) / 3
  if (quantity === 'frequency') return { symbol: 'Hz', prefix: ['M', 'k', ''][step], exponent: 6 - 3 * step }
  if (quantity === 'time') return { symbol: 's', prefix: ['n', 'µ', 'm'][step], exponent: generator.timeExponent }
  if (quantity === 'level') return { symbol: generator.output === 'current' ? 'A' : 'V', prefix: '', exponent: 0 }
  return { symbol: quantity === 'percent' ? '%' : 'Ω', prefix: '', exponent: 0 }
}

export function numberLabel(generator: Generator, key: GeneratorNumber): string {
  const { label, quantity } = NUMBERS[key]
  const { symbol, prefix } = unitOf(generator, quantity)
  return `${label}, ${prefix}${symbol}`
}

function numberOf(generator: Generator, key: GeneratorNumber): number | null {
  const { symbol, exponent } = unitOf(generator, NUMBERS[key].quantity)
  return parseQuantity(generator.numbers[key], symbol, exponent)
}

/** Every net, and every connected pad as "U1.7". A net wins over a pad of the same name. */
export function generatorTargets(components: { ref: string; pins?: Record<string, string> }[]): Map<string, GeneratorTarget> {
  const pads = components.flatMap(({ ref, pins }) => Object.entries(pins ?? {}).filter(([, net]) => net).map(([pad, net]) => ({ net, ref, pad })))
  const byName = new Intl.Collator('en', { numeric: true }).compare
  const nets = [...new Set(pads.map(pad => pad.net))].sort(byName)
  const targets = new Map<string, GeneratorTarget>(nets.map(net => [net, { net }]))
  for (const pad of pads.sort((a, b) => byName(`${a.ref}.${a.pad}`, `${b.ref}.${b.pad}`))) {
    const name = `${pad.ref}.${pad.pad}`
    if (!targets.has(name)) targets.set(name, pad)
  }
  return targets
}

/** What the form needs to know about a bench: the Lab's own summary, completed from the design's simulation spec. */
export function generatorBench(bench: LabBench, corner: string, spec: LabSimulationSpec | undefined, targets: Map<string, GeneratorTarget>): GeneratorBench {
  const declared = spec?.testbenches?.find(item => item.id === bench.id)
  const changes = declared?.corners?.find(item => item.id === corner)
  const ground = spec?.ground ?? 'GND'
  const durationS = bench.duration_s ?? 0
  const source = (item: LabBenchSource): GeneratorSource => {
    const full = declared?.sources?.find(candidate => candidate.id === item.id)
    const resistanceOhm = changes?.source_resistance_ohm?.[item.id] ?? item.resistance_ohm ?? 0
    return {
      id: item.id, net: item.net, returnNet: full?.return_net ?? ground, value: changes?.sources?.[item.id] ?? item.value, resistanceOhm,
      // The sweep of a dc bench needs its source.
      canBeReplaced: bench.analysis !== 'dc' || declared?.sweep?.source !== item.id,
      holdsNet: full?.kind !== 'current' && resistanceOhm <= HOLDS_A_NET_OHM,
    }
  }
  return {
    id: bench.id, analysis: bench.analysis ?? '', durationS, recordedS: durationS - (declared?.solver?.record_from_s ?? 0), stepS: bench.step_s ?? 0,
    ground, sources: (bench.sources ?? []).map(source), targets,
  }
}

export function availableWaves(analysis: string): GeneratorWave[] {
  if (analysis === 'tran') return WAVES
  return analysis === 'ac' ? ['sine'] : ['dc']
}

/** The numbers of the chosen wave. The sweep of an `ac` bench sets the frequency, around no offset. */
export function waveNumbers(wave: GeneratorWave, analysis: string): GeneratorNumber[] {
  return wave === 'sine' && analysis === 'ac' ? ['gen_amplitude'] : WAVE_NUMBERS[wave]
}

/** A switched-off generator whose units suit the length of the bench, so that its first values repeat only so often there. */
export function newGenerator(bench: GeneratorBench): Generator {
  const step = [0, 1].find(index => bench.analysis !== 'tran' || INITIAL_FREQUENCY * 10 ** (6 - 3 * index) * bench.recordedS <= MOST_INITIAL_PERIODS) ?? 2
  return {
    on: false, wave: availableWaves(bench.analysis)[0], output: 'voltage', target: '', returnNet: bench.ground, replaces: '',
    numbers: { ...Object.fromEntries(Object.entries(NUMBERS).map(([key, { initial = '' }]) => [key, initial])) as Generator['numbers'], ...INITIAL_LEVELS.voltage },
    points: '', timeExponent: 3 * step - 9,
  }
}

/** The generator with another output. A level in volts is no level in amperes, so the levels start again. */
export function withOutput(generator: Generator, output: GeneratorOutput): Generator {
  if (output === generator.output) return generator
  return { ...generator, output, replaces: '', numbers: { ...generator.numbers, ...INITIAL_LEVELS[output] } }
}

export function withTarget(generator: Generator, target: string): Generator {
  return { ...generator, target, replaces: '' }
}

type Points = { pairs: [number, number][]; error?: string }

function shortest(value: number): string {
  const [plain, exponential] = [String(value), value.toExponential()]
  return exponential.length < plain.length ? exponential : plain
}

function pointsText(pairs: Points['pairs']): string {
  return pairs.map(pair => pair.map(shortest).join(',')).join(';')
}

function parsePoints(generator: Generator): Points {
  const lines = generator.points.split(/\r?\n/).map((text, index) => ({ text: text.trim(), number: index + 1 })).filter(line => line.text)
  if (lines.length > MAX_POINTS) return { pairs: [], error: `At most ${MAX_POINTS} points.` }
  const pairs: [number, number][] = []
  for (const { text, number } of lines) {
    const parts = text.split(/[,;\t]/)
    const time = parseQuantity(parts[0], 's', 0)
    const value = parts.length === 2 ? parseQuantity(parts[1], unitOf(generator, 'level').symbol, 0) : null
    if (time === null || value === null) return { pairs, error: `Line ${number}: write a time and a value, separated by a comma.` }
    if (time < 0) return { pairs, error: `Line ${number}: time cannot be negative.` }
    if (pairs.length && time <= pairs[pairs.length - 1][0]) return { pairs, error: `Line ${number}: time must increase.` }
    pairs.push([time, value])
  }
  return pairs.length < 2 ? { pairs, error: 'Enter at least two points.' } : { pairs }
}

function activeReplacement(generator: Generator, bench: GeneratorBench): string {
  return bench.sources.some(source => source.id === generator.replaces && source.canBeReplaced) ? generator.replaces : ''
}

/** The bench sources that hold the target's net and that the generator does not stand in for. */
function holders(generator: Generator, bench: GeneratorBench): GeneratorSource[] {
  const net = bench.targets.get(generator.target.trim())?.net
  const back = generator.returnNet.trim() || bench.ground
  const replaced = activeReplacement(generator, bench)
  return bench.sources.filter(source => source.holdsNet && source.id !== replaced
    && (source.net === net || (source.net === back && source.returnNet === net)))
}

/** The bench source that a voltage generator would fight. */
export function conflictingSource(generator: Generator, bench: GeneratorBench): GeneratorSource | undefined {
  return generator.on && generator.output === 'voltage' ? holders(generator, bench)[0] : undefined
}

export function sourceText(source: GeneratorSource): string {
  const parts = [source.value === null ? '' : si(source.value, 'V'), source.resistanceOhm ? si(source.resistanceOhm, 'Ω') : '']
  const text = parts.filter(Boolean).join(', ')
  return text ? `${source.id} (${text})` : source.id
}

function targetProblems(generator: Generator, bench: GeneratorBench): GeneratorProblem[] {
  const name = generator.target.trim()
  const target = bench.targets.get(name)
  const back = generator.returnNet.trim() || bench.ground
  const problems: GeneratorProblem[] = []
  if (!name) problems.push({ field: 'gen_net', message: 'Choose a net or pad.', blocks: true })
  else if (!target) problems.push({ field: 'gen_net', message: `No net or pad "${name}" in this design.`, blocks: true })
  if (!isNet(bench.targets.get(back))) problems.push({ field: 'gen_return', message: `No net "${back}" in this design.`, blocks: true })
  else if (target?.net === back) problems.push({ field: 'gen_return', message: 'Connect to and Return are the same net.', blocks: true })
  return problems
}

function isNet(target: GeneratorTarget | undefined): boolean {
  return !!target && target.ref === undefined
}

function numberProblem(generator: Generator, key: GeneratorNumber): string | undefined {
  if (key === 'gen_period_s' && !generator.numbers[key].trim()) return undefined
  const value = numberOf(generator, key)
  const { above } = NUMBERS[key]
  if (value === null) return 'Enter a number.'
  if (key === 'gen_resistance_ohm' && value <= 0) return 'Must be greater than 0 Ω.'
  if (above !== undefined && value <= above) return `Must be greater than ${above}.`
  if (key === 'gen_duty_pct' && (value < 1 || value > 99)) return '1 to 99 %.'
  if (key === 'gen_delay_s' && value < 0) return 'Must be 0 or more.'
}

type Pulses = { low: number; high: number; delay: number; rise: number; width: number; fall: number; period: number | null }

/** The edges of a square or pulse whose single numbers are valid. The duty cycle counts from the middle of the edges. */
function pulses(generator: Generator): Pulses {
  const value = (key: GeneratorNumber) => numberOf(generator, key) ?? 0
  const levels = { low: value('gen_low'), high: value('gen_high'), rise: value('gen_rise_s'), fall: value('gen_fall_s') }
  if (generator.wave === 'pulse') return { ...levels, delay: value('gen_delay_s'), width: value('gen_width_s'), period: numberOf(generator, 'gen_period_s') }
  const period = 1 / value('gen_frequency_hz')
  return { ...levels, delay: 0, width: period * value('gen_duty_pct') / 100 - (levels.rise + levels.fall) / 2, period }
}

function edgeProblem(generator: Generator): GeneratorProblem | undefined {
  const { low, high, rise, width, fall, period } = pulses(generator)
  const problem = (field: GeneratorField, message: string) => ({ field, message, blocks: true })
  if (low === high) return problem('gen_high', 'High and Low are the same.')
  if (period === null) return undefined
  if (generator.wave === 'pulse') {
    return rise + width + fall > period * FIT_TOLERANCE ? problem('gen_period_s', 'Rise, width and fall do not fit in one period.') : undefined
  }
  const edges = rise + fall
  if (edges > period / 2 * FIT_TOLERANCE) return problem('gen_rise_s', `Rise and fall do not fit in half a period (${si(period / 2, 's')}).`)
  const on = width + edges / 2
  if (width <= 0) return problem('gen_rise_s', `Rise and fall do not fit in the ${si(on, 's')} the signal is high.`)
  if (width + edges > period * FIT_TOLERANCE) return problem('gen_rise_s', `Rise and fall do not fit in the ${si(period - on, 's')} the signal is low.`)
}

function periodOf(generator: Generator): number | null {
  if (generator.wave === 'pulse') return numberOf(generator, 'gen_period_s')
  const frequency = numberOf(generator, 'gen_frequency_hz')
  return (generator.wave === 'square' || generator.wave === 'sine') && frequency ? 1 / frequency : null
}

function timingProblems(generator: Generator, bench: GeneratorBench): GeneratorProblem[] {
  const problems: GeneratorProblem[] = []
  const period = periodOf(generator)
  const field = generator.wave === 'pulse' ? 'gen_period_s' : 'gen_frequency_hz'
  const starts = generator.wave === 'points' ? parsePoints(generator).pairs[0][0] : generator.wave === 'pulse' ? numberOf(generator, 'gen_delay_s') ?? 0 : 0
  const startsTooLate = generator.wave === 'points' ? starts > bench.durationS : starts >= bench.durationS
  if (startsTooLate) {
    problems.push({ field: generator.wave === 'points' ? 'gen_points' : 'gen_delay_s', message: `This bench runs ${si(bench.durationS, 's')}. The signal starts later.`, blocks: true })
  }
  if (period !== null && period > bench.durationS) {
    problems.push({ field, message: `This bench runs ${si(bench.durationS, 's')}. One period takes ${si(period, 's')}.`, blocks: false })
  }
  return [...problems, ...edgeWarnings(generator, bench, period)]
}

function edgeWarnings(generator: Generator, bench: GeneratorBench, period: number | null): GeneratorProblem[] {
  if (generator.wave !== 'square' && generator.wave !== 'pulse') return []
  // The server takes shorter steps than the bench when a period needs them.
  const step = Math.min(bench.stepS, (period ?? Infinity) / SAMPLES_PER_PERIOD)
  const owner = step * FIT_TOLERANCE >= bench.stepS ? 'bench' : 'run'
  const { prefix, exponent } = unitOf(generator, 'time')
  return (['gen_rise_s', 'gen_fall_s'] as const).flatMap(key => {
    const edge = numberOf(generator, key) ?? 0
    if (edge * FIT_TOLERANCE >= step) return []
    const typed = Number((edge / 10 ** exponent).toPrecision(4))
    return [{ field: key, message: `${NUMBERS[key].label} ${typed} ${prefix}s is shorter than this ${owner}'s ${si(step, 's')} step.`, blocks: false }]
  })
}

function waveProblems(generator: Generator, bench: GeneratorBench): GeneratorProblem[] {
  const { wave } = generator
  if (bench.analysis === 'digital') return [{ field: 'gen_wave', message: 'A digital bench has no voltages. Choose another testbench.', blocks: true }]
  if (!availableWaves(bench.analysis).includes(wave)) {
    return [{ field: 'gen_wave', message: `This ${bench.analysis} bench cannot run this waveform. Choose ${WAVE_LABELS[availableWaves(bench.analysis)[0]]}.`, blocks: true }]
  }
  if (wave === 'points') {
    const { error } = parsePoints(generator)
    if (error) return [{ field: 'gen_points', message: error, blocks: true }]
  }
  const invalid = waveNumbers(wave, bench.analysis).flatMap(key => {
    const message = numberProblem(generator, key)
    return message ? [{ field: key, message, blocks: true }] : []
  })
  if (invalid.length) return invalid
  const edges = wave === 'square' || wave === 'pulse' ? edgeProblem(generator) : undefined
  if (edges) return [edges]
  return bench.analysis === 'tran' ? timingProblems(generator, bench) : []
}

/** What the form says beside its fields. A conflict with a bench source has its own box: see conflictingSource. */
export function generatorProblems(generator: Generator, bench: GeneratorBench): GeneratorProblem[] {
  if (!generator.on) return []
  const resistance = generator.output === 'voltage' ? numberProblem(generator, 'gen_resistance_ohm') : undefined
  return [
    ...waveProblems(generator, bench),
    ...(resistance ? [{ field: 'gen_resistance_ohm' as const, message: resistance, blocks: true }] : []),
    ...targetProblems(generator, bench),
  ]
}

export function canRunWith(generator: Generator, bench: GeneratorBench): boolean {
  return !generatorProblems(generator, bench).some(problem => problem.blocks) && !conflictingSource(generator, bench)
}

/** The settings of a run with a generator that has no blocking problem. */
export function generatorSettings(generator: Generator, bench: GeneratorBench): LabSettings {
  if (!generator.on) return {}
  const target = bench.targets.get(generator.target.trim())
  const back = generator.returnNet.trim()
  const replaces = activeReplacement(generator, bench)
  const keys = [...waveNumbers(generator.wave, bench.analysis), ...(generator.output === 'voltage' ? ['gen_resistance_ohm' as const] : [])]
  const numbers = keys.flatMap(key => {
    const value = numberOf(generator, key)
    return value === null ? [] : [[key, value]]
  })
  return {
    gen_wave: generator.wave,
    gen_output: generator.output,
    ...(target?.ref !== undefined && target.pad !== undefined ? { gen_ref: target.ref, gen_pad: target.pad } : target ? { gen_net: target.net } : {}),
    ...(back && back !== bench.ground ? { gen_return: back } : {}),
    ...(replaces ? { gen_replaces: replaces } : {}),
    ...Object.fromEntries(numbers),
    ...(generator.wave === 'points' ? { gen_points: pointsText(parsePoints(generator).pairs) } : {}),
  }
}

/** Whether the form has a field for everything these settings say. Only a pulse has a delay here. */
export function fitsForm(settings: LabSettings): boolean {
  return !settings.gen_delay_s || settings.gen_wave === 'pulse'
}

/** What the server fills in for a run that leaves out its edges or its delay. */
function serverDefaults(settings: LabSettings): LabSettings {
  const duty = Number(settings.gen_duty_pct ?? 50) / 100
  const shorterPart = settings.gen_wave === 'square' ? Math.min(duty, 1 - duty) / Number(settings.gen_frequency_hz) : Number(settings.gen_width_s)
  const edge = EDGE_SHARE * shorterPart
  return { gen_delay_s: 0, ...(Number.isFinite(edge) ? { gen_rise_s: edge, gen_fall_s: edge } : {}) }
}

/** The form for the settings of an earlier run, on a bench of today. */
export function generatorFromSettings(sent: LabSettings, bench: GeneratorBench): Generator {
  const settings = { ...serverDefaults(sent), ...sent }
  const output = settings.gen_output === 'current' ? 'current' : 'voltage'
  const generator = withOutput(newGenerator(bench), output)
  const typed = Object.entries(NUMBERS).flatMap(([key, { quantity }]) => {
    if (settings[key] === undefined) return []
    const { exponent } = unitOf(generator, quantity)
    return [[key, String(Number((Number(settings[key]) / 10 ** exponent).toPrecision(SAVED_DIGITS)))]]
  })
  return {
    ...generator, on: true,
    wave: WAVES.find(wave => wave === settings.gen_wave) ?? generator.wave,
    target: settings.gen_ref !== undefined ? `${settings.gen_ref}.${settings.gen_pad}` : String(settings.gen_net ?? ''),
    returnNet: String(settings.gen_return ?? bench.ground),
    replaces: String(settings.gen_replaces ?? ''),
    numbers: { ...generator.numbers, ...Object.fromEntries(typed) },
    points: String(settings.gen_points ?? '').split(';').map(pair => pair.replace(',', ', ')).join('\n'),
  }
}

function range(values: number[], unit: string): string {
  const [low, high] = [values[0], values[values.length - 1]]
  const largest = Math.max(Math.abs(low), Math.abs(high))
  const [, prefix] = si(largest, '').split(' ')
  const scale = 10 ** (PREFIX_EXPONENTS[prefix] ?? 0)
  const number = (value: number) => String(Number((value / scale).toPrecision(4)))
  return `${number(low)} to ${number(high)} ${prefix}${unit}`
}

/** The signal in words, as the run's report will name it, or nothing while its shape has errors. */
export function describeGenerator(generator: Generator, bench: GeneratorBench): string {
  if (waveProblems(generator, bench).some(problem => problem.blocks)) return ''
  const target = bench.targets.get(generator.target.trim())
  const resistance = numberOf(generator, 'gen_resistance_ohm')
  const series = generator.output === 'voltage' && resistance && resistance > 0 ? `, ${si(resistance, 'Ω')}` : ''
  const place = target?.ref !== undefined ? `${target.net} at ${target.ref}.${target.pad}` : target?.net
  return `${waveText(generator, bench)}${series}${place ? ` into ${place}` : ''}`
}

function waveText(generator: Generator, bench: GeneratorBench): string {
  const { symbol: unit } = unitOf(generator, 'level')
  const value = (key: GeneratorNumber) => numberOf(generator, key) ?? 0
  if (generator.wave === 'dc') return `${si(value('gen_level'), unit)} DC`
  if (generator.wave === 'points') {
    const values = parsePoints(generator).pairs.map(([, level]) => level).sort((a, b) => a - b)
    return `${values.length} points, ${range(values, unit)}`
  }
  if (generator.wave === 'sine') {
    const amplitude = `${si(value('gen_amplitude'), unit)} amplitude`
    if (bench.analysis === 'ac') return `Swept sine, ${amplitude}`
    const offset = value('gen_offset')
    return `${si(value('gen_frequency_hz'), 'Hz')} sine, ${amplitude}${offset ? ` around ${si(offset, unit)}` : ''}`
  }
  const levels = range([value('gen_low'), value('gen_high')], unit)
  if (generator.wave === 'square') {
    const duty = value('gen_duty_pct')
    return `${si(value('gen_frequency_hz'), 'Hz')} square, ${levels}${duty === 50 ? '' : `, ${duty} % duty`}`
  }
  const period = numberOf(generator, 'gen_period_s')
  return `${si(value('gen_width_s'), 's')} pulse${period ? ` every ${si(period, 's')}` : ''}, ${levels}`
}

/** What a run with this generator does with the bench source on the same net. */
export function sourceNote(generator: Generator, bench: GeneratorBench): string {
  const replaced = activeReplacement(generator, bench)
  if (replaced) return `Replaces the source ${replaced} in this run.`
  const [source] = generator.output === 'current' ? holders(generator, bench) : []
  return source ? `The source ${source.id} stays connected.` : ''
}

/** Corners of the preview line, in seconds and volts or amperes: three periods, or all of a signal that does not repeat. */
export function previewLine(generator: Generator, bench: GeneratorBench): [number, number][] {
  if (waveProblems(generator, bench).some(problem => problem.blocks)) return []
  if (generator.wave === 'dc') {
    const level = numberOf(generator, 'gen_level') ?? 0
    return [[0, level], [1, level]]
  }
  if (generator.wave === 'points') {
    const { pairs } = parsePoints(generator)
    return pairs[0][0] > 0 ? [[0, pairs[0][1]], ...pairs] : pairs
  }
  return generator.wave === 'sine' ? sineLine(generator, bench) : pulseLine(pulses(generator))
}

function sineLine(generator: Generator, bench: GeneratorBench): [number, number][] {
  const swept = bench.analysis === 'ac'
  const period = swept ? 1 : periodOf(generator) ?? 1
  const offset = swept ? 0 : numberOf(generator, 'gen_offset') ?? 0
  const amplitude = numberOf(generator, 'gen_amplitude') ?? 0
  return Array.from({ length: PREVIEW_PERIODS * SINE_STEPS + 1 }, (_, index) =>
    [index / SINE_STEPS * period, offset + amplitude * Math.sin(2 * Math.PI * index / SINE_STEPS)])
}

function pulseLine({ low, high, delay, rise, width, fall, period }: Pulses): [number, number][] {
  const once = rise + width + fall
  const starts = period === null ? [delay] : Array.from({ length: PREVIEW_PERIODS }, (_, index) => delay + index * period)
  const end = period === null ? delay + once + Math.max(delay, once) / 2 : delay + PREVIEW_PERIODS * period
  const corners = starts.flatMap((start): [number, number][] =>
    [[start, low], [start + rise, high], [start + rise + width, high], [start + once, low]])
  return [[0, low], ...corners, [end, low]]
}

/** Why the server refused a run because of its generator. */
export function generatorRefusal(diagnostics: LabDiagnostic[] | undefined): LabDiagnostic | undefined {
  return diagnostics?.find(item => ['GENERATOR_CONFLICT', 'GENERATOR_TARGET', 'GENERATOR_SHAPE'].includes(item.code))
}

export function refusalText({ code, message }: LabDiagnostic): string {
  const text = message.replace(`${code}: `, '')
  return `${text.charAt(0).toUpperCase()}${text.slice(1)}${/[.!?]$/.test(text) ? '' : '.'}`
}
