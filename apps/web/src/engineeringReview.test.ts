import { describe, expect, test } from 'vitest'
import {
  changeLines, changesLead, closing, findingText, groupOf, httpsSource, itemHeadline, itemName, itemTag,
  kicadPart, packagePart, reviewGroups, reviewPart, shownItem, whySentence,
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

describe('review grouping and item presentation', () => {
  test('groups built-board work and distinguishes first article archives', () => {
    const row = item({ disposition: { needs: 'built-board', responsible: 'Lee', action: 'Measure', limit: '50 mV' } })
    expect(reviewGroups([row])[0].heading).toBe('Needs the built board')
    expect(packagePart({ state: 'eligible', release: 'first_article', summary: '', jobId: '', steps: [],
      blockers: [], submissionFiles: ['pcbway-first-article.zip'], reviewFiles: [] }).output).toBe('first article')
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
      expect(result.text).toContain('sourced physical measurement')
      expect(result.text).toContain('explicit pass/fail')
      expect(result.text).toContain('passing result')
    }
    expect(closing(failed)?.text).toContain('new source')
    expect(closing(failed)?.text).toContain('5 V and 0.5 A')
    expect(closing(built)?.text).not.toContain('new source')
  })
  test.each([
    [item({ why: 'not_resolved' }), 'Recorded, never resolved.'],
    [item({ why: 'not_resolved', history_complete: false }), 'Recorded. Part of the history could not be read, so an earlier resolution may be missing here.'],
    [item(), 'No record yet. The checks ask for one.'],
    [item({ why: 'refused', refusal: 'only a measurement resolves it' }), 'The record is resolved, but it does not count: only a measurement resolves it.'],
    [item({ why: 'finding' }), 'Raised by a check on the design.'],
  ])('explains an open record', (entry, text) => expect(whySentence(entry).before).toBe(text))
  test('explains the revision and source of a reopened or resolved item', () => {
    expect(whySentence(item({ why: 'reopened', resolution }))).toEqual({ before: 'Last resolved in ', revision: '123456789012', after: ' with the same text and source.' })
    expect(whySentence(item({ why: 'reopened', resolution: { ...resolution, same_text: false } })).after).toBe(' with another text or source.')
    expect(whySentence(item({ state: 'resolved', why: null, resolution }))).toEqual({ before: 'Resolved in ', revision: '123456789012', after: '.' })
  })
  test('describes unchanged and generated-only revisions', () => {
    const changes = { added: [], removed: [], changed: [], other: [], generated: false }
    const entry = item({ why: 'reopened', resolution: { ...resolution, changes } })
    expect(changesLead(entry)).toBe('The design has not changed since then.')
    expect(changeLines(item({ ...entry, resolution: { ...resolution, changes: { ...changes, generated: true } } }))).toMatchObject([{ label: 'Also', text: 'Generated KiCad files' }])
  })
  test.each([
    [item({ accepts: [] }), 'No record can close this. Change the design, then run the checks again.'],
    [item({ accepts: null, reopens: false }), 'Any kind of evidence. No rule limits this record, and Trace does not reopen it when the design changes.'],
    [item({ accepts: null, required: true, reopens: false }), 'A sourced record. The package requires it.'],
    [item({ accepts: null, reopens: true }), 'A sourced record of any kind. Trace reopens it when the design changes.'],
    [item({ reopens: false }), 'Only a measurement.'],
    [item({ accepts: ['datasheet', 'decision'], reopens: false }), 'Only a datasheet or a decision.'],
    [item({ limits: { max_voltage_v: 48, max_current_a: 0.5 }, required: true, reopens: false }), 'Only a measurement, within 48 V and 0.5 A. The package requires it.'],
  ])('describes what closes a record', (entry, text) => expect(closing(entry)?.text).toBe(text))
  test('replaces repeated record text and accepts only single HTTPS addresses', () => {
    const record = { category: 'task', text: 'Repeat', source: null }
    expect(findingText(item({ record }), { severity: 'warning', code: 'x', message: 'Repeat', accepted: false })).toBe('The record below is open.')
    expect(httpsSource('https://example.org/a')).toBe('https://example.org/a')
    expect(httpsSource('https://example.org/a and b')).toBeNull()
    expect(httpsSource('http://example.org')).toBeNull()
  })
})

describe('summary parts', () => {
  const now = new Date('2026-01-01T12:00:00Z')
  test('represents loading, failure and running', () => {
    expect(kicadPart({ review: null, status: 'loading', running: false, now }).word).toBe('Loading…')
    expect(kicadPart({ review: null, status: 'error', running: false, now }).word).toBe('Unknown')
    expect(kicadPart({ review: null, status: 'loading', running: true, now }).word).toBe('Running…')
    expect(reviewPart(null, 'error').word).toBe('Unknown')
    expect(packagePart(null).word).toBe('Loading…')
  })
  test('represents clean, findings, not run and unknown checks', () => {
    const data = review()
    expect(kicadPart({ review: data, status: 'ready', running: false, now })).toMatchObject({ word: 'Clean', details: ['ERC 0', 'DRC 0', 'Parity 0'] })
    data.kicad = { ...data.kicad, state: 'findings', erc: 1, drc: 2 }
    expect(kicadPart({ review: data, status: 'ready', running: false, now })).toMatchObject({ word: '3 findings', showsFindings: true })
    data.kicad = { ...data.kicad, state: 'unknown', job_id: null }
    expect(kicadPart({ review: data, status: 'ready', running: false, now }).word).toBe('Not run')
    data.kicad.problems = ['Failed']
    expect(kicadPart({ review: data, status: 'ready', running: false, now })).toMatchObject({ word: 'Unknown', details: ['Failed'], showsFindings: true })
    data.kicad = { ...data.kicad, state: 'clean', finished_at: '2026-01-01T10:00:00Z' }
    expect(kicadPart({ review: data, status: 'ready', running: false, now })).toMatchObject({ word: 'Clean', showsFindings: true, details: expect.arrayContaining(['2 h ago']) })
  })
  test('reports the actual termination without claiming checks are clean', () => {
    const data = review()
    data.kicad = { ...data.kicad, state: 'unknown', termination: { kind: 'signal', signal: 9, step: 'parity.json', transient: true } }
    expect(kicadPart({ review: data, status: 'ready', running: false, now })).toMatchObject({ word: 'Unknown', showsFindings: false, details: ['KiCad stopped: signal 9', 'ERC, DRC and parity not known'] })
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
    expect(packagePart(view)).toMatchObject({ word: 'Blocked', output: 'review only', details: [] })
    expect(packagePart({ ...view, state: 'eligible', submissionFiles: ['output.zip'], steps: view.steps.slice(0, 2) })).toMatchObject({ word: 'Eligible', output: 'submission', details: [] })
    const queued = view.steps.map(step => ({ ...step, status: 'queued' as const }))
    expect(packagePart({ ...view, state: 'running', steps: queued })).toMatchObject({ word: 'Running', details: [] })
    expect(packagePart({ ...view, state: 'blocked', steps: queued })).toMatchObject({ details: [] })
    expect(packagePart({ ...view, actions: [{ code: 'x', action: 'Fix', step: 'checks', count: 1 }], steps: [{ ...view.steps[2], status: 'skipped' }] }).details).toEqual(['1 action', '1 not run'])
    expect(packagePart({ ...view, actions: [{ code: 'x', action: 'Fix', step: 'checks', count: 1 }], steps: queued }).details).toEqual(['1 action'])
  })
})
