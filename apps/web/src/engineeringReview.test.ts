import { describe, expect, test } from 'vitest'
import { acceptsSourceLabel, formatAcceptsList, httpsSource, kicadPart, packagePart, requiredByLabel, stageForKey } from './engineeringReview'
import type { ProjectReview, ReviewItem } from './engineeringReview'
import type { PackageView } from './package'

const review = (): ProjectReview => ({
  revision: 'rev', items: [], handoff: '', kicad: { state: 'clean', erc: 0, drc: 0, parity: 0, problems: [], job_id: 'job', finished_at: null },
  package: { state: 'not_run', output: null, firmware: null, steps: [], blockers: [], job_id: null, finished_at: null },
})

test('formats requirement categories and origins', () => {
  expect(formatAcceptsList(['decision', 'measurement'])).toBe('A decision or a measurement')
  expect(formatAcceptsList([])).toBe('')
  expect(['project_rule', 'circuit_model', 'built_in', 'profile', 'other_source'].map(acceptsSourceLabel))
    .toEqual(['Project rule', 'Circuit model', 'Built-in rule', 'Package profile', 'Other source'])
  expect(requiredByLabel({ project_required: true, profile_required: null } as ReviewItem)).toBe('Project rule')
  expect(requiredByLabel({ project_required: true, profile_required: true } as ReviewItem)).toBe('Project rule and package profile')
  expect(requiredByLabel({ profile_required: true } as ReviewItem)).toBe('Package profile')
  expect(requiredByLabel({} as ReviewItem)).toBe('Rule not specified')
})

test('recognizes a first article archive without a release field', () => {
  const view: PackageView = { state: 'eligible', summary: '', jobId: '', steps: [], blockers: [], submissionFiles: ['manufacturing-first-article.zip'], reviewFiles: [] }
  expect(packagePart(view, { blockerCount: 0 }).output).toBe('first article')
})

test('only accepts absolute HTTPS sources', () => {
  expect(httpsSource('https://example.org/a')).toBe('https://example.org/a')
  for (const source of [null, 'http://example.org', 'https:example.org/data', 'https://', 'https://example.org/a and b']) {
    expect(httpsSource(source)).toBeNull()
  }
})

