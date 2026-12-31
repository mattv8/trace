import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { createFieldClock } from './fieldClock'
import { groupLanes, initialSetup, shownSignals } from './labChannels'
import * as labScope from './labScope'
import {
  ascendingRecord, formatSi, hertz, keyTarget, likelyTrigger, matches, nextSpan, position, scaleLabel, partWith, scopeUnits, shortestSpan, shownPart, withLimits, zoomed,
} from './labScope'
import { ScopeLanes as FramedLanes } from './LabScopeChart.tsx'
import { LANE_HEIGHT, LANE_TOP, plotColumns, type ScopeLimit } from './scopeGeometry'
import { laneFrames } from './laneFrames'
import type { Lane } from './labChannels'
import type { ScopeUnits } from './labScope'
import { TriggerControl } from './LabScopeControls.tsx'
import { measurementTexts } from './LabScopeReadout.tsx'
import type { ScopeWindow } from './scopeMath'

const seconds = scopeUnits('s', true)
const plain = (text: string) => text.replaceAll('\u00a0', ' ')
function ScopeLanes({ lanes, limits, window, width, units }: { lanes: Lane[]; limits: ScopeLimit[]; window: ScopeWindow; width: number; units: ScopeUnits }) {
  return <FramedLanes frames={laneFrames({ lanes, limits, window, columns: plotColumns(width), units })} window={window} width={width} units={units} />
}

it('draws solid traces with rounded joins', () => {
  const traces = [{ name: 'signal', unit: 'V', values: [0, 1] }]
  const lanes = groupLanes(shownSignals(initialSetup(traces, ['signal']), { x: [0, 1], traces, axis: 's' }))
  const html = renderToStaticMarkup(<svg><ScopeLanes lanes={lanes} limits={[]} window={[0, 1]} width={800} units={seconds} /></svg>)
  expect(html).toContain('stroke-linejoin="round"')
  expect(html).not.toContain('stroke-dasharray')
})

/** The heights that the line of a trace reaches, in volts, read from the markup. */
function drawnValues(html: string, name: string): number[] {
  const points = new RegExp(`data-lab-trace="${name}" points="([^"]*)"`).exec(html)![1]
  const labels = [...html.matchAll(/text-anchor="end">([^<]*) ?V</g)].map(match => parseFloat(match[1]))
  const [high, low] = labels
  const reach = (high - low) / 2 * 1.16
  return points.split(' ').map(point => (high + low) / 2 + reach - 2 * reach * Number(point.split(',')[1]) / 100)
}

it('draws a single sample of 5 V among 200 000 at every zoom', () => {
  const count = 200_000
  const x = Array.from({ length: count }, (_, index) => index * 1e-9)
  const values = x.map(() => 0)
  const spike = 67_891
  values[spike] = 5
  const traces = [{ name: 'spike', unit: 'V', values }]
  const lanes = groupLanes(shownSignals(initialSetup(traces, ['spike']), { x, traces, axis: 's' }))
  const whole: ScopeWindow = [x[0], x[count - 1]]
  let window: ScopeWindow = whole
  let zooms = 0
  for (let span: number | null = whole[1]; span !== null; span = nextSpan(window, 'shorter', { whole, shortest: shortestSpan(x) })) {
    window = zoomed(window, span, x[spike], whole) ?? whole
    const html = renderToStaticMarkup(<svg><ScopeLanes lanes={lanes} limits={[]} window={window} width={800} units={seconds} /></svg>)
    expect(Math.max(...drawnValues(html, 'spike'))).toBeCloseTo(5, 2)
    zooms += 1
  }
  expect(zooms).toBeGreaterThan(12)
})

