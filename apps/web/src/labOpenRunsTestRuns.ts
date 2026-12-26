import type { LabFirmwareRun, LabRun } from './lab'

/** A run as the server lists it, for tests. */
export const openRun = (more: Partial<LabRun> = {}): LabRun => ({
  id: 'a'.repeat(32), revision: 'r1', settings: { bench: 'load-step', corner: 'nominal' }, profile: 'general', source: 'page',
  mine: true, by: null, stopped_by: null, state: 'running', ahead: 0, created: '2026-12-25T12:00:00Z', started: '2026-12-25T12:00:00Z', ended: null,
  seconds: 3, max_seconds: 600, own_limit: false, progress: null, reached: null, needs_seconds: null, result: null, report_until: null, reason: null, ...more,
})

/** A run of the emulated chip as the server lists it, for tests. */
export const chipRun = ({ firmware, ...more }: Partial<Omit<LabFirmwareRun, 'firmware'>> & { firmware?: Partial<LabFirmwareRun['firmware']> } = {}): LabFirmwareRun => ({
  id: 'fw-one', revision: 'r1', source: 'page', mine: true, by: null, stopped_by: null, state: 'running', ahead: 0, created: '2026-12-25T12:00:00Z',
  started: '2026-12-25T12:00:00Z', ended: null, seconds: 3, max_seconds: 600, own_limit: false, progress: null, reached: null, needs_seconds: null, waits_for: null, reason: null,
  ...more, firmware: { run: 'one', ref: 'U1', kind: 'start', scenario: 'start', end_ns: 1200e9, status: 'running', events: 0, ...firmware },
})
