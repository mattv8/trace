import { describe, expect, test } from 'vitest'
import { acceptsSourceLabel, formatAcceptsList, requiredByLabel } from './engineeringReview'
import {
  changeLines, changesLead, closeHint, closing, findingText, groupOf, httpsSource, itemHeadline, itemName, itemTag, limitsText,
  kicadPart, packagePart, reviewGroups, reviewPart, shownItem, stageForKey, whySentence,
} from './engineeringReview'
import type { ProjectReview, ReviewItem } from './engineeringReview'
import type { PackageView } from './package'

const item = (changes: Partial<ReviewItem> = {}): ReviewItem => ({
  id: 'rule', label: 'Rule', state: 'open', why: 'missing', refusal: null, resolution: null,
  history_complete: true, accepts: ['measurement'], limits: null, reopens: true, required: false,
  disposition: null, findings: [], record: null, ...changes,
})
const review = (items: ReviewItem[] = []): ProjectReview => ({
  revision: 'rev', items, handoff: '', kicad: { state: 'clean', erc: 0, drc: 0, parity: 0, problems: [], job_id: 'job', finished_at: null },
  package: { state: 'not_run', output: null, firmware: null, steps: [], blockers: [], job_id: null, finished_at: null },
})
const resolution = { revision: '123456789012345', same_text: true, changes: { added: ['U1'], removed: ['R1'], changed: [], other: ['width', 'height', 'simulation'], generated: false } }

test.each([
  [{ project_required: true, profile_required: null }, ' A project rule requires it before export. The package profile is checked at the first export.', 'Project rule'],
  [{ project_required: true, profile_required: false }, ' A project rule requires it before export.', 'Project rule'],
  [{ project_required: true, profile_required: true }, ' A project rule and the release package require it.', 'Project rule and release package'],
  [{ profile_required: true }, ' The release package requires it.', 'Release package'],
  [{}, ' The release package requires it.', 'Release package'],
] as const)('describes requirement sources in every closing path', (source, sentence, label) => {
  const required = item({ required: true, ...source })
  expect(requiredByLabel(required)).toBe(label)
  expect(closing(required)?.text).toContain(sentence)
  expect(closing({ ...required, accepts: null })?.text).toContain(sentence)
  expect(closing({ ...required, disposition: { needs: 'built-board', responsible: '', action: '' } })?.text).toContain(sentence)
})

test('adds no requirement sentence to an item that nothing requires', () => {
  expect(closing(item({ accepts: null, reopens: false }))?.text).not.toMatch(/require/)
  expect(closing(item({ project_required: true, profile_required: true }))?.text).not.toMatch(/require/)
})

test('formats evidence categories and their sources', () => {
  expect(formatAcceptsList(['decision', 'measurement'])).toBe('A decision or a measurement')
  expect(formatAcceptsList([])).toBe('')
  expect(['project_rule', 'circuit_model', 'built_in', 'profile', 'other_source'].map(acceptsSourceLabel))
    .toEqual(['Project rule', 'Circuit model', 'Built-in rule', 'Package profile', 'Other source'])
})

