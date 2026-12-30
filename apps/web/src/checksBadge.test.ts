import { describe, expect, it } from 'vitest'
import { checksActionBadge, defaultChecksStage } from './checksBadge'
import type { KicadSummary, ProjectReview, ReviewItem } from './engineeringReview'
import type { PackageView } from './package'
import type { Finding, GateBlocker } from './types'

type State = Parameters<typeof checksActionBadge>[0]

const item = (state: ReviewItem['state']): ReviewItem => ({
  id: 'supply', label: 'Supply', state, why: null, refusal: null, resolution: null, history_complete: true, accepts: null,
  limits: null, reopens: false, required: false, disposition: null, findings: [], record: null,
})
const review = (open: number, kicad: KicadSummary['state'] = 'clean'): State['review'] => ({
  status: 'ready',
  review: {
    revision: 'a'.repeat(32), kicad: { state: kicad, erc: 0, drc: 0, parity: 0, problems: [], job_id: null, finished_at: null },
    items: [item('resolved'), ...Array.from({ length: open }, () => item('open'))],
    package: { state: 'not_run', output: null, firmware: null, steps: [], blockers: [], job_id: null, finished_at: null }, handoff: '',
  } satisfies ProjectReview,
})
const unloaded = (status: State['review']['status']): State['review'] => ({ status, review: null })
const pkg = (state: PackageView['state'], blockers = 0): PackageView => ({
  state, summary: '', jobId: '', steps: [], submissionFiles: [], reviewFiles: [],
  blockers: Array.from({ length: blockers }, (): GateBlocker => ({ code: 'c', message: 'm', step: 'checks' })),
})
const findings = (...severities: Finding['severity'][]) => severities.map(severity => ({ finding: { severity, code: 'c', message: 'm' }, count: 3 }))

describe('checksActionBadge', () => {
  it.each<[string, State, ReturnType<typeof checksActionBadge>]>([
    ['one open item', { review: review(1), blockerCount: 0, groupedFindings: [] }, { count: 1, tone: 'warning', label: '1 open review item', noticeText: '1 open review item' }],
    ['open items before blockers, with an error', { review: review(2), blockerCount: 5, groupedFindings: findings('error') }, { count: 2, tone: 'warning', label: '2 open review items', noticeText: '2 open review items' }],
    ['release blockers before errors', { review: review(0), blockerCount: 1, groupedFindings: findings('error') }, { count: 1, tone: 'fail', label: '1 open release blocker', noticeText: '1 blocker' }],
    ['several release blockers', { review: review(0), blockerCount: 2, groupedFindings: [] }, { count: 2, tone: 'fail', label: '2 open release blockers', noticeText: '2 blockers' }],
    ['unique errors only', { review: review(0), blockerCount: 0, groupedFindings: findings('error', 'error', 'warning') }, { count: 2, tone: 'fail', label: '2 error findings', noticeText: '2 errors' }],
    ['loading: errors before blockers', { review: unloaded('loading'), blockerCount: 2, groupedFindings: findings('error') }, { count: 1, tone: 'fail', label: '1 error finding', noticeText: '1 error' }],
    ['loading: blockers', { review: unloaded('loading'), blockerCount: 2, groupedFindings: [] }, { count: 2, tone: 'fail', label: '2 open release blockers', noticeText: '2 blockers' }],
    ['loading: warnings keep banner height stable', { review: unloaded('loading'), blockerCount: 0, groupedFindings: findings('warning') }, { count: 1, tone: 'warning', label: '1 unique finding', noticeText: '1 finding' }],
    ['loading: nothing', { review: unloaded('loading'), blockerCount: 0, groupedFindings: [] }, null],
    ['failed review: warnings', { review: unloaded('error'), blockerCount: 0, groupedFindings: findings('warning') }, { count: 1, tone: 'warning', label: '1 unique finding', noticeText: '1 finding' }],
    ['failed review: errors', { review: unloaded('error'), blockerCount: 0, groupedFindings: findings('error', 'info') }, { count: 2, tone: 'fail', label: '2 unique findings', noticeText: '2 findings' }],
    ['failed review: nothing', { review: unloaded('error'), blockerCount: 2, groupedFindings: [] }, null],
  ])('%s', (_name, state, expected) => {
    expect(checksActionBadge(state)).toEqual(expected)
  })
})

describe('defaultChecksStage', () => {
  it.each<[string, Parameters<typeof defaultChecksStage>[0], ReturnType<typeof defaultChecksStage>]>([
    ['a route rule', { review: review(1), pkg: null, groupedFindings: [], hasRouteRule: true }, 'kicad'],
    ['an error', { review: review(1), pkg: null, groupedFindings: findings('error') }, 'kicad'],
    ['KiCad findings', { review: review(1, 'findings'), pkg: null, groupedFindings: [] }, 'kicad'],
    ['nothing has run', { review: review(1, 'unknown'), pkg: pkg('idle'), groupedFindings: [] }, 'kicad'],
    ['nothing has run and no package view', { review: review(1, 'unknown'), pkg: null, groupedFindings: [] }, 'kicad'],
    ['unknown KiCad after a package run', { review: review(1, 'unknown'), pkg: pkg('blocked', 1), groupedFindings: [] }, 'review'],
    ['unknown KiCad with warnings', { review: review(0, 'unknown'), pkg: null, groupedFindings: findings('warning') }, 'package'],
    ['open items', { review: review(1), pkg: null, groupedFindings: [] }, 'review'],
    ['all resolved', { review: review(0), pkg: null, groupedFindings: findings('warning') }, 'package'],
    ['review not loaded', { review: unloaded('loading'), pkg: null, groupedFindings: [] }, 'package'],
  ])('%s', (_name, state, expected) => {
    expect(defaultChecksStage(state)).toBe(expected)
  })
})
