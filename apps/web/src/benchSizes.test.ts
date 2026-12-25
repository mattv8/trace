import { describe, expect, it } from 'vitest'
import { labBenchBounds, labBenchHeightBounds, labScopeHeightBounds } from './panelSizes'

describe('board and scope of a bench', () => {
  it('start at 0.8 to 1 and leave room for both', () => {
    const bounds = labBenchBounds({ containerWidth: 1102 })
    expect(bounds.active).toBe(true)
    expect(bounds.defaultValue).toBeCloseTo(44.44, 2)
    expect(bounds.min * bounds.spanPx / 100).toBeCloseTo(360)
    expect(bounds.max * bounds.spanPx / 100).toBeCloseTo(1102 - 9 - 520)
  })
  it('have a divider only side by side', () => {
    expect(labBenchBounds({ containerWidth: 960 }).active).toBe(true)
    expect(labBenchBounds({ containerWidth: 959 }).active).toBe(false)
    expect(labBenchBounds({ containerWidth: 0 }).active).toBe(false)
  })
})

describe('the height of a bench', () => {
  const size = { containerWidth: 1102, viewportWidth: 1440, viewportHeight: 900 }
  it('never cuts the board and leaves 120px for the places', () => {
    const bounds = labBenchHeightBounds({ ...size, boardHeight: 531 })
    expect(bounds).toMatchObject({ active: true, min: 660, max: 1020, defaultValue: 660 })
  })
  it('has the range of the scope alone with a small board', () => {
    const { min, max } = labScopeHeightBounds(size)
    expect(labBenchHeightBounds({ ...size, boardHeight: 100 })).toMatchObject({ min, max })
  })
  it('is fixed on a phone', () => {
    expect(labBenchHeightBounds({ ...size, boardHeight: 300, viewportWidth: 719 }).active).toBe(false)
  })
})
