import { describe, expect, it } from 'vitest'
import { chipSecondsText, clock, endedBadge, evidenceLine, isNew, lastStep, relativeTime, runBadge, runTitle, sessionEnd } from './labRuns'

const NOW = new Date('2026-12-23T12:00:00')

describe('run title', () => {
  it.each([
    ['start', 'ten', 'Recorded start, 10 s'],
    ['live', 'ten', 'Power-on session'],
    ['experiment', 'glitch-3', 'Experiment, glitch-3'],
    ['qualification', 'boot-smoke', 'boot-smoke'],
  ])('%s run with scenario %s', (kind, id, expected) => {
    expect(runTitle({ kind, scenario: { id, end_ns: 10e9 } })).toBe(expected)
  })
})

describe('run badge', () => {
  it.each([
    ['qualification', 'queued', { word: 'Waiting', tone: 'neutral' }],
    ['live', 'running', { word: 'On', tone: 'info' }],
    ['qualification', 'running', { word: 'Running', tone: 'info' }],
    ['start', 'running', { word: 'Running', tone: 'info' }],
    ['qualification', 'pass', { word: 'Pass', tone: 'pass' }],
    ['experiment', 'fail', { word: 'Failed', tone: 'fail' }],
    ['qualification', 'error', { word: 'Error', tone: 'fail' }],
    ['start', 'unknown', { word: 'Finished', tone: 'neutral' }],
    ['live', 'unknown', { word: 'Finished', tone: 'neutral' }],
    ['qualification', 'unknown', { word: 'Not verified', tone: 'warning' }],
    ['experiment', 'unknown', { word: 'Not verified', tone: 'warning' }],
    ['experiment', 'cancelled', { word: 'cancelled', tone: 'neutral' }],
  ])('%s run with status %s', (kind, status, expected) => {
    expect(runBadge({ kind, status })).toEqual(expected)
  })
})

describe('the badge of a run that did not end by itself', () => {
  it.each([
    ['start', 'STOPPED', 'Stopped', 'neutral'], ['start', 'LIMIT', 'Time limit', 'warning'], ['start', 'STORAGE', 'Storage full', 'warning'],
    ['start', 'DISK', 'Disk full', 'warning'], ['start', 'MEMORY', 'Out of memory', 'warning'], ['start', 'OUTPUT', 'Output limit', 'warning'],
    ['start', 'INTERRUPTED', 'Interrupted', 'warning'], ['start', 'CRASHED', 'Error', 'fail'],
    ['live', 'STOPPED', 'Finished', 'neutral'], ['live', 'UNATTENDED', 'Finished', 'neutral'], ['live', 'LIMIT', 'Time limit', 'warning'],
    ['start', undefined, 'Finished', 'neutral'],
  ] as const)('%s with %s: %s', (kind, code, word, tone) => { expect(endedBadge({ kind, status: 'unknown' }, code)).toEqual({ word, tone }) })
})

it.each([[10e9, '10 s'], [1200e9, '1200 s'], [1.5e9, '1.5 s'], [1e6, '0.001 s'], [1e15, '1000000 s']])('a chip time of %s ns is %s', (ns, text) => { expect(chipSecondsText(ns)).toBe(text) })

describe('evidence line', () => {
  it.each([
    ['qualification', 'Qualification run'],
    ['experiment', 'Experiment. Ineligible for qualification.'],
    ['start', 'Not evidence. Does not count toward manufacturing.'],
    ['live', 'Not evidence. Does not count toward manufacturing.'],
  ])('%s', (kind, expected) => {
    expect(evidenceLine(kind)).toBe(expected)
  })
})

describe('clock', () => {
  it.each([
    [0, '0:00'],
    [34000, '0:34'],
    [60000, '1:00'],
    [61000, '1:01'],
  ])('%i ms', (ms, expected) => {
    expect(clock(ms)).toBe(expected)
  })
})

describe('session end', () => {
  const session = (detail: string, elapsed_ms?: number) => ({ kind: 'live', checks: [{ kind: 'session', detail, elapsed_ms }] })

  it.each([
    ['stopped', 'Switched off after 0:34.'],
    ['limit', 'Switched off after 0:34 by the time limit.'],
    ['unattended', 'Switched off because the page was closed.'],
    ['pin-limit', 'Switched off: the firmware did more than the Lab can record.'],
    ['output-limit', 'Switched off: the firmware printed more than 1 MiB.'],
    ['other', ''],
  ])('reason %s with times', (detail, expected) => {
    expect(sessionEnd(session(detail, 34000))).toBe(expected)
  })

  it.each([
    ['stopped', 'Switched off before it started.'],
    ['limit', 'Switched off after 1:00 by the time limit.'],
    ['unattended', 'Switched off because the page was closed.'],
  ])('reason %s without times', (detail, expected) => {
    expect(sessionEnd(session(detail))).toBe(expected)
  })

  it('uses a recorded zero duration', () => {
    expect(sessionEnd(session('stopped', 0))).toBe('Switched off after 0:00.')
  })

  it('is empty for a run that is not live or has no session check', () => {
    expect(sessionEnd({ kind: 'experiment', checks: [{ kind: 'session', detail: 'stopped' }] })).toBe('')
    expect(sessionEnd({ kind: 'live', checks: [{ kind: 'other', detail: 'stopped' }] })).toBe('')
  })
})

describe('is new', () => {
  it.each([
    ['later than seen', '2026-12-23T12:05:00Z', '2026-12-23T12:00:00Z', false, true],
    ['earlier than seen', '2026-12-23T11:55:00Z', '2026-12-23T12:00:00Z', false, false],
    ['seen missing', '2026-12-23T11:55:00Z', undefined, false, true],
    ['started in this visit', '2026-12-23T12:05:00Z', '2026-12-23T12:00:00Z', true, false],
  ])('%s', (_label, finished, seen, startedHere, expected) => {
    expect(isNew(finished, seen, startedHere)).toBe(expected)
  })
})

describe('relative time', () => {
  it.each([
    ['no time', null, ''],
    ['ten seconds ago', '2026-12-23T11:59:50', 'just now'],
    ['twenty minutes ago', '2026-12-23T11:40:00', '20 min ago'],
    ['three hours ago', '2026-12-23T09:00:00', '3 h ago'],
    ['the day before', '2026-12-22T11:00:00', 'Yesterday'],
    ['five days ago', '2026-12-18T12:00:00', new Date('2026-12-18T12:00:00').toLocaleDateString()],
  ])('%s', (_label, iso, expected) => {
    expect(relativeTime(iso, NOW)).toBe(expected)
  })
})

describe('the time in the head of a record', () => {
  const at = (minute: number) => new Date(NOW.getTime() - minute * 60_000).toISOString()
  it.each([
    [{ submitted: at(9), started: at(8), finished: at(4) }, 'Ended 4 min ago'],
    [{ submitted: at(9), started: at(8), finished: null }, 'Started 8 min ago'],
    [{ submitted: at(9), started: null, finished: null }, 'Added 9 min ago'],
    [{ submitted: at(2000), started: at(1999), finished: at(1500) }, 'Ended yesterday'],
  ])('says what it means: %#', (times, expected) => { expect(lastStep(times, NOW)?.text).toBe(expected) })
  it('is left out while none is known', () => {
    expect(lastStep(undefined, NOW)).toBeNull()
    expect(lastStep({ submitted: null, started: null, finished: null }, NOW)).toBeNull()
  })
})
