import { isOperatingPointTable, operatingPointTraceCount, type ScopeTrace } from './labScope'

export type BenchLayout = 'compact' | 'band' | 'paired' | 'plain'

export const COMPACT_DC_MAX_TRACES = 8

/** Whether the scope fits in the compact bench layout. */
export function isCompactBenchScope(report: { x: number[]; traces: ScopeTrace[] }): boolean {
  return !report.x.length || !report.x.every(Number.isFinite)
    || (isOperatingPointTable(report, true) && operatingPointTraceCount(report) <= COMPACT_DC_MAX_TRACES)
}

/** Chooses a layout from the report and the presence of places. */
export function benchLayout({ report, showsPlaces }: { report: { x: number[]; traces: ScopeTrace[]; events: unknown[] }; showsPlaces: boolean }): BenchLayout {
  return !showsPlaces ? 'plain' : report.events.length > 0 ? 'paired' : isCompactBenchScope(report) ? 'compact' : 'band'
}
