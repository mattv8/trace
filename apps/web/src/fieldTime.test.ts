import { describe, expect, it } from 'vitest'
import { stepTarget, timeText, wavePath } from './fieldTime'

const plain = (text: string) => text.replace(/\u00a0/g, ' ')

describe('timeText', () => {
  const run = { analysis: 'tran', unit: 's', from: 0, to: 4e-6 } as const
  it('keeps the unit of the run', () => {
    expect(plain(timeText(run, { value: 5.5e-7, phaseDeg: 0 }))).toBe('0.55 µs of 4 µs')
    expect(plain(timeText(run, { value: 5.51e-7, phaseDeg: 0 }))).toBe('0.551 µs of 4 µs')
    expect(plain(timeText(run, { value: 0, phaseDeg: 0 }))).toBe('0 µs of 4 µs')
    expect(plain(timeText({ ...run, to: 0.25 }, { value: 0.1234567, phaseDeg: 0 }))).toBe('123.5 ms of 250 ms')
  })
  it('names frequency and phase, or the swept value', () => {
    expect(plain(timeText({ analysis: 'ac', unit: 'Hz', from: 1e4, to: 1e8 }, { value: 1e7, phaseDeg: 40.4 }))).toBe('10 MHz, phase 40°')
    expect(plain(timeText({ analysis: 'dc', unit: 'V', from: 5, to: 0 }, { value: 2.5, phaseDeg: 0 }))).toBe('2.5 V, from 5 V to 0 V')
  })
})

describe('stepTarget', () => {
  it.each<[string, boolean, number, number | null]>([
    ['ArrowRight', false, 50, 51], ['ArrowLeft', false, 50, 49], ['ArrowUp', false, 50, 51], ['ArrowDown', false, 50, 49],
    ['ArrowRight', true, 50, 70], ['ArrowLeft', true, 10, 0], ['ArrowRight', true, 195, 200], ['Home', false, 50, 0], ['End', false, 50, 200],
    ['ArrowRight', false, 50.4, 51], ['ArrowLeft', false, 50.4, 50], ['a', false, 50, null],
  ])('%s, shift %s, from %d', (key, shiftKey, position, target) => {
    expect(stepTarget({ key, shiftKey }, position, 200)).toBe(target)
  })
})

describe('wavePath', () => {
  const heights = (path: string) => [...path.matchAll(/,([\d.]+)/g)].map(match => Number(match[1]))
  it('keeps a spike of one sample among 100 000', () => {
    const values = new Float32Array(100_000)
    values[54_321] = 5
    const path = wavePath({ values, imaginary: null })
    expect(heights(path)).toContain(0)
    expect(path.length).toBeLessThan(20_000)
  })
  it('draws few samples as they are, the size of complex ones, and a flat line in the middle', () => {
    expect(wavePath({ values: Float32Array.of(0, 1, 0.5), imaginary: null })).toBe('M0,100L50,0L100,50')
    expect(wavePath({ values: Float32Array.of(3, 0), imaginary: Float32Array.of(4, 0) })).toBe('M0,0L100,100')
    expect(wavePath({ values: Float32Array.of(2, 2), imaginary: null })).toBe('M0,50L100,50')
    expect(wavePath({ values: Float32Array.of(2), imaginary: null })).toBe('')
  })
})
