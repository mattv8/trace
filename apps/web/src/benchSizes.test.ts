import { describe, expect, it } from 'vitest'
import { labBenchBoardFloor, labBenchBounds, labBenchHeightBounds, labBoardHeightBounds, labScopeHeightBounds, MIN_USABLE_RESIZE_RANGE_PX } from './panelSizes'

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
    const bounds = labBenchHeightBounds({ ...size, boardHeight: 531, hasPlaces: true })
    expect(bounds).toMatchObject({ active: true, min: 660, max: 1020, defaultValue: 660 })
  })
  it('has the range of the scope alone with a small board', () => {
    const { min, max } = labScopeHeightBounds(size)
    expect(labBenchHeightBounds({ ...size, boardHeight: 100, hasPlaces: true })).toMatchObject({ min, max })
  })
  it('needs no room below the board without places', () => {
    const bounds = labBenchHeightBounds({ ...size, boardHeight: 531, hasPlaces: false })
    expect(bounds).toMatchObject({ active: true, min: 531, max: 891, defaultValue: 531 })
  })
  it('is fixed on a phone', () => {
    expect(labBenchHeightBounds({ ...size, boardHeight: 300, hasPlaces: true, viewportWidth: 719 }).active).toBe(false)
  })
})

describe('the board height a bench must hold', () => {
  const minimumBoard = { boardHeight: 200, boardChrome: 40, hasPlaces: true, boardVisible: true }
  it('is the board alone while the board is hidden', () => {
    expect(labBenchBoardFloor({ ...minimumBoard, boardVisible: false })).toBe(200)
  })
  it('is the board alone without places', () => {
    expect(labBenchBoardFloor({ ...minimumBoard, hasPlaces: false })).toBe(200)
  })
  it('keeps a board taller than the resize room', () => {
    expect(labBenchBoardFloor({ ...minimumBoard, boardHeight: 531 })).toBe(531)
  })
  it.each([0, 40, 40.5, 133.4])('leaves the board resizable with both at their minimums and %spx of chrome', (boardChrome) => {
    const size = { containerWidth: 1102, viewportWidth: 1440, viewportHeight: 900 }
    const boardHeight = labBenchBoardFloor({ ...minimumBoard, boardHeight: boardChrome + 160, boardChrome })
    const benchBounds = labBenchHeightBounds({ ...size, boardHeight, hasPlaces: true })
    const boardBounds = labBoardHeightBounds({ ...size, boardChrome, benchHeight: benchBounds.min, hasPlaces: true })
    expect(boardBounds.active).toBe(true)
    expect(boardBounds.max - boardBounds.min).toBeGreaterThanOrEqual(MIN_USABLE_RESIZE_RANGE_PX)
  })
})
