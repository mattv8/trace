import { describe, expect, it } from 'vitest'
import { fitView, linkedNets, parseViewBox, type PositionedComponent } from './geometry'

it('validates SVG viewBox dimensions', () => {
  expect(parseViewBox('2 3 40 30')).toEqual([2, 3, 40, 30])
  expect(parseViewBox('0 0 0 30')).toBeUndefined()
  expect(parseViewBox('0 0 NaN 30')).toBeUndefined()
})

describe('fitView', () => {
  it('fits a board within the viewport with a margin', () => {
    expect(fitView(40, 20, 400, 300)).toEqual({ scale: 8.8, x: 24, y: 62 })
  })

  it('handles empty dimensions without non-finite values', () => {
    expect(fitView(0, 0, 0, 0)).toEqual({ scale: 1, x: 0, y: 0 })
  })
})

describe('linkedNets', () => {
  it('connects components sharing nets without connecting a component to itself', () => {
    const components: PositionedComponent[] = [
      { ref: 'R1', x: 1, y: 2, pins: { '1': 'GND', '2': 'GND' } },
      { ref: 'U1', x: 4, y: 5, pins: { '1': 'GND' } },
      { ref: 'J1', x: 8, y: 9, pins: { '1': 'VCC' } },
    ]
    expect(linkedNets(components)).toEqual([{ net: 'GND', from: components[0], to: components[1] }])
  })
})
