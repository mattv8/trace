import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import type { LabReport, LabResultSummary } from './lab'
import { LabGenerator } from './LabGenerator.tsx'
import { generatorBench, generatorTargets, newGenerator, withOutput } from './labGenerator'
import type { Generator } from './labGenerator'
import { LabGeneratorCaveat, LabGeneratorResult } from './LabGeneratorResult'
import { LabResultList } from './LabResultList'

const targets = generatorTargets([{ ref: 'J1', pins: { 1: 'V5', 2: 'GND' } }, { ref: 'J2', pins: { 1: 'V5', 2: 'GND' } }])
const summary = { id: 'load-step', corners: ['nominal'], analysis: 'tran', duration_s: 4e-6, step_s: 1e-9, sources: [{ id: 'supply', net: 'V5', value: 5, resistance_ohm: 0.02 }] }
const bench = generatorBench(summary, 'nominal', { ground: 'GND' }, targets)
const on: Generator = { ...newGenerator(bench), on: true, target: 'J2.1' }
type Props = Parameters<typeof LabGenerator>[0]
const render = (props: Partial<Props>) => renderToStaticMarkup(<LabGenerator generator={on} bench={bench} onChange={() => {}} {...props} />)
const fields = (html: string) => [...html.matchAll(/data-lab-field="([^"]+)"/g)].map(match => match[1])

describe('LabGenerator', () => {
  it('shows only the switch and its purpose while off', () => {
    const html = render({ generator: newGenerator(bench) })
    expect(html).toContain('Drive a net with your own signal, this run only.')
    expect(html).toContain('role="switch"')
    expect(fields(html)).toEqual([])
  })
  it('orders the fields as approved and links errors to their fields', () => {
    const html = render({ generator: { ...on, numbers: { ...on.numbers, gen_duty_pct: '0' } } })
    expect(fields(html)).toEqual(['gen_wave', 'gen_frequency_hz', 'gen_low', 'gen_high', 'gen_rise_s', 'gen_fall_s', 'gen_duty_pct', 'gen_output', 'gen_resistance_ohm', 'gen_net', 'gen_return'])
    expect(html).toContain('For the next run only. The saved design does not change.')
    const [, id] = /data-lab-field="gen_duty_pct"[\s\S]*?aria-invalid="true" aria-describedby="([^"]+)"/.exec(html)!
    expect(html).toContain(`id="${id}"><p class="lab-field-error">1 to 99 %.</p>`)
  })
  it('drops the resistance for a current, and the frequency on an ac bench', () => {
    expect(fields(render({ generator: withOutput(on, 'current') }))).not.toContain('gen_resistance_ohm')
    const ac = generatorBench({ ...summary, analysis: 'ac' }, 'nominal', { ground: 'GND' }, targets)
    const html = render({ bench: ac, generator: { ...newGenerator(ac), on: true } })
    expect(fields(html)).toEqual(['gen_wave', 'gen_amplitude', 'gen_output', 'gen_resistance_ohm', 'gen_net', 'gen_return'])
    expect(html).toContain('The bench sets the frequency sweep.')
  })
  it('shows the same conflict box before a run and after a refusal', () => {
    const box = (html: string) => /<div id="lab-generator-error"[\s\S]*?<\/div>/.exec(html)?.[0]
    const before = box(render({}))
    expect(before).toContain('V5 is already driven by the bench source supply (5 V, 20 mΩ).</strong> Two voltage sources on one net give a meaningless result.')
    expect(before).toContain('Replace supply in this run')
    expect(before).toContain('Inject current instead')
    const unaware = { ...bench, sources: bench.sources.map(source => ({ ...source, holdsNet: false })) }
    expect(box(render({ bench: unaware }))).toBeUndefined()
    expect(box(render({ bench: unaware, refusal: { code: 'GENERATOR_CONFLICT', message: '', source: 'supply' } }))).toBe(before)
  })
  it('shows other refusals in the words of the server', () => {
    const html = render({ generator: { ...on, replaces: 'supply' }, refusal: { code: 'GENERATOR_SHAPE', message: 'GENERATOR_SHAPE: high is missing' } })
    expect(html).toContain('data-tone="error" role="alert">High is missing.</div>')
    expect(html).toContain('Replaces the source supply in this run.')
  })
})

describe('a result with a generator', () => {
  const report = { settings: { gen_wave: 'square', gen_replaces: 'supply' }, generator: { text: '10 MHz square, 0 to 3.3 V, 50 ohm into V5', net: 'V5', ref: null, pad: null } } as unknown as LabReport
  const plain = { settings: {} } as LabReport
  it('names the generator, what it replaced and what the checks are worth', () => {
    const html = renderToStaticMarkup(<LabGeneratorResult report={report} onReuse={() => {}} />)
    expect(html.replace(/<[^>]+>/g, '')).toBe('Generator: 10 MHz square, 0 to 3.3 V, 50 ohm into V5. It stands in for supply.Use these generator settings')
    expect(renderToStaticMarkup(<LabGeneratorCaveat report={report} />)).toContain('Run with a generator. These checks do not count as evidence for the design.')
    expect(renderToStaticMarkup(<><LabGeneratorResult report={plain} /><LabGeneratorCaveat report={plain} /></>)).toBe('')
  })
  it('is marked in the list', () => {
    const row = { id: 'a', revision: 'r', source: 'page', created: '2026-01-01T00:00:00Z', status: 'simulated', settings: { bench: 'load-step', corner: 'nominal', gen_wave: 'dc', gen_level: 3.3 }, checks: { pass: 0, fail: 0, unknown: 0 } } as unknown as LabResultSummary
    expect(renderToStaticMarkup(<LabResultList results={[row]} revision="r" selected="" fresh={new Set()} loading={false} error="" unsupported={false} onSelect={() => {}} onRetry={() => {}} />)).toContain('load-step, nominal, DC 3.3\u00a0V')
  })
})
