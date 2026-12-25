import { expect, it } from 'vitest'
import { valueHere } from './FieldValueHere.tsx'

const plain = (text: string) => text.replaceAll('\u00a0', ' ')
const moment = (value: number, text: string) => ({ instant: { value, phaseDeg: 0 }, text })

it('names the value at the moment of the clock, between two samples too', () => {
  const field = { x: [0, 1e-6], values: [0, 96.2e-6] }
  expect(plain(valueHere(field, 'T', moment(0.5e-6, '0.5 µs')))).toBe('48.1 µT at 0.5 µs')
  expect(plain(valueHere({ x: [0, 1], values: [5, 4.8123] }, 'V', moment(1, '1 s')))).toBe('4.81 V at 1 s')
  expect(plain(valueHere({ x: [0, 1], values: [0, 18.64] }, 'V/mm', moment(1, '1 s')))).toBe('18.6 V/mm at 1 s')
})

it('leaves out what lies beyond the covered part of a sweep', () => {
  expect(plain(valueHere({ x: [1e6, 1e8, 1e9], values: [1, 2, 9] }, 'V', { text: 'up to 128 MHz', end: 1.28e8 }))).toBe('2 V at most up to 128 MHz')
})

it('names the largest value of the run while the peak is shown', () => {
  expect(plain(valueHere({ x: [0, 1, 2], values: [1, -3, 2] }, 'A', { text: 'over the run', end: Infinity }))).toBe('-3 A at most over the run')
})