describe('review grouping and item presentation', () => {
  test('groups built-board work and distinguishes first article archives', () => {
    const row = item({ disposition: { needs: 'built-board', responsible: 'Lee', action: 'Measure', limit: '50 mV' } })
    expect(reviewGroups([row])[0].heading).toBe('Needs the built board')
    expect(packagePart({ state: 'eligible', release: 'first_article', summary: '', jobId: '', steps: [],
      blockers: [], submissionFiles: ['pcbway-first-article.zip'], reviewFiles: [] }, { blockerCount: 0 }).output).toBe('first article')
  })
  test.each([
    ['measurement', 'Needs a measurement'], ['vendor', 'Needs a vendor answer'], ['owner', 'Needs the project owner'],
    ['review', 'Needs a reviewer'], ['design', 'Needs a design change'], ['software', 'Needs a software change'],
  ] as const)('groups %s by responsibility', (needs, heading) => {
    const entry = item({ disposition: { needs, responsible: 'Agent', action: 'Do it' } })
    expect(reviewGroups([entry])[0].heading).toBe(heading)
    expect(itemHeadline(entry)).toBe('Do it')
  })
  test('groups unresolved, check and resolved items, sorting errors first', () => {
    const a = item(), b = item({ id: 'error', findings: [{ severity: 'error', code: 'x', message: 'Bad', accepted: false }] })
    const check = item({ id: 'finding:x', findings: [{ severity: 'warning', code: 'x', message: 'Bad', accepted: false }] })
    const done = item({ id: 'done', state: 'resolved' })
    expect([groupOf(a), groupOf(check), groupOf(done)]).toEqual(['unassigned', 'design', 'resolved'])
    expect(reviewGroups([a, b]).at(0)?.items).toEqual([b, a])
    expect(shownItem([a, b], null)).toBe(b)
    expect(shownItem([a, b], 'rule')).toBe(a)
    expect(itemName(check)).toBe('x')
    expect(itemHeadline(check)).toBe('Bad')
    expect(itemHeadline(item({ record: { category: 'task', text: 'First. Second.', source: null } }))).toBe('First.')
    expect(itemHeadline(done)).toBe('Rule')
  })
  test.each([
    ['reopened', 'Reopened'], ['refused', 'Not accepted'], ['missing', 'No record'],
  ] as const)('tags %s', (why, word) => expect(itemTag(item({ why }))?.word).toBe(word))
  test('tags a resolved record changed since and limits reference lists', () => {
    const entry = item({ state: 'resolved', why: null, resolution: { ...resolution, changes: { ...resolution.changes, added: Array.from({ length: 15 }, (_, i) => `U${i}`) } } })
    expect(itemTag(entry)?.word).toBe('Changed since')
    expect(changeLines(entry)).toEqual([
      { label: 'Added', refs: Array.from({ length: 12 }, (_, i) => `U${i}`), more: 3, isOnBoard: true, text: '' },
      { label: 'Removed', refs: ['R1'], more: 0, isOnBoard: false, text: '' },
      { label: 'Also', refs: [], more: 0, isOnBoard: false, text: 'Board size, simulation' },
    ])
    expect(changesLead(entry)).toBe('Changed since then:')
  })
  test('names changes to chips without firmware', () => {
    const entry = item({ resolution: { ...resolution, changes: { ...resolution.changes, other: ['routing', 'simulation', 'non_programmable'] } } })
    expect(changeLines(entry).find(line => line.label === 'Also')?.text).toBe('Routing, simulation, chips without firmware')
  })
})

