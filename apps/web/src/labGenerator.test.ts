import { describe, expect, it, test } from 'vitest'
import type { LabBench, LabSimulationSpec } from './lab'
import {
  availableWaves, canRunWith, conflictingSource, describeGenerator, fitsForm, generatorBench, generatorFromSettings, generatorProblems,
  generatorRefusal, generatorSettings, generatorTargets, newGenerator, numberLabel, parseQuantity, previewLine, refusalText, sourceNote,
  sourceText, waveNumbers, withOutput, withTarget,
} from './labGenerator'
import type { Generator, GeneratorBench, GeneratorOutput, GeneratorWave } from './labGenerator'

// The parts and the load-step bench of examples/interconnect/plane-feed, and a second net CLK.
const targets = generatorTargets([
  { ref: 'J1', pins: { 1: 'V5', 2: 'GND' } }, { ref: 'J2', pins: { 1: 'V5', 2: 'GND' } },
  { ref: 'U1', pins: { 7: 'CLK', 10: 'GND', 8: '' } },
])
const loadStep: LabBench = {
  id: 'load-step', corners: ['nominal'], analysis: 'tran', duration_s: 4e-6, step_s: 1e-9,
  sources: [{ id: 'supply', net: 'V5', value: 5, resistance_ohm: 0.02 }],
}
const bench = generatorBench(loadStep, 'nominal', { ground: 'GND' }, targets)
const benchOf = (change: Partial<LabBench>, spec: LabSimulationSpec = { ground: 'GND' }) => generatorBench({ ...loadStep, ...change }, 'nominal', spec, targets)

type Change = Partial<Omit<Generator, 'numbers'>> & { numbers?: Partial<Generator['numbers']> }
const generator = ({ numbers, output, ...change }: Change = {}, on: GeneratorBench = bench): Generator => {
  const base = withOutput(newGenerator(on), output ?? 'voltage')
  return { ...base, on: true, target: 'CLK', ...change, numbers: { ...base.numbers, ...numbers } }
}
const problems = (change: Change, on = bench) => generatorProblems(generator(change, on), on)
const settings = (change: Change, on = bench) => generatorSettings(generator(change, on), on)

describe('typed numbers', () => {
  test.each<[string, string, number, number | null]>([
    ['10', 'Hz', 6, 1e7], ['2', 's', -9, 2e-9], ['2.3', 's', -9, 2.3e-9], ['-0.5', 'V', 0, -0.5], ['.5', 'V', 0, 0.5], ['1e3', 's', -9, 1e-6],
    ['3,3', 'V', 0, 3.3], ['100 kHz', 'Hz', 6, 1e5], ['100k', 'Hz', 6, 1e5], ['5 µs', 's', -9, 5e-6], ['5 m', 's', -9, 5e-3], ['2 s', 's', -9, 2],
    ['20 mΩ', 'Ω', 0, 0.02], ['50 %', '%', 0, 50],
    ['', 'V', 0, null], ['abc', 'V', 0, null], ['1.2.3', 'V', 0, null], ['5 V', 's', -9, null], ['10 mhz', 'Hz', 6, null], ['1e999', 'V', 0, null], ['5 m%', '%', 0, null],
    ['1,000', 'V', 0, null], ['0,125', 'V', 0, 0.125],
  ])('reads %j in %s', (text, unit, exponent, value) => expect(parseQuantity(text, unit, exponent)).toBe(value))
})

describe('targets', () => {
  it('offers nets before pads, in natural order, without unconnected pads', () => {
    expect([...targets.keys()]).toEqual(['CLK', 'GND', 'V5', 'J1.1', 'J1.2', 'J2.1', 'J2.2', 'U1.7', 'U1.10'])
    expect(settings({ target: 'U1.7' })).toMatchObject({ gen_ref: 'U1', gen_pad: '7' })
    expect(settings({ target: 'U1.7' })).not.toHaveProperty('gen_net')
    expect(settings({ target: ' CLK ' })).toMatchObject({ gen_net: 'CLK' })
  })
})

