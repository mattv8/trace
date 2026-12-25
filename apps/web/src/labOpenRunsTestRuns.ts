import type { LabRun } from './lab'

/** A run as the server lists it, for tests. */
export const openRun = (more: Partial<LabRun> = {}): LabRun => ({
  id: 'a'.repeat(32), revision: 'r1', settings: { bench: 'load-step', corner: 'nominal' }, profile: 'general', source: 'page',
  mine: true, by: null, stopped_by: null, state: 'running', ahead: 0, created: '2026-12-25T12:00:00Z', started: '2026-12-25T12:00:00Z', ended: null,
  seconds: 3, max_seconds: 600, own_limit: false, progress: null, reached: null, needs_seconds: null, result: null, report_until: null, reason: null, ...more,
})