describe('summary parts', () => {
  const now = new Date('2026-01-01T12:00:00Z')
  const noFindings = { findingCount: 0, errorFindingCount: 0 }
  test('represents loading, failure and running', () => {
    expect(kicadPart({ review: null, status: 'loading', running: false, now, ...noFindings }).word).toBe('Loading…')
    expect(kicadPart({ review: null, status: 'error', running: false, now, ...noFindings }).word).toBe('Unknown')
    expect(kicadPart({ review: null, status: 'loading', running: true, now, ...noFindings }).word).toBe('Running…')
    expect(packagePart(null, { blockerCount: 0 }).word).toBe('Loading…')
  })
  test('represents clean, findings, not run and unknown checks', () => {
    const data = review()
    expect(kicadPart({ review: data, status: 'ready', running: false, now, ...noFindings })).toMatchObject({ word: 'Clean', details: ['ERC 0', 'DRC 0', 'Parity 0'] })
    data.kicad = { ...data.kicad, state: 'findings', erc: 1, drc: 2 }
    expect(kicadPart({ review: data, status: 'ready', running: false, now, ...noFindings })).toMatchObject({ word: '3 findings' })
    data.kicad = { ...data.kicad, state: 'unknown', job_id: null }
    expect(kicadPart({ review: data, status: 'ready', running: false, now, ...noFindings }).word).toBe('Not run')
    data.kicad.problems = ['Failed']
    expect(kicadPart({ review: data, status: 'ready', running: false, now, ...noFindings })).toMatchObject({ word: 'Unknown', details: ['Failed'] })
    data.kicad = { ...data.kicad, state: 'clean', finished_at: '2026-01-01T10:00:00Z' }
    expect(kicadPart({ review: data, status: 'ready', running: false, now, ...noFindings })).toMatchObject({ word: 'Clean', details: expect.arrayContaining(['2 h ago']) })
  })
  test('never calls checks clean above a design error', () => {
    const part = (findingCount: number, errorFindingCount: number, data = review()) => kicadPart({ review: data, status: 'ready', running: false, now, findingCount, errorFindingCount })
    expect(part(3, 1)).toMatchObject({ tone: 'fail', word: '1 error', details: expect.arrayContaining(['3 design findings']) })
    expect(part(2, 2).word).toBe('2 errors')
    expect(part(1, 0)).toMatchObject({ tone: 'pass', word: 'Clean', details: expect.arrayContaining(['1 design finding']) })
    const notRun = review()
    notRun.kicad = { ...notRun.kicad, state: 'unknown', job_id: null }
    expect(part(2, 1, notRun)).toMatchObject({ word: 'Not run', details: expect.arrayContaining(['2 findings listed']) })
  })
  test.each([
    [{ state: 'eligible' }, {}, 'Ready'], [{ state: 'eligible', checkingFirmware: true }, {}, 'Checking…'],
    [{ state: 'running' }, {}, 'Building…'], [{ state: 'eligible' }, { isStarting: true }, 'Building…'],
    [{ state: 'blocked' }, {}, 'Locked'], [{ state: 'idle' }, { blockerCount: 1 }, 'Locked'],
    [{ state: 'idle' }, {}, 'Ready to build'], [{ state: 'stale' }, {}, 'Ready to build'],
  ] as const)('names the package status %#', (view, progress, word) => {
    const base: PackageView = { state: 'idle', summary: '', jobId: '', blockers: [], reviewFiles: [], submissionFiles: [], steps: [] }
    expect(packagePart({ ...base, ...view }, { blockerCount: 0, ...progress }).word).toBe(word)
  })
  test('reports the actual termination without claiming checks are clean', () => {
    const data = review()
    data.kicad = { ...data.kicad, state: 'unknown', termination: { kind: 'signal', signal: 9, step: 'parity.json', transient: true } }
    expect(kicadPart({ review: data, status: 'ready', running: false, now, ...noFindings })).toMatchObject({ word: 'Unknown', details: ['KiCad stopped: signal 9', 'ERC, DRC and parity not known'] })
  })
  test('represents package state, output and failed gates', () => {
    const view: PackageView = { state: 'blocked', summary: '', jobId: '', blockers: [], reviewFiles: ['x'], submissionFiles: [], steps: [
      { id: 'checks', label: '', status: 'pass', detail: '' }, { id: 'firmware', label: '', status: 'exception', detail: '' }, { id: 'simulation', label: '', status: 'fail', detail: '' },
    ] }
    expect(packagePart(view, { blockerCount: 0 })).toMatchObject({ word: 'Locked', output: null, details: [] })
    expect(packagePart({ ...view, state: 'eligible', submissionFiles: ['output.zip'], steps: view.steps.slice(0, 2) }, { blockerCount: 0 })).toMatchObject({ word: 'Ready', output: 'submission', details: [] })
    const queued = view.steps.map(step => ({ ...step, status: 'queued' as const }))
    expect(packagePart({ ...view, state: 'running', steps: queued }, { blockerCount: 0 })).toMatchObject({ word: 'Building…', details: [] })
    expect(packagePart({ ...view, state: 'blocked', steps: queued }, { blockerCount: 0 })).toMatchObject({ details: [] })
    expect(packagePart({ ...view, steps: [{ ...view.steps[2], status: 'skipped' }] }, { blockerCount: 1 }).details).toEqual(['1 blocker', '1 step not run'])
    const actions = [1, 2, 3].map(number => ({ step: 'checks' as const, code: `x${number}`, action: 'Fix', count: 1 }))
    expect(packagePart({ ...view, actions }, { blockerCount: 2 }).details).toEqual(['2 blockers'])
    expect(packagePart({ ...view, state: 'eligible', release: 'first_article', submissionFiles: ['manufacturing-first-article.zip'] }, { blockerCount: 0 }).output).toBe('first article')
  })
})

test.each([
  ['kicad', 'ArrowRight', 'package'], ['package', 'ArrowRight', 'kicad'], ['kicad', 'ArrowLeft', 'package'],
  ['kicad', 'ArrowDown', 'package'], ['kicad', 'ArrowUp', 'package'],
  ['review', 'Home', 'kicad'], ['review', 'End', 'package'], ['review', 'Enter', null],
] as const)('moves from the %s stage with %s', (stage, key, next) => expect(stageForKey(stage, key)).toBe(next))

test('counts only skipped steps that leave a gap in the package', () => {
  const skipped = (id: 'firmware' | 'submission_package' | 'simulation') => ({ id, label: '', status: 'skipped' as const, detail: '' })
  const view: PackageView = { state: 'blocked', summary: '', jobId: '', blockers: [], reviewFiles: [], submissionFiles: [], steps: [skipped('firmware'), skipped('submission_package')] }
  expect(packagePart(view, { blockerCount: 0 }).details).toEqual([])
  expect(packagePart({ ...view, steps: [...view.steps, skipped('simulation')] }, { blockerCount: 0 }).details).toEqual(['1 step not run'])
})