describe('settings', () => {
  it('sends nothing while the generator is off', () => {
    const off = newGenerator(bench)
    expect(off.on).toBe(false)
    expect(generatorSettings(off, bench)).toEqual({})
    expect(generatorProblems(off, bench)).toEqual([])
    expect(canRunWith({ ...off, target: 'V5' }, bench)).toBe(true)
  })
  test.each<[GeneratorWave, Change, object]>([
    ['square', {}, { gen_frequency_hz: 1e7, gen_low: 0, gen_high: 3.3, gen_rise_s: 2e-9, gen_fall_s: 2e-9, gen_duty_pct: 50 }],
    ['sine', {}, { gen_frequency_hz: 1e7, gen_amplitude: 1, gen_offset: 0 }],
    ['pulse', {}, { gen_low: 0, gen_high: 3.3, gen_rise_s: 2e-9, gen_fall_s: 2e-9, gen_delay_s: 1e-7, gen_width_s: 1e-7 }],
    ['pulse', { numbers: { gen_period_s: '1000' } }, { gen_low: 0, gen_high: 3.3, gen_rise_s: 2e-9, gen_fall_s: 2e-9, gen_delay_s: 1e-7, gen_width_s: 1e-7, gen_period_s: 1e-6 }],
    ['dc', {}, { gen_level: 3.3 }],
    ['points', { points: '0, 0\n\n100n, 3.3\n1u\t0' }, { gen_points: '0,0;1e-7,3.3;1e-6,0' }],
  ])('sends the keys and defaults of a %s', (wave, change, keys) => {
    expect(settings({ wave, ...change })).toEqual({ gen_wave: wave, gen_output: 'voltage', gen_net: 'CLK', gen_resistance_ohm: 50, ...keys })
  })
  it('sends amperes and no resistance for a current', () => {
    expect(settings({ output: 'current' })).toMatchObject({ gen_output: 'current', gen_low: 0, gen_high: 0.1 })
    expect(settings({ output: 'current' })).not.toHaveProperty('gen_resistance_ohm')
    expect(settings({ output: 'current', wave: 'dc' })).toMatchObject({ gen_level: 0.1 })
    expect(settings({ output: 'current', wave: 'sine' })).toMatchObject({ gen_amplitude: 0.05 })
  })
  it('names a return only when it is not ground, and a replaced source only when the bench has it', () => {
    expect(settings({ returnNet: 'GND' })).not.toHaveProperty('gen_return')
    expect(settings({ returnNet: 'V5' })).toMatchObject({ gen_return: 'V5' })
    expect(settings({ replaces: 'supply' })).toMatchObject({ gen_replaces: 'supply' })
    expect(settings({ replaces: 'gone' })).not.toHaveProperty('gen_replaces')
  })
  it('asks an ac bench for its amplitude only', () => {
    const ac = benchOf({ analysis: 'ac', duration_s: null, step_s: null })
    expect(waveNumbers('sine', 'ac')).toEqual(['gen_amplitude'])
    expect(settings({}, ac)).toEqual({ gen_wave: 'sine', gen_output: 'voltage', gen_net: 'CLK', gen_resistance_ohm: 50, gen_amplitude: 1 })
    expect(problems({}, ac)).toEqual([])
  })
  test.each<[GeneratorWave, GeneratorOutput]>((['square', 'sine', 'pulse', 'dc', 'points'] as const).flatMap(wave => [[wave, 'voltage'], [wave, 'current']]))(
    'brings a %s of %s back into the form unchanged', (wave, output) => {
      const sent = settings({ wave, output, target: 'U1.7', points: '0, 0\n1.5u, 2', returnNet: 'V5', numbers: { gen_frequency_hz: '13.560123', gen_low: '-0.123456' } })
      const restored = generatorFromSettings({ bench: 'load-step', corner: 'nominal', ...sent }, bench)
      expect(restored.on).toBe(true)
      expect(generatorSettings(restored, bench)).toEqual(sent)
    })
  it('fills in what the server assumes for keys a run left out', () => {
    const square = generatorFromSettings({ gen_wave: 'square', gen_net: 'CLK', gen_high: 1, gen_frequency_hz: 1e6, gen_duty_pct: 20 }, bench)
    expect(generatorSettings(square, bench)).toMatchObject({ gen_low: 0, gen_rise_s: 2e-9, gen_fall_s: 2e-9, gen_resistance_ohm: 50 })
    const pulse = generatorFromSettings({ gen_wave: 'pulse', gen_net: 'CLK', gen_high: 1, gen_width_s: 5e-7 }, bench)
    expect(generatorSettings(pulse, bench)).toMatchObject({ gen_delay_s: 0, gen_rise_s: 5e-9 })
    expect(fitsForm({ gen_wave: 'sine', gen_delay_s: 1e-6 })).toBe(false)
    expect(fitsForm({ gen_wave: 'pulse', gen_delay_s: 1e-6 })).toBe(true)
  })
})