describe('limits', () => {
  it.each([
    ['close together', [5.1, 3.6, 3]],
    ['four in one place', [2.52, 2.51, 2.5, 2.49]],
    ['at the upper edge', [5.2, 5.15, 5.1, 5.05]],
    ['at the lower edge', [0.05, 0, -0.05, -0.1]],
    ['far above and far below', [90, 80, -80, -90]],
  ])('keeps labels 12 px apart and in their lane, and moves no line: %s', (_, values) => {
    const x = [0, 1, 2]
    const traces = [{ name: 'rail', unit: 'V', values: [0, 5, 5] }]
    const lanes = groupLanes(shownSignals(initialSetup(traces, ['rail']), { x, traces, axis: 's' }))
    const draw = (limits: number[]) => renderToStaticMarkup(<svg><ScopeLanes lanes={lanes} limits={limits.map(value => ({ trace: 'rail', value }))} window={[0, 2]} width={800} units={seconds} /></svg>)
    const html = draw(values)
    const labels = [...html.matchAll(/ y="([\d.-]+)"[^>]*>(limit [^<]*)</g)].map(([, y, text]) => ({ y: Number(y), text }))
    expect(labels).toHaveLength(values.length)
    expect(labels.map(label => parseFloat(label.text.slice(6)))).toEqual(values.map(value => expect.closeTo(Math.abs(value) < 1 ? value * 1000 : value, 1)))
    labels.slice(1).forEach((label, index) => expect(label.y - labels[index].y).toBeGreaterThanOrEqual(12 - 1e-9))
    expect(labels[0].y).toBeGreaterThanOrEqual(LANE_TOP + 9)
    expect(labels.at(-1)!.y).toBeLessThanOrEqual(LANE_TOP + LANE_HEIGHT - 4)
    const lines = [...html.matchAll(/y1="([\d.]+)"[^>]*class="lab-scope-limit"/g)].map(match => Number(match[1]))
    expect(lines).toHaveLength(Math.abs(values[0]) > 50 ? 0 : values.length)
    lines.slice(1).forEach((y, index) => expect((y - lines[index]) / (values[index] - values[index + 1])).toBeCloseTo((lines[1] - lines[0]) / (values[0] - values[1]), 5))
  })
  const x = [0, 1, 2]
  const draw = (value: number) => renderToStaticMarkup(<svg><ScopeLanes limits={[{ trace: 'load', value }, { trace: 'other', value: 1 }]} window={[0, 2]} width={800} units={seconds}
    lanes={groupLanes(shownSignals(initialSetup([{ name: 'load', unit: 'V', values: [4.99, 4.79, 5.1] }], ['load']), { x, traces: [{ name: 'load', unit: 'V', values: [4.99, 4.79, 5.1] }], axis: 's' }))} /></svg>)

  it('draws a limit near the signal as a line at its height, and only for its own trace', () => {
    const html = draw(4.75)
    expect(plain(html)).toContain('>limit 4.75 V</text>')
    expect(html.match(/data-lab-limit/g)).toHaveLength(1)
    const line = Number(/y1="([\d.]+)"[^>]*class="lab-scope-limit"/.exec(html)![1])
    const [bottom, top] = [4.75 - 0.35 * 0.08, 5.1 + 0.35 * 0.08]
    expect(line).toBeCloseTo(12 + 98 * (top - 4.75) / (top - bottom), 6)
  })

  it('keeps the lane of a channel that still waits for its samples', () => {
    const html = renderToStaticMarkup(<svg><ScopeLanes lanes={groupLanes([], ['A'])} limits={[]} window={[0, 2]} width={800} units={seconds} /></svg>)
    expect(html).toContain('data-lab-lane="A"')
    expect(html).toContain('Loading…')
  })

  it('points to a limit that is far away', () => {
    const html = draw(30)
    expect(plain(html)).toContain('>limit 30 V ↑</text>')
    expect(html).not.toContain('class="lab-scope-limit"')
    expect(withLimits([4.79, 5.1], [30, 4.75], 0.31)).toEqual([4.75, 5.1])
  })
})

describe('a frequency axis', () => {
  const window: ScopeWindow = [1e4, 1e8]
  const x = Array.from({ length: 41 }, (_, index) => 10 ** (4 + index / 10))
  const trace = { name: 'gain', unit: 'V', values: x.map(hertz => 1 / Math.hypot(1, hertz / 1e6)) }
  const html = renderToStaticMarkup(<svg><ScopeLanes limits={[]} window={window} width={800} units={scopeUnits('Hz', true)}
    lanes={groupLanes(shownSignals(initialSetup([trace], ['gain']), { x, traces: [trace], axis: 'Hz' }))} /></svg>)

  it('gives every decade the same width', () => {
    const points = /points="([^"]*)"/.exec(html)![1].split(' ').map(point => Number(point.split(',')[0]))
    expect([points[0], points[10], points[20], points[40]]).toEqual([0, 25, 50, 100])
    expect([...plain(html).matchAll(/>([\d.]+ [kM]Hz)</g)].map(match => match[1])).toEqual(['10 kHz', '100 kHz', '1 MHz', '10 MHz', '100 MHz'])
  })
})

