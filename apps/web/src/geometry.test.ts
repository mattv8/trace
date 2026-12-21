import { describe, expect, it } from 'vitest'
import { fitToRegion, linkedNets, parseViewBox, zoomAt, type PositionedComponent } from './geometry'

it('validates SVG viewBox dimensions', () => {
  expect(parseViewBox('2 3 40 30')).toEqual([2, 3, 40, 30])
  expect(parseViewBox('0 0 0 30')).toBeUndefined()
  expect(parseViewBox('0 0 NaN 30')).toBeUndefined()
})

describe('fitToRegion', () => {
  it('fits the unobstructed region and centers it', () => {
    expect(fitToRegion({ width: 400, height: 300 }, 2, { top: 0, right: 0, bottom: 0, left: 0 })).toEqual({ zoom: 1, x: 0, y: 0 })
    expect(fitToRegion({ width: 400, height: 300 }, 2, { top: 0, right: 0, bottom: 0, left: 100 })).toEqual({ zoom: 0.75, x: 50, y: 0 })
  })
  it('handles regions without positive area', () => {
    expect(fitToRegion({ width: 400, height: 300 }, 2, { top: 0, right: 500, bottom: 0, left: 0 })).toEqual({ zoom: 1, x: 0, y: 0 })
  })
})

it('zooms around a fixed point and clamps the result', () => {
  expect(zoomAt({ zoom: 1, x: 10, y: 20 }, 2, { x: 30, y: 50 }, { min: 0.5, max: 3 })).toEqual({ zoom: 2, x: -10, y: -10 })
  expect(zoomAt({ zoom: 1, x: 10, y: 20 }, 10, { x: 30, y: 50 }, { min: 0.5, max: 2 })).toEqual({ zoom: 2, x: -10, y: -10 })
  expect(zoomAt({ zoom: 1, x: 0, y: 0 }, 0.01, { x: 0, y: 0 }, { min: 0.5, max: 2 }).zoom).toBe(0.5)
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