describe('units that suit the bench', () => {
  test.each([[4e-6, 'Frequency, MHz', 'Rise, ns', 1e7], [60e-6, 'Frequency, MHz', 'Rise, ns', 1e7], [50e-3, 'Frequency, kHz', 'Rise, µs', 1e4], [2, 'Frequency, Hz', 'Rise, ms', 10]])(
    'starts a bench of %s s with values it can run', (duration, frequency, rise, hertz) => {
      const long = benchOf({ duration_s: duration, step_s: duration / 1000 })
      expect(numberLabel(newGenerator(long), 'gen_frequency_hz')).toBe(frequency)
      expect(numberLabel(newGenerator(long), 'gen_rise_s')).toBe(rise)
      expect(settings({}, long)).toMatchObject({ gen_frequency_hz: hertz })
      expect(problems({}, long).filter(problem => problem.blocks)).toEqual([])
    })
  it('labels levels by the output', () => {
    expect(numberLabel(generator(), 'gen_low')).toBe('Low, V')
    expect(numberLabel(generator({ output: 'current' }), 'gen_low')).toBe('Low, A')
    expect(numberLabel(generator(), 'gen_resistance_ohm')).toBe('Source resistance, Ω')
  })
})

describe('messages', () => {
  const lines = (count: number) => Array.from({ length: count }, (_, index) => `${index}p, 0`).join('\n')
  test.each<[string, Change, string, string]>([
    ['no target', { target: ' ' }, 'gen_net', 'Choose a net or pad.'],
    ['unknown target', { target: 'CLK2' }, 'gen_net', 'No net or pad "CLK2" in this design.'],
    ['an unconnected pad', { target: 'U1.8' }, 'gen_net', 'No net or pad "U1.8" in this design.'],
    ['target equals return', { target: 'J1.2' }, 'gen_return', 'Connect to and Return are the same net.'],
    ['unknown return', { returnNet: 'AGND' }, 'gen_return', 'No net "AGND" in this design.'],
    ['a pad as return', { returnNet: 'J1.2' }, 'gen_return', 'No net "J1.2" in this design.'],
    ['not a number', { numbers: { gen_low: 'x' } }, 'gen_low', 'Enter a number.'],
    ['an empty number', { numbers: { gen_high: '' } }, 'gen_high', 'Enter a number.'],
    ['frequency', { numbers: { gen_frequency_hz: '0' } }, 'gen_frequency_hz', 'Must be greater than 0.'],
    ['width', { wave: 'pulse', numbers: { gen_width_s: '0' } }, 'gen_width_s', 'Must be greater than 0.'],
    ['period', { wave: 'pulse', numbers: { gen_period_s: '-1' } }, 'gen_period_s', 'Must be greater than 0.'],
    ['rise', { numbers: { gen_rise_s: '0' } }, 'gen_rise_s', 'Must be greater than 0.'],
    ['amplitude', { wave: 'sine', numbers: { gen_amplitude: '0' } }, 'gen_amplitude', 'Must be greater than 0.'],
    ['duty 0', { numbers: { gen_duty_pct: '0' } }, 'gen_duty_pct', '1 to 99 %.'],
    ['duty 99.5', { numbers: { gen_duty_pct: '99.5' } }, 'gen_duty_pct', '1 to 99 %.'],
    ['resistance', { numbers: { gen_resistance_ohm: '0' } }, 'gen_resistance_ohm', 'Must be greater than 0 Ω.'],
    ['equal levels', { numbers: { gen_low: '3.3' } }, 'gen_high', 'High and Low are the same.'],
    ['long edges', { numbers: { gen_rise_s: '30', gen_fall_s: '30' } }, 'gen_rise_s', 'Rise and fall do not fit in half a period (50 ns).'],
    ['a short high part', { numbers: { gen_duty_pct: '2' } }, 'gen_rise_s', 'Rise and fall do not fit in the 2 ns the signal is high.'],
    ['a short low part', { numbers: { gen_duty_pct: '99' } }, 'gen_rise_s', 'Rise and fall do not fit in the 1 ns the signal is low.'],
    ['a long pulse', { wave: 'pulse', numbers: { gen_period_s: '103' } }, 'gen_period_s', 'Rise, width and fall do not fit in one period.'],
    ['a negative delay', { wave: 'pulse', numbers: { gen_delay_s: '-1' } }, 'gen_delay_s', 'Must be 0 or more.'],
    ['a late delay', { wave: 'pulse', numbers: { gen_delay_s: '4000' } }, 'gen_delay_s', 'This bench runs 4 µs. The signal starts later.'],
    ['a bad line', { wave: 'points', points: '0, 0\n1n, 1\nx' }, 'gen_points', 'Line 3: write a time and a value, separated by a comma.'],
    ['three values', { wave: 'points', points: '0, 0, 1' }, 'gen_points', 'Line 1: write a time and a value, separated by a comma.'],
    ['line order', { wave: 'points', points: '0, 0\n2n, 1\n2n, 2' }, 'gen_points', 'Line 3: time must increase.'],
    ['a negative time', { wave: 'points', points: '-1n, 0\n1n, 1' }, 'gen_points', 'Line 1: time cannot be negative.'],
    ['one point', { wave: 'points', points: '0, 0' }, 'gen_points', 'Enter at least two points.'],
    ['4097 points', { wave: 'points', points: lines(4097) }, 'gen_points', 'At most 4096 points.'],
    ['late points', { wave: 'points', points: '5u, 0\n6u, 1' }, 'gen_points', 'This bench runs 4 µs. The signal starts later.'],
    ['a frequency beyond the samples', { numbers: { gen_frequency_hz: '300', gen_rise_s: '0.1', gen_fall_s: '0.1' } }, 'gen_frequency_hz', 'This bench records 4 µs, enough samples for up to 250 MHz.'],
    ['a period beyond the samples', { wave: 'pulse', numbers: { gen_period_s: '3', gen_width_s: '1', gen_rise_s: '1', gen_fall_s: '1' } }, 'gen_period_s', 'This bench records 4 µs, enough samples for a period of 4 ns or more.'],
  ])('%s is an error', (_name, change, field, message) => {
    expect(problems(change)).toEqual([{ field, message, blocks: true }])
    expect(canRunWith(generator(change), bench)).toBe(false)
  })
  test.each<[string, Change, string, string]>([
    ['a fast rise', { numbers: { gen_rise_s: '0.2' } }, 'gen_rise_s', "Rise 0.2 ns is shorter than this bench's 1 ns step."],
    ['a fast fall', { wave: 'pulse', numbers: { gen_fall_s: '0.5' } }, 'gen_fall_s', "Fall 0.5 ns is shorter than this bench's 1 ns step."],
    ['a rise below the finer step of the run', { numbers: { gen_frequency_hz: '100', gen_rise_s: '0.05' } }, 'gen_rise_s', "Rise 0.05 ns is shorter than this run's 100 ps step."],
    ['a slow square', { numbers: { gen_frequency_hz: '0.1' } }, 'gen_frequency_hz', 'This bench runs 4 µs. One period takes 10 µs.'],
    ['a slow sine', { wave: 'sine', numbers: { gen_frequency_hz: '0.1' } }, 'gen_frequency_hz', 'This bench runs 4 µs. One period takes 10 µs.'],
    ['a slow pulse', { wave: 'pulse', numbers: { gen_period_s: '10000' } }, 'gen_period_s', 'This bench runs 4 µs. One period takes 10 µs.'],
  ])('%s is a warning', (_name, change, field, message) => {
    const slowFall = change.numbers?.gen_frequency_hz === '100' ? { ...change, numbers: { ...change.numbers, gen_fall_s: '1' } } : change
    expect(problems(slowFall)).toEqual([{ field, message, blocks: false }])
    expect(canRunWith(generator(slowFall), bench)).toBe(true)
  })
  it('accepts the limits', () => {
    expect(problems({ wave: 'points', points: lines(4096) })).toEqual([])
    expect(problems({ numbers: { gen_rise_s: '25', gen_fall_s: '25' } })).toEqual([])
    expect(problems({ wave: 'pulse', numbers: { gen_period_s: '104' } })).toEqual([])
    expect(problems({ numbers: { gen_frequency_hz: '250', gen_rise_s: '1', gen_fall_s: '1' } }).filter(problem => problem.blocks)).toEqual([])
  })
  it('offers only what the analysis can show', () => {
    expect(availableWaves('op')).toEqual(['dc'])
    expect(availableWaves('ac')).toEqual(['sine'])
    expect(problems({ wave: 'square' }, benchOf({ analysis: 'op' }))).toEqual([
      { field: 'gen_wave', message: 'This op bench cannot run this waveform. Choose DC.', blocks: true }])
    expect(problems({}, benchOf({ analysis: 'digital' }))).toEqual([
      { field: 'gen_wave', message: 'A digital bench has no voltages. Choose another testbench.', blocks: true }])
  })
  it('counts recorded samples only', () => {
    const late = benchOf({}, { ground: 'GND', testbenches: [{ id: 'load-step', solver: { record_from_s: 3e-6 } }] })
    expect(problems({ numbers: { gen_frequency_hz: '900', gen_rise_s: '0.1', gen_fall_s: '0.1' } }, late).filter(problem => problem.blocks)).toEqual([])
  })
})

