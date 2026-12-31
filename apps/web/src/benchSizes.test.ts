import { describe, expect, it } from 'vitest'
import { BENCH_PLACES_COL_PX, labBenchBounds, labBenchHeightBounds, labScopeHeightBounds } from './panelSizes'

describe('board and scope of a bench', () => {
  it('start at 0.8 to 1 and leave room for both', () => {
    const bounds = labBenchBounds({ containerWidth: 1102 })
    expect(bounds.active).toBe(true)
    expect(bounds.defaultValue).toBeCloseTo(44.44, 2)
    expect(bounds.min * bounds.spanPx / 100).toBeCloseTo(360)
    expect(bounds.max * bounds.spanPx / 100).toBeCloseTo(1102 - 9 - 520)
  })
  it('has a divider only at the applicable side-by-side threshold', () => {
    expect(labBenchBounds({ containerWidth: 960 }).active).toBe(true)
    expect(labBenchBounds({ containerWidth: 959 }).active).toBe(false)
    expect(labBenchBounds({ containerWidth: 0 }).active).toBe(false)
    expect(labBenchBounds({ containerWidth: 1359, hasPlacesColumn: true }).active).toBe(false)
    const bounds = labBenchBounds({ containerWidth: 1360, hasPlacesColumn: true })
    expect(BENCH_PLACES_COL_PX).toBe(300)
    expect(bounds.active).toBe(true)
    expect(bounds.spanPx).toBe(1042)
    expect(bounds.min * bounds.spanPx / 100).toBeCloseTo(360)
    expect(bounds.max * bounds.spanPx / 100).toBeCloseTo(522)
    expect((bounds.max - bounds.min) * bounds.spanPx / 100).toBeCloseTo(162)
  })
})

describe('the height of a bench', () => {
  const size = { containerWidth: 1102, viewportWidth: 1440, viewportHeight: 900 }
  it('uses invariant board chrome and canvas for a visible board', () => {
    const bounds = labBenchHeightBounds({ ...size, boardChrome: 371.4, boardVisible: true })
    expect(bounds).toMatchObject({ active: true, min: 531, max: 891, defaultValue: 531 })
    expect(labBenchHeightBounds({ ...size, boardChrome: 371.4, boardVisible: false })).toMatchObject(labScopeHeightBounds(size))
  })
  it('has the range of the scope alone with small board chrome', () => {
    expect(labBenchHeightBounds({ ...size, boardChrome: 40, boardVisible: true })).toMatchObject(labScopeHeightBounds(size))
  })
  it('reserves at least 309px for stacked events even when the board is hidden', () => {
    expect(labBenchHeightBounds({ ...size, boardChrome: 40, boardVisible: false, hasStackedEventsColumn: true }).min).toBe(309)
    expect(labBenchHeightBounds({ ...size, boardChrome: 200, boardVisible: true, hasStackedEventsColumn: true }).min).toBe(360)
  })
  it('raises the maximum to the rounded natural bench height when needed', () => {
    const base = { ...size, boardChrome: 40, boardVisible: true }
    expect(labBenchHeightBounds({ ...base, benchHeight: 1158.6 }).max).toBe(1159)
    expect(labBenchHeightBounds({ ...base, benchHeight: 100 }).max).toBe(labBenchHeightBounds(base).max)
  })
  it('is fixed on a phone', () => {
    expect(labBenchHeightBounds({ ...size, boardChrome: 40, boardVisible: true, viewportWidth: 719 }).active).toBe(false)
  })
})