describe('time base', () => {
  const whole: ScopeWindow = [0, 4e-6]
  const limits = { whole, shortest: 1e-9 }

  it('steps by 1, 2, 5 from the whole run and back to it', () => {
    expect(nextSpan(whole, 'longer', limits)).toBeNull()
    expect(nextSpan(whole, 'shorter', limits)).toBeCloseTo(2e-6, 15)
    expect(nextSpan([0, 2e-6], 'shorter', limits)).toBeCloseTo(1e-6, 15)
    expect(nextSpan([0, 2e-6], 'longer', limits)).toBe(4e-6)
    expect(nextSpan([0, 1e-9], 'shorter', limits)).toBeNull()
  })

  it('keeps the cursor in place and stays in the record', () => {
    const [from, to] = zoomed(whole, 1e-6, 1e-6, whole)!
    expect((1e-6 - from) / (to - from)).toBeCloseTo(0.25, 12)
    expect(shownPart(-1e-6, 1e-6, whole)).toEqual([0, 1e-6])
    expect(shownPart(3.9e-6, 1e-6, whole)![1]).toBeCloseTo(4e-6, 15)
    expect(shownPart(0, 5e-6, whole)).toBeNull()
    expect(partWith(3e-6, [0, 1e-6], whole)![0]).toBeCloseTo(2.1e-6, 15)
    expect(partWith(0.5e-6, [1e-6, 2e-6], whole)![0]).toBeCloseTo(0.4e-6, 15)
  })
})

describe('keys', () => {
  const x = Array.from({ length: 1001 }, (_, index) => index)
  const press = (key: string, at: number, window: ScopeWindow, shiftKey = false) => keyTarget({ key, shiftKey }, { x, at, window, columns: 100 })
  it('moves by a drawn column, by a sample when zoomed in, by a division with Shift', () => {
    expect(press('ArrowRight', 0, [0, 1000])).toBe(10)
    expect(press('ArrowRight', 500, [490, 510])).toBe(501)
    expect(press('ArrowLeft', 500, [490, 510])).toBe(499)
    expect(press('ArrowRight', 500.4, [490, 510])).toBe(501)
    expect(press('ArrowRight', 0, [0, 1000], true)).toBe(100)
  })
  it('reaches both ends of the whole record and stops there', () => {
    expect(press('End', 500, [490, 510])).toBe(1000)
    expect(press('Home', 500, [490, 510])).toBe(0)
    expect(press('ArrowRight', 1000, [0, 1000])).toBe(1000)
    expect(press('ArrowLeft', 0, [0, 1000])).toBe(0)
    expect(press('Tab', 0, [0, 1000])).toBeNull()
  })
})

describe('trigger', () => {
  const x = [0, 0.5e-6, 0.55e-6, 2.5e-6, 2.55e-6, 4e-6]
  const load = { id: 'load', unit: 'A', x, values: [0.1, 0.1, 1.1, 1.1, 0.1, 0.1] }
  const rail = { id: 'rail', unit: 'V', x, values: [4.99, 4.99, 4.79, 4.92, 5.1, 4.99] }
  it('counts the first duplicate hit with logarithmic reads from the rendered trigger', () => {
    const hits = Array.from({ length: 50_000 }, (_, index) => Math.floor(index / 2) * 2)
    let reads = 0
    const observed = new Proxy(hits, {
      get(target, key, receiver) {
        if (typeof key === 'string' && /^\d+$/.test(key)) reads++
        return Reflect.get(target, key, receiver)
      },
    })
    const spy = vi.spyOn(labScope, 'matches').mockReturnValue(observed)
    try {
      const traces = [{ name: 'signal', unit: 'V', values: [0, 1] }]
      const signals = shownSignals(initialSetup(traces, ['signal']), { x: [0, 1], traces, axis: 's' })
      const clock = createFieldClock()
      for (const at of [0, 1, 2, 49_998, 49_999]) {
        clock.set(at)
        reads = 0
        const html = renderToStaticMarkup(<TriggerControl signals={signals} chosen={{ source: signals[0].id, edge: 'rising', level: 0.5 }}
          place={0.5} units={seconds} clock={clock} whole={[0, 50_000]} onTrigger={() => {}} onPlace={() => {}} onMatch={() => {}} />)
        const index = hits.indexOf(at)
        const expected = index < 0 ? '50000 matches' : `${index + 1} of 50000`
        expect(html).toContain(`>${expected}</span>`)
        expect(reads).toBeLessThan(20)
      }
    } finally {
      spy.mockRestore()
    }
  })
  it('chooses the rising edge of the load current, halfway', () => {
    const trigger = likelyTrigger([rail, load])!
    expect(trigger).toEqual({ source: 'load', edge: 'rising', level: 0.6 })
    expect(matches(x, load.values, trigger)).toEqual([expect.closeTo(0.525e-6, 15)])
  })
  it('chooses the first of two equal edges, here the falling one of a current that counts the other way', () => {
    expect(likelyTrigger([rail, { ...load, values: load.values.map(value => -value) }])).toEqual({ source: 'load', edge: 'falling', level: -0.6 })
  })
  it('takes the step at the start of a slow rise, not the middle of the rise', () => {
    const axis = Array.from({ length: 401 }, (_, index) => index * 1e-8)
    const supply = axis.map(at => at < 0.5e-6 ? 0.1 : at < 0.55e-6 ? 0.1 + (at - 0.5e-6) / 0.05e-6 * 0.23 : 0.33 + 0.75 * (1 - Math.exp(-(at - 0.55e-6) / 0.8e-6)))
    const trigger = likelyTrigger([{ id: 'supply', unit: 'A', x: axis, values: supply }])!
    const [hit] = matches(axis, supply, trigger)
    expect(hit).toBeGreaterThan(0.5e-6)
    expect(hit).toBeLessThan(0.55e-6)
  })
  it('chooses the falling edge when that is larger, and nothing for constants', () => {
    expect(likelyTrigger([{ ...load, x: [0, 1, 2, 3], values: [0, 0, -1.2, -0.8] }])).toEqual({ source: 'load', edge: 'falling', level: -0.6 })
    expect(likelyTrigger([{ ...load, x: [0, 1], values: [1, 1] }])).toBeNull()
    expect(likelyTrigger([])).toBeNull()
  })
  it('finds edges at a level close to the end of the signal', () => {
    expect(matches(x, load.values, { edge: 'rising', level: 0.11 })).toHaveLength(1)
    expect(matches(x, load.values, { edge: 'falling', level: 1.09 })).toHaveLength(1)
    expect(matches(x, load.values, { edge: 'rising', level: 2 })).toEqual([])
  })
})