describe('a driven net', () => {
  it('finds the source that holds the net or pad, for a voltage only', () => {
    const source = conflictingSource(generator({ target: 'J2.1' }), bench)
    expect(source && sourceText(source)).toBe('supply (5 V, 20 mΩ)')
    expect(canRunWith(generator({ target: 'V5' }), bench)).toBe(false)
    expect(conflictingSource(generator({ target: 'CLK' }), bench)).toBeUndefined()
    expect(conflictingSource(generator({ target: 'V5', output: 'current' }), bench)).toBeUndefined()
  })
  it('runs in place of the source, until the target changes', () => {
    const replaced = generator({ target: 'V5', replaces: 'supply' })
    expect(canRunWith(replaced, bench)).toBe(true)
    expect(sourceNote(replaced, bench)).toBe('Replaces the source supply in this run.')
    expect(withTarget(replaced, 'CLK').replaces).toBe('')
    expect(withOutput(replaced, 'current').replaces).toBe('')
    expect(sourceNote(withOutput(replaced, 'current'), bench)).toBe('The source supply stays connected.')
  })
  it('judges a source as the server does', () => {
    const declared = (source: object, corner = {}): GeneratorBench => benchOf({}, {
      ground: 'GND', testbenches: [{ id: 'load-step', sources: [{ id: 'supply', kind: 'dc', ...source }], corners: [{ id: 'nominal', ...corner }] }] })
    const onV5 = generator({ target: 'V5' })
    expect(conflictingSource(onV5, declared({}))?.id).toBe('supply')
    expect(conflictingSource(onV5, declared({ kind: 'current' }))).toBeUndefined()
    expect(conflictingSource(onV5, declared({}, { source_resistance_ohm: { supply: 1000 } }))?.id).toBe('supply')
    expect(conflictingSource(onV5, declared({}, { source_resistance_ohm: { supply: 1001 } }))).toBeUndefined()
    expect(sourceText(conflictingSource(onV5, declared({}, { sources: { supply: 4.5 } }))!)).toBe('supply (4.5 V, 20 mΩ)')
    expect(conflictingSource({ ...generator({ target: 'CLK' }), returnNet: 'V5' }, declared({ return_net: 'CLK' }))?.id).toBe('supply')
  })
  it('never replaces the source that a dc bench sweeps', () => {
    const swept = benchOf({ analysis: 'dc' }, { ground: 'GND', testbenches: [{ id: 'load-step', sweep: { source: 'supply' } }] })
    const replaced = generator({ wave: 'dc', target: 'V5', replaces: 'supply' }, swept)
    expect(conflictingSource(replaced, swept)?.canBeReplaced).toBe(false)
    expect(canRunWith(replaced, swept)).toBe(false)
    expect(generatorSettings(replaced, swept)).not.toHaveProperty('gen_replaces')
    const other = benchOf({ analysis: 'dc' }, { ground: 'GND', testbenches: [{ id: 'load-step', sweep: { source: 'bias' } }] })
    expect(canRunWith(replaced, other)).toBe(true)
  })
  it('reads the refusal of the server', () => {
    const conflict = { code: 'GENERATOR_CONFLICT', message: 'GENERATOR_CONFLICT: source supply already drives V5', source: 'supply' }
    expect(generatorRefusal([{ code: 'UNVERIFIED', message: '' }, conflict])).toBe(conflict)
    expect(generatorRefusal([{ code: 'GENERATOR_UNMODELED_DRIVER', message: '' }])).toBeUndefined()
    expect(refusalText({ code: 'GENERATOR_SHAPE', message: 'GENERATOR_SHAPE: high is missing' })).toBe('High is missing.')
  })
})

