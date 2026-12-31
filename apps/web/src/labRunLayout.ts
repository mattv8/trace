export type FirmwareSerialMode = 'terminal' | 'compact' | 'viewer'
export type FirmwareRunLayout = 'row-bento' | 'compact-serial' | 'sparse-io' | 'plain'

/** Chooses the serial presentation from capability and run state. */
export function firmwareSerialMode({ serialReadable, isLive, isOpen, isLoading, hasText, hasPages }: {
  serialReadable: boolean
  isLive: boolean
  isOpen: boolean
  isLoading: boolean
  hasText: boolean
  hasPages: boolean
}): FirmwareSerialMode {
  if (!serialReadable) return 'viewer'
  if (!isLive && !isOpen && !isLoading && !hasText && !hasPages) return 'compact'
  return 'terminal'
}

/** Chooses the run layout from I/O and serial state. */
export function firmwareRunLayout({ hasIoReadings, serialMode }: { hasIoReadings: boolean; serialMode: FirmwareSerialMode }): FirmwareRunLayout {
  if (hasIoReadings) return serialMode === 'terminal' ? 'row-bento' : 'compact-serial'
  return serialMode === 'terminal' ? 'sparse-io' : 'plain'
}

/** Whether the firmware columns can be resized. */
export function canResizeFirmwareColumns({ layout, isWide }: { layout: FirmwareRunLayout; isWide: boolean }): boolean {
  return layout === 'row-bento' && isWide
}

/** Whether the firmware terminal height can be resized. */
export function canResizeFirmwareHeight({ serialMode }: { serialMode: FirmwareSerialMode }): boolean {
  return serialMode === 'terminal'
}

/** Measures the resizable row height for side-by-side firmware layouts. */
export function firmwareSideBySideRowHeight(input: {
  layout: FirmwareRunLayout
  isUltrawide3Col: boolean
  columnsHeight: number
  ioHeight: number
  serialHeight: number
  pinsHeight: number
}): number {
  if (input.layout === 'sparse-io') return Math.max(input.serialHeight, input.pinsHeight)
  if (input.isUltrawide3Col) return input.columnsHeight
  return Math.max(input.ioHeight, input.serialHeight)
}