describe('texts', () => {
  it('rounds before it chooses the prefix', () => {
    expect(plain(formatSi(999_999.9, 'Hz'))).toBe('1 MHz')
    expect(plain(formatSi(-0.99999, 'A'))).toBe('-1 A')
  })

  it('says why a measurement has no value', () => {
    const x = [0, 1, 2, 3]
    const texts = (values: number[]) => measurementTexts({ x, values, unit: 'V' }, [0, 3], seconds).slice(5)
    expect(texts([1, 1, 1, 1])).toEqual(['No full period', 'No edge', 'No edge'])
    expect(texts([3, 3, 0, 0])).toEqual(['No full period', 'No rising edge', '0 %'])
    expect(plain(texts([0, 0, 3, 3])[1])).toBe('800 ms')
  })

  it('writes frequencies of an axis in ms in Hz', () => {
    expect(plain(hertz(0.5, 'ms'))).toBe('500 Hz')
    expect(plain(hertz(1e7, 's'))).toBe('10 MHz')
    const texts = measurementTexts({ x: [0, 1, 1.1, 2, 2.1, 3, 3.1, 4], values: [0, 0, 3, 3, 0, 0, 3, 3], unit: 'V' }, [0, 4], scopeUnits('ms', false))
    expect(plain(texts[5])).toBe('500 Hz')
    expect(texts[6]).toBe('0.08 ms')
  })

  it('labels a scale with one prefix and as many digits as the range needs', () => {
    expect(plain(scaleLabel(5.10366, [4.79004, 5.10366], 'V', seconds))).toBe('5.1 V')
    expect(plain(scaleLabel(4.79004, [4.79004, 5.10366], 'V', seconds))).toBe('4.79 V')
    expect(plain(scaleLabel(0.02, [0.02, 1.18], 'A', seconds))).toBe('0.02 A')
    expect(plain(scaleLabel(4.99992, [4.99992, 5.00001], 'V', seconds))).toBe('4.99992 V')
    expect(scaleLabel(-1e-13, [-1e-13, 3.3], 'V', scopeUnits('ms', false))).toBe('0 V')
  })

  it('gives the cursor more digits when the chart is zoomed in', () => {
    expect(plain(position(5.501234e-7, 4e-6, seconds))).toBe('550.1 ns')
    expect(plain(position(5.501234e-7, 1e-9, seconds))).toBe('550.1234 ns')
    expect(position(2800.0000000000005, 2800, scopeUnits('ms', false))).toBe('2800 ms')
  })
})

it('turns a sweep that falls the right way round', () => {
  expect(ascendingRecord([2, 1, 0], [{ name: 'a', unit: 'V', values: [20, 10, 0] }])).toEqual({ x: [0, 1, 2], traces: [{ name: 'a', unit: 'V', values: [0, 10, 20] }] })
})
