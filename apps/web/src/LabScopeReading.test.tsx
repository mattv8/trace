import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { ScopeReading, initialReadingSide, markColumns, markDistance, readingKind, readingRows, timeTagLeft } from './LabScopeReading'
import { createReadingStore } from './scopeReading'
import { createFieldClock } from './fieldClock'
import { scopeUnits } from './labScope'
import { AUTOMATIC, type ScopeSignal } from './labChannels'
import type { LaneFrame } from './laneFrames'
import { outline } from './scopeMath'

describe('reading overlay', () => {
  it('separates close marks in stable columns and stays inside plot edges', () => {
    expect(markColumns([40, 40], 150, 'right', 62, 300)).toEqual([150, 137])
    expect(markColumns(Array(9).fill(40), 200, 'right', 62, 400)).toEqual([200, 187, 174, 161, 148, 135, 122, 109, 96])
    expect(markColumns([20, 40, 60], 150, 'right', 62, 300)).toEqual([150, 150, 150])
    expect(markColumns([40, 40], 65, 'right', 62, 300)).toEqual([65, 78])
    expect(markColumns([20, 28, 36], 150, 'right', 62, 300)).toEqual([150, 137, 150])
    expect(markColumns([40, 40], 280, 'left', 68, 294)).toEqual([280, 293])
    expect(markColumns([40, 40, 40, 40], 267, 'left', 68, 294)).toEqual([267, 280, 293, 254])
    expect(markColumns([40, 40, 40], 290, 'left', 68, 294)).toEqual([290, 277, 264])
    expect(markColumns([40, 40], 62, 'right', 68, 294)).toEqual([68, 81])
  })
  it('only counts the furthest column on the card side across lanes', () => {
    expect(markDistance([[150, 137], [150]], 150, 'right')).toBe(0)
    expect(markDistance([[290, 277, 264], [290, 277]], 290, 'left')).toBe(26)
    expect(markDistance([[68, 81]], 68, 'right')).toBe(13)
    expect(markDistance([[267, 280, 293, 254]], 267, 'left')).toBe(13)
  })
  it('keeps A and pointer in the same reading kind', () => {
    expect(readingKind({ of: 'A' })).toBe(readingKind({ of: 'pointer', at: 1 }))
    expect(readingKind({ of: 'B' })).not.toBe(readingKind({ of: 'A' }))
    expect(readingKind({ of: 'A', isTouch: true })).not.toBe(readingKind({ of: 'A' }))
  })
  it('keeps signal order and limits rows at each width', () => {
    for (const count of [6, 7, 12, 13]) {
      const signals = Array.from({ length: count }, (_, i) => i)
      const wide = readingRows(signals, 712)
      const small = readingRows(signals, 459)
      expect(wide.signals).toEqual(signals.slice(0, count > 12 ? 11 : count))
      expect(wide.columns).toBe(count > 6 ? 2 : 1)
      expect(wide.more).toBe(count > 12 ? count - 11 : 0)
      expect(wide.names).toBe(true)
      expect(small.signals).toEqual(signals.slice(0, count > 6 ? 5 : count))
      expect(small.columns).toBe(1)
      expect(small.more).toBe(count > 6 ? count - 5 : 0)
      expect(small.names).toBe(false)
    }
  })
  it('starts on the left only for A or pointer with B to their right inside the window', () => {
    const window: [number, number] = [0, 10]
    expect(initialReadingSide('A', 4, 8, window)).toBe('left')
    expect(initialReadingSide('pointer', 4, 8, window)).toBe('left')
    expect(initialReadingSide('A', 4, 2, window)).toBe('right')
    expect(initialReadingSide('A', 4, 11, window)).toBe('right')
    expect(initialReadingSide('A', 4, null, window)).toBe('right')
    expect(initialReadingSide('B', 4, 8, window)).toBe('right')
  })
  it('clamps the time tag and starts hidden and inaccessible', () => {
    expect(timeTagLeft(5, 40, 300)).toBe(0)
    expect(timeTagLeft(295, 40, 300)).toBe(260)
    const html = renderToStaticMarkup(<ScopeReading store={createReadingStore()} frames={[]} view={{ window: [0, 1], whole: [0, 1], shortest: 1, isZoomed: false }} width={300} units={scopeUnits('s', true)} clock={createFieldClock()} cursorB={null} />)
    expect(html).toContain('aria-hidden="true"')
    expect(html).toContain('hidden=""')
    expect(html).toContain('id="lab-scope-reading"')
  })
  it('renders ordered cards, keeps empty lane positions and omits narrow names', () => {
    const signals: ScopeSignal[] = ['first', 'second'].map(id => ({ id, name: id, unit: 'V', number: null, color: 'var(--scope-5)', settings: AUTOMATIC, x: [0, 1], values: [0, 1] }))
    const frame = (key: string, shown: ScopeSignal[]): LaneFrame => ({ lane: { key, unit: 'V', signals: shown, settings: AUTOMATIC }, isManual: false, range: [0, 1], labels: [0, 1], limits: [], lines: [] })
    const html = renderToStaticMarkup(<ScopeReading store={createReadingStore()} frames={[frame('loading', []), frame('voltage', signals)]} view={{ window: [0, 1], whole: [0, 1], shortest: 1, isZoomed: false }} width={400} units={scopeUnits('s', true)} clock={createFieldClock()} cursorB={null} />)
    expect(html).not.toContain('data-lab-reading="loading"')
    expect(html).toContain('top:124px')
    expect(html.indexOf('data-reading-signal="first"')).toBeLessThan(html.indexOf('data-reading-signal="second"'))
    expect(html).not.toContain('lab-scope-reading-name')
    expect(html).toContain('data-lab-crossing="first"')
    const wide = renderToStaticMarkup(<ScopeReading store={createReadingStore()} frames={[frame('voltage', signals)]} view={{ window: [0, 1], whole: [0, 1], shortest: 1, isZoomed: false }} width={712} units={scopeUnits('s', true)} clock={createFieldClock()} cursorB={null} />)
    expect(wide).toContain('class="lab-scope-reading-name">first</span>')
    const manual = { ...frame('voltage', signals), isManual: true }
    const manualHtml = renderToStaticMarkup(<ScopeReading store={createReadingStore()} frames={[manual]} view={{ window: [0, 1], whole: [0, 1], shortest: 1, isZoomed: false }} width={400} units={scopeUnits('s', true)} clock={createFieldClock()} cursorB={null} />)
    expect(manualHtml).toContain('top:32px')
  })
  it('draws all bars in line order before marks in signal order, including missing lines', () => {
    const signals: ScopeSignal[] = ['first', 'second', 'third'].map(id => ({ id, name: id, unit: 'V', number: null, color: 'var(--scope-5)', settings: AUTOMATIC, x: [0, 1], values: [0, 1] }))
    const line = outline([0, 1], [0, 1], [0, 1], 100)
    const frame: LaneFrame = { lane: { key: 'voltage', unit: 'V', signals, settings: AUTOMATIC }, isManual: false, range: [0, 1], labels: [0, 1], limits: [], lines: [{ signal: signals[1], line }, { signal: signals[0], line }] }
    const html = renderToStaticMarkup(<ScopeReading store={createReadingStore()} frames={[frame]} view={{ window: [0, 1], whole: [0, 1], shortest: 1, isZoomed: false }} width={400} units={scopeUnits('s', true)} clock={createFieldClock()} cursorB={null} />)
    const order = [...html.matchAll(/data-lab-(reading-bar|crossing)="([^"]+)"/g)].map(match => `${match[1]}:${match[2]}`)
    expect(order).toEqual(['reading-bar:second', 'reading-bar:first', 'reading-bar:third', 'crossing:first', 'crossing:second', 'crossing:third'])
  })
})
