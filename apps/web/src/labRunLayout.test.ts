import { describe, expect, it } from 'vitest'
import { canResizeFirmwareColumns, canResizeFirmwareHeight, firmwareRunLayout, firmwareSerialMode, firmwareSideBySideRowHeight, type FirmwareRunLayout, type FirmwareSerialMode } from './labRunLayout'

const emptyRun = { serialReadable: true, isLive: false, isOpen: false, isLoading: false, hasText: false, hasPages: false }

describe('firmware serial mode', () => {
  it('uses the viewer whenever serial is unreadable', () => {
    for (let flags = 0; flags < 32; flags++) {
      expect(firmwareSerialMode({
        serialReadable: false,
        isLive: Boolean(flags & 1),
        isOpen: Boolean(flags & 2),
        isLoading: Boolean(flags & 4),
        hasText: Boolean(flags & 8),
        hasPages: Boolean(flags & 16),
      })).toBe('viewer')
    }
  })

  it('uses compact for an ended empty run', () => {
    expect(firmwareSerialMode(emptyRun)).toBe('compact')
  })

  it('uses the terminal for live, open, loading, populated or paginated runs', () => {
    for (const state of [
      { isLive: true },
      { isOpen: true },
      { isLoading: true },
      { hasText: true },
      { hasPages: true },
    ]) expect(firmwareSerialMode({ ...emptyRun, ...state })).toBe('terminal')
  })
})

describe('firmware run layout', () => {
  it('chooses a layout for each I/O and serial mode combination', () => {
    const cases: [boolean, FirmwareSerialMode, FirmwareRunLayout][] = [
      [true, 'terminal', 'row-bento'],
      [true, 'compact', 'compact-serial'],
      [true, 'viewer', 'compact-serial'],
      [false, 'terminal', 'sparse-io'],
      [false, 'compact', 'plain'],
      [false, 'viewer', 'plain'],
    ]
    for (const [hasIoReadings, serialMode, expected] of cases) {
      expect(firmwareRunLayout({ hasIoReadings, serialMode })).toBe(expected)
    }
  })
})

describe('firmware resizing', () => {
  it('allows column resizing only for wide row bento layouts', () => {
    const layouts: FirmwareRunLayout[] = ['row-bento', 'compact-serial', 'sparse-io', 'plain']
    for (const layout of layouts) {
      for (const isWide of [false, true]) {
        expect(canResizeFirmwareColumns({ layout, isWide })).toBe(layout === 'row-bento' && isWide)
      }
    }
  })

  it('allows height resizing only for a terminal', () => {
    const modes: FirmwareSerialMode[] = ['terminal', 'compact', 'viewer']
    for (const serialMode of modes) {
      expect(canResizeFirmwareHeight({ serialMode })).toBe(serialMode === 'terminal')
    }
  })
})

describe('firmware side-by-side row height', () => {
  it('measures only serial and pins for sparse-io', () => {
    expect(firmwareSideBySideRowHeight({
      layout: 'sparse-io',
      isUltrawide3Col: false,
      columnsHeight: 606,
      ioHeight: 100,
      serialHeight: 497,
      pinsHeight: 497,
    })).toBe(497)
    expect(firmwareSideBySideRowHeight({
      layout: 'sparse-io',
      isUltrawide3Col: true,
      columnsHeight: 900,
      ioHeight: 100,
      serialHeight: 400,
      pinsHeight: 776,
    })).toBe(776)
  })

  it('uses columnsHeight for ultrawide three-column row-bento', () => {
    expect(firmwareSideBySideRowHeight({
      layout: 'row-bento',
      isUltrawide3Col: true,
      columnsHeight: 1425,
      ioHeight: 780,
      serialHeight: 780,
      pinsHeight: 1425,
    })).toBe(1425)
  })

  it('uses the taller of board I/O and serial for two-row row-bento', () => {
    expect(firmwareSideBySideRowHeight({
      layout: 'row-bento',
      isUltrawide3Col: false,
      columnsHeight: 1200,
      ioHeight: 540,
      serialHeight: 420,
      pinsHeight: 600,
    })).toBe(540)
    expect(firmwareSideBySideRowHeight({
      layout: 'row-bento',
      isUltrawide3Col: false,
      columnsHeight: 1200,
      ioHeight: 420,
      serialHeight: 610,
      pinsHeight: 300,
    })).toBe(610)
  })
})