describe('review explanation', () => {
  test('requires a sourced passing physical measurement and preserves rule limits', () => {
    const built = item({ accepts: null, reopens: false,
      disposition: { needs: 'built-board', responsible: 'Lee', action: 'Measure', limit: '50 mV' } })
    const failed = item({ accepts: ['measurement'], limits: { max_voltage_v: 5, max_current_a: 0.5 },
      record: { category: 'measurement', text: 'Failed', source: 'scope', result: 'fail' } })
    for (const entry of [built, failed]) {
      const result = closing(entry)!
      expect(result.isUnruled).toBe(false)
      expect(result.text).toContain('physical measurement with a source')
      expect(result.text).toContain('explicit pass or fail')
      expect(result.text).toContain('must be a pass')
    }
    expect(closing(failed)?.text).toContain('next one needs a new source')
    expect(closing(failed)?.text).toContain('5 V and 0.5 A')
    expect(closing(built)?.text).not.toContain('next one needs a new source')
  })
  test.each([
    [item({ why: 'not_resolved' }), 'This item has a record, but nobody has resolved it yet.'],
    [item({ why: 'not_resolved', history_complete: false }), 'This item has a record, but part of its history could not be read. An earlier resolution may be missing here.'],
    [item(), 'A check asks for a record, and there is none yet.'],
    [item({ why: 'refused', refusal: 'only a measurement resolves it' }), 'The record is marked as resolved, but it does not count: only a measurement resolves it.'],
    [item({ why: 'finding' }), 'A design check reported this.'],
  ])('explains an open record', (entry, text) => expect(whySentence(entry).before).toBe(text))
  test('explains the revision and source of a reopened or resolved item', () => {
    expect(whySentence(item({ why: 'reopened', resolution }))).toEqual({ before: 'Last resolved in revision ', revision: '123456789012', after: ' with the same text and source.' })
    expect(whySentence(item({ why: 'reopened', resolution: { ...resolution, same_text: false } })).after).toBe(' with a different text or source.')
    expect(whySentence(item({ state: 'resolved', why: null, resolution }))).toEqual({ before: 'Resolved in revision ', revision: '123456789012', after: '.' })
  })
  test('describes unchanged and generated-only revisions', () => {
    const changes = { added: [], removed: [], changed: [], other: [], generated: false }
    const entry = item({ why: 'reopened', resolution: { ...resolution, changes } })
    expect(changesLead(entry)).toBe('The design has not changed since then.')
    expect(changeLines(item({ ...entry, resolution: { ...resolution, changes: { ...changes, generated: true } } }))).toMatchObject([{ label: 'Also', text: 'Generated KiCad files' }])
  })
  test.each([
    [item({ accepts: [] }), 'No record can close this. Change the design, then run the checks again.'],
    [item({ accepts: null, reopens: false }), 'Any kind of evidence can close this. No rule limits the record, and Trace does not reopen it when the design changes.'],
    [item({ accepts: null, required: true, reopens: false }), 'Any record with a source. The release package requires it.'],
    [item({ accepts: null, reopens: true }), 'Any record with a source. Trace reopens it when the design changes.'],
    [item({ reopens: false }), 'Only a measurement.'],
    [item({ accepts: ['datasheet', 'decision'], reopens: false }), 'Only a datasheet or a decision.'],
    [item({ limits: { max_voltage_v: 48, max_current_a: 0.5 }, required: true, reopens: false }), 'Only a measurement, within 48 V and 0.5 A. The release package requires it.'],
  ])('describes what closes a record', (entry, text) => expect(closing(entry)?.text).toBe(text))
  test.each([
    ['a check finding', item({ id: 'finding:x', accepts: null }), 'Closes with a design fix'],
    ['no accepted record', item({ accepts: [] }), 'Closes with a design fix'],
    ['no rule', item({ accepts: null, reopens: false }), 'Closes with a sourced record'],
    ['a required record of any kind', item({ accepts: null, required: true }), 'Closes with a sourced record'],
    ['a measurement rule', item(), 'Closes with a physical measurement'],
    ['an assigned measurement', item({ accepts: null, reopens: false, disposition: { needs: 'measurement', responsible: 'Lee', action: 'Measure' } }), 'Closes with a physical measurement'],
    ['the built board', item({ accepts: null, disposition: { needs: 'built-board', responsible: 'Lee', action: 'Measure' } }), 'Closes with a physical measurement'],
    ['a decision rule', item({ accepts: ['decision'] }), 'Closes with a sourced decision'],
  ])('hints in one line how %s closes', (_name, entry, hint) => expect(closeHint(entry)).toBe(hint))
  test.each([
    [null, ''], [{ max_voltage_v: null, max_current_a: null }, ''], [{ max_voltage_v: 0, max_current_a: null }, '0 V'],
    [{ max_voltage_v: null, max_current_a: 0.5 }, '0.5 A'], [{ max_voltage_v: 48, max_current_a: 0.5 }, '48 V and 0.5 A'],
  ])('words the limits %j', (limits, text) => expect(limitsText(item({ limits }))).toBe(text))
  test('replaces repeated record text and accepts only single HTTPS addresses', () => {
    const record = { category: 'task', text: 'Repeat', source: null }
    expect(findingText(item({ record }), { severity: 'warning', code: 'x', message: 'Repeat', accepted: false })).toBe('The record below is open.')
    expect(httpsSource('https://example.org/a')).toBe('https://example.org/a')
    expect(httpsSource('https://example.org/a and b')).toBeNull()
    expect(httpsSource('http://example.org')).toBeNull()
    expect(httpsSource('https:example.org/data')).toBeNull()
    expect(httpsSource('https://')).toBeNull()
  })
})

