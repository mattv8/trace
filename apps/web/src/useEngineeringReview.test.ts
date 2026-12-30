import { expect, test, vi } from 'vitest'
import type { ProjectReview } from './engineeringReview'
import type { Project, Job } from './types'
import { chosenFor, initialReviewLoad, loadEngineeringReview, reviewLoadKey, reviewLoadReducer } from './useEngineeringReview'

const result = (revision: string) => ({ revision } as ProjectReview)
const project = (jobs: Project['jobs'] = []): Project => ({
  name: 'board', revision: 'r1', jobs, findings: [], history: [], design: { name: '', width: 1, height: 1, layers: 2, components: [] },
})
const job = (overrides: Partial<Job> & Pick<Job, 'id'>): Job => ({ revision: 'r1', kind: 'checks', status: 'ready', findings: [], files: [], ...overrides })

test('reload key ignores the jobs of other revisions', () => {
  const checks = job({ id: 'checks' })
  const other = job({ id: 'other', revision: 'r2' })
  expect(reviewLoadKey(project([checks, other]), 0, 0)).toEqual(reviewLoadKey(project([checks]), 0, 0))
  expect(reviewLoadKey(project([checks]), 0, 0)).not.toEqual(reviewLoadKey(project([]), 0, 0))
})

test('reload key follows a package that finishes after the checks', () => {
  const checks = job({ id: 'checks' })
  const packageRun = job({ id: 'package', kind: 'manufacturing', status: 'running' })
  const before = reviewLoadKey(project([checks, packageRun]), 0, 0)
  const after = reviewLoadKey(project([checks, { ...packageRun, status: 'ready' }]), 0, 0)
  expect(after).not.toEqual(before)
})

test('reload key changes with a retry', () => {
  expect(reviewLoadKey(project([job({ id: 'checks' })]), 1, 0)).not.toEqual(reviewLoadKey(project([job({ id: 'checks' })]), 0, 0))
})

test('reload key changes with each visit to Checks', () => {
  const board = project([job({ id: 'checks' })])
  expect(reviewLoadKey(board, 0, 1)).not.toEqual(reviewLoadKey(board, 0, 0))
  expect(reviewLoadKey(board, 0, 1)).not.toEqual(reviewLoadKey(board, 1, 0))
})

test('the chosen item belongs to its project only', () => {
  expect(chosenFor({ name: 'board', id: 'pin-review' }, 'board')).toBe('pin-review')
  expect(chosenFor({ name: 'board', id: 'pin-review' }, 'other')).toBeNull()
  expect(chosenFor(null, 'board')).toBeNull()
})

test('a same-revision reload retains the last review and a new scope clears it', () => {
  const loading = reviewLoadReducer(initialReviewLoad, { type: 'loading', name: 'board', revision: 'r1' })
  const ready = reviewLoadReducer(loading, { type: 'loaded', name: 'board', revision: 'r1', review: result('r1') })
  expect(reviewLoadReducer(ready, { type: 'loading', name: 'board', revision: 'r1' })).toEqual(ready)
  expect(reviewLoadReducer(ready, { type: 'loading', name: 'board', revision: 'r2' })).toMatchObject({ status: 'loading', review: null })
  expect(reviewLoadReducer(ready, { type: 'failed', name: 'board', revision: 'r1' })).toMatchObject({ status: 'error', review: null })
  const other = reviewLoadReducer(ready, { type: 'loading', name: 'board', revision: 'r2' })
  expect(reviewLoadReducer(other, { type: 'loaded', name: 'board', revision: 'r1', review: result('r1') })).toEqual(other)
  expect(reviewLoadReducer(other, { type: 'failed', name: 'board', revision: 'r1' })).toEqual(other)
})

test('a response for a different revision is an error, decided in one place', async () => {
  const dispatch = vi.fn()
  await loadEngineeringReview({ projectReview: vi.fn().mockResolvedValue(result('r2')) }, 'board', 'r1', new AbortController().signal, dispatch)
  expect(dispatch.mock.calls.map(call => call[0].type)).toEqual(['loading', 'loaded'])
  const loading = reviewLoadReducer(initialReviewLoad, { type: 'loading', name: 'board', revision: 'r1' })
  expect(reviewLoadReducer(loading, dispatch.mock.lastCall?.[0])).toMatchObject({ status: 'error', review: null })
})

test('publishes the requested revision when loading succeeds', async () => {
  const dispatch = vi.fn()
  const answer = result('r1')
  await loadEngineeringReview({ projectReview: vi.fn().mockResolvedValue(answer) }, 'board', 'r1', new AbortController().signal, dispatch)
  expect(dispatch.mock.calls.map(call => call[0].type)).toEqual(['loading', 'loaded'])
  expect(dispatch.mock.lastCall?.[0]).toMatchObject({ name: 'board', revision: 'r1', review: answer })
})

test('does not publish a response or error after abort', async () => {
  const controller = new AbortController()
  const dispatch = vi.fn()
  let finish!: (review: ProjectReview) => void
  const promise = loadEngineeringReview({ projectReview: () => new Promise(resolve => { finish = resolve }) }, 'board', 'r1', controller.signal, dispatch)
  controller.abort()
  finish(result('r1'))
  await promise
  expect(dispatch.mock.calls.map(call => call[0].type)).toEqual(['loading'])
})

test('does not publish an error after abort', async () => {
  const controller = new AbortController()
  const dispatch = vi.fn()
  let reject!: (reason: Error) => void
  const promise = loadEngineeringReview({ projectReview: () => new Promise((_, fail) => { reject = fail }) }, 'board', 'r1', controller.signal, dispatch)
  controller.abort()
  reject(new Error('cancelled'))
  await promise
  expect(dispatch.mock.calls.map(call => call[0].type)).toEqual(['loading'])
})

test('reports a load error only to the review state', async () => {
  const dispatch = vi.fn()
  await loadEngineeringReview({ projectReview: vi.fn().mockRejectedValue(new Error('offline')) }, 'board', 'r1', new AbortController().signal, dispatch)
  expect(dispatch.mock.calls.map(call => call[0].type)).toEqual(['loading', 'failed'])
})