describe('the signal in words and as a line', () => {
  test.each<[Change, string]>([
    [{ target: 'J2.1' }, '10 MHz square, 0 to 3.3 V, 50 Ω into V5 at J2.1'],
    [{ numbers: { gen_duty_pct: '25' } }, '10 MHz square, 0 to 3.3 V, 25 % duty, 50 Ω into CLK'],
    [{ output: 'current', numbers: { gen_low: '0.05' } }, '10 MHz square, 50 to 100 mA into CLK'],
    [{ wave: 'sine', numbers: { gen_offset: '0.5' } }, '10 MHz sine, 1 V amplitude around 500 mV, 50 Ω into CLK'],
    [{ wave: 'pulse', target: '' }, '100 ns pulse, 0 to 3.3 V, 50 Ω'],
    [{ wave: 'pulse', numbers: { gen_period_s: '1000', gen_low: '-3.3' } }, '100 ns pulse every 1 µs, -3.3 to 3.3 V, 50 Ω into CLK'],
    [{ wave: 'dc' }, '3.3 V DC, 50 Ω into CLK'],
    [{ wave: 'points', points: '0, 1\n1n, -1\n2n, 0' }, '3 points, -1 to 1 V, 50 Ω into CLK'],
    [{ numbers: { gen_low: 'x' } }, ''],
  ])('describes %j', (change, text) => expect(describeGenerator(generator(change), bench)).toBe(text))

  const line = (change: Change) => previewLine(generator(change), bench)
  it('draws the corners the server simulates', () => {
    const square = line({})
    expect(square).toHaveLength(14)
    // Half height at 1 ns and at 51 ns: 50 % of the 100 ns period.
    expect(square[2][0]).toBeCloseTo(2e-9, 15)
    expect(square[3][0]).toBeCloseTo(50e-9, 15)
    expect(square[4][0]).toBeCloseTo(52e-9, 15)
    expect(square[13][0]).toBeCloseTo(300e-9, 15)
    const once = line({ wave: 'pulse' })
    expect(once.map(([, value]) => value)).toEqual([0, 0, 3.3, 3.3, 0, 0])
    expect(once[4][0]).toBeCloseTo(204e-9, 15)
    expect(line({ wave: 'points', points: '1n, 2\n2n, 0' })).toEqual([[0, 2], [1e-9, 2], [2e-9, 0]])
    expect(line({ wave: 'dc' })).toEqual([[0, 3.3], [1, 3.3]])
  })
  it('draws three periods of a sine', () => {
    const sine = line({ wave: 'sine', numbers: { gen_offset: '1' } })
    expect(sine[sine.length - 1][0]).toBeCloseTo(3e-7, 15)
    expect(Math.max(...sine.map(([, value]) => value))).toBeCloseTo(2, 6)
    expect(sine[36][1]).toBeCloseTo(0, 6)
  })
  it('draws nothing for values with an error', () => expect(line({ numbers: { gen_rise_s: '' } })).toEqual([]))
})