describe('summary parts', () => {
  const now = new Date('2026-01-01T12:00:00Z')
  const noFindings = { findingCount: 0, errorFindingCount: 0 }
  test('represents loading, failure and running', () => {
    expect(kicadPart({ review: null, status: 'loading', running: false, now, ...noFindings }).word).toBe('Loading…')
    expect(kicadPart({ review: null, status: 'error', running: false, now, ...noFindings }).word).toBe('Unknown')
    expect(kicadPart({ review: null, status: 'loading', running: true, now, ...noFindings }).word).toBe('Running…')
    expect(reviewPart(null, 'error').word).toBe('Unknown')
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
    [{ state: 'blocked' }, {}, 'Locked'], [{ state: 'idle' }, { blockerCount: 1, awaitsApproval: true }, 'Locked'],
    [{ state: 'stale' }, { awaitsApproval: true }, 'Post-build sign-off'], [{ state: 'idle' }, {}, 'Ready to build'], [{ state: 'stale' }, {}, 'Ready to build'],
  ] as const)('names the package status %#', (view, progress, word) => {
    const base: PackageView = { state: 'idle', summary: '', jobId: '', blockers: [], reviewFiles: [], submissionFiles: [], steps: [] }
    expect(packagePart({ ...base, ...view }, { blockerCount: 0, ...progress }).word).toBe(word)
  })
  test('reports the actual termination without claiming checks are clean', () => {
    const data = review()
    data.kicad = { ...data.kicad, state: 'unknown', termination: { kind: 'signal', signal: 9, step: 'parity.json', transient: true } }
    expect(kicadPart({ review: data, status: 'ready', running: false, now, ...noFindings })).toMatchObject({ word: 'Unknown', details: ['KiCad stopped: signal 9', 'ERC, DRC and parity not known'] })
  })
  test('represents open, resolved, empty and unassigned reviews', () => {
    expect(reviewPart(review([item()]), 'ready')).toMatchObject({ word: '1 open', details: ['0 resolved', '1 not assigned'] })
    expect(reviewPart(review([item({ id: 'finding:x' })]), 'ready').details).toEqual(['0 resolved', 'All assigned'])
    expect(reviewPart(review([item({ state: 'resolved' })]), 'ready').word).toBe('All resolved')
    expect(reviewPart(review(), 'ready').word).toBe('Nothing to review')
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
  })
})

test.each([
  ['kicad', 'ArrowRight', 'review'], ['package', 'ArrowRight', 'kicad'], ['kicad', 'ArrowLeft', 'package'],
  ['kicad', 'ArrowDown', 'review'], ['kicad', 'ArrowUp', 'package'],
  ['review', 'Home', 'kicad'], ['review', 'End', 'package'], ['review', 'Enter', null],
] as const)('moves from the %s stage with %s', (stage, key, next) => expect(stageForKey(stage, key)).toBe(next))

test('counts only skipped steps that leave a gap in the package', () => {
  const skipped = (id: 'firmware' | 'submission_package' | 'simulation') => ({ id, label: '', status: 'skipped' as const, detail: '' })
  const view: PackageView = { state: 'blocked', summary: '', jobId: '', blockers: [], reviewFiles: [], submissionFiles: [], steps: [skipped('firmware'), skipped('submission_package')] }
  expect(packagePart(view, { blockerCount: 0 }).details).toEqual([])
  expect(packagePart({ ...view, steps: [...view.steps, skipped('simulation')] }, { blockerCount: 0 }).details).toEqual(['1 step not run'])
})
