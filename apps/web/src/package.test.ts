import { describe, expect, it } from 'vitest'
import { copyLabel, filterRevisionGroups, groupBlockers, groupJobFiles, historyFiles, jobBadge, jobTag, packagePath, packageRunGuard, packageStateBadge, packageView, pathStepTone, revalidatePackageView, revisionFiles } from './package'
import type { FirmwareQualification } from './firmwareLive'
import type { ChipsAnswer } from './chips'
import type { CheckPoint, Gate, Job, Project, RecordPoint, SignOffPoint } from './types'

const revision = 'abcdefghijklmnop'
const error: CheckPoint = { kind: 'error', code: 'drc', message: 'Short', names: [], ref: null, count: 1, signable: true }
const broken: CheckPoint = { ...error, kind: 'broken', signable: false }
const record: RecordPoint = { kind: 'record', record: 'power', title: 'Power', risk: null, action: null, responsible: null, limit: null, findings: [], signable: false }
const firmware: FirmwareQualification = { status: 'pass', rows: [], blockers: [], fingerprint: '' }
const gate = (overrides: Partial<Gate> = {}): Gate => ({
  revision, job_id: 'job', status: 'needs_sign_off', steps: [], blockers: [], points: [],
  review_files: ['pcbway-review.zip'], submission_files: ['pcbway-submission.zip'], ...overrides,
})

describe('restored job and revision file coverage', () => {
  it('classifies files in group and input order', () => {
    expect(groupJobFiles(['pcb-F_Cu.svg', 'pcb.svg', 'schematic.svg', 'drc.json', 'report.txt', 'manifest.json', 'gerber.gbr', 'parts-bom.csv', 'note.bin'])).toEqual([
      { id: 'design', label: 'Design & 3D', files: ['pcb.svg', 'schematic.svg'], defaultFolded: false },
      { id: 'reports', label: 'Checks & reports', files: ['drc.json', 'report.txt'], defaultFolded: false },
      { id: 'manufacturing', label: 'Manufacturing', files: ['manifest.json', 'gerber.gbr', 'parts-bom.csv'], defaultFolded: false },
      { id: 'layers', label: 'PCB layers', files: ['pcb-F_Cu.svg'], defaultFolded: true },
      { id: 'other', label: 'Other', files: ['note.bin'], defaultFolded: false },
    ])
    expect(groupJobFiles([])).toEqual([])
    expect(groupJobFiles(['PCB.SVG']).map(group => group.id)).toEqual(['design'])
    const files = ['position.csv', 'assembly.pdf', 'report.pdf', 'board.step', 'board-F_Cu.gtl', 'board-B_Cu.gbl', 'board.drl']
    expect(groupJobFiles(files)).toEqual([{ id: 'manufacturing', label: 'Manufacturing', files, defaultFolded: false }])
  })
  it('merges newest files, hides submission and preserves groups and source statuses', () => {
    const jobs = [
      job({ id: 'new', kind: 'preview', status: 'partial', files: ['pcb.svg', 'schematic.svg', 'pcbway-submission.zip'] }),
      job({ id: 'old', kind: 'preview', status: 'failed', files: ['pcb.svg', 'board.glb', 'pcb-F_Cu.svg'] }),
    ]
    expect(revisionFiles(jobs, revision, null)).toEqual({ revision, fallback: false, pending: false, failedRuns: [], groups: [
      { id: 'design', label: 'Design & 3D', defaultFolded: false, badge: { word: 'Failed', tone: 'fail' }, files: [{ name: 'pcb.svg', jobId: 'new' }, { name: 'schematic.svg', jobId: 'new' }, { name: 'board.glb', jobId: 'old' }] },
      { id: 'layers', label: 'PCB layers', defaultFolded: true, badge: { word: 'Failed', tone: 'fail' }, files: [{ name: 'pcb-F_Cu.svg', jobId: 'old' }] },
    ] })
  })
  it.each(['failed', 'partial', 'running', 'queued', 'ready'] as const)('orders source severity with %s as worst', status => {
    const order = ['failed', 'partial', 'running', 'queued', 'ready'] as const
    const jobs = order.slice(order.indexOf(status)).map((value, i) => job({ id: value, kind: 'preview', status: value, gate: undefined, files: [`file${i}.png`] }))
    expect(revisionFiles(jobs, revision, null).groups[0].badge).toEqual(status === 'ready' ? undefined : jobBadge(jobs[0]))
  })
  it('falls back across runs and reports pending only for the latest requested run', () => {
    const jobs = [job({ status: 'running', files: ['pcbway-submission.zip'] }), job({ id: 'old1', revision: 'old', files: ['pcb.svg'] }), job({ id: 'old2', revision: 'old', files: ['schematic.svg'] })]
    expect(revisionFiles(jobs, revision, null)).toMatchObject({ revision: 'old', fallback: true, pending: true, groups: [{ files: [{ name: 'pcb.svg', jobId: 'old1' }, { name: 'schematic.svg', jobId: 'old2' }] }] })
    expect(revisionFiles([job({ status: 'queued', files: [] })], revision, null)).toEqual({ revision, fallback: false, pending: true, groups: [], failedRuns: [] })
    expect(revisionFiles([], revision, null)).toEqual({ revision, fallback: false, pending: false, groups: [], failedRuns: [] })
    expect(revisionFiles([job({ status: 'ready', files: [] }), job({ status: 'running', files: [] })], revision, null).pending).toBe(false)
  })
  it('tags only manufacturing sources and treats mixed sources as review only', () => {
    const signed = { ...packageView(project([])), state: 'signed-off' as const, jobId: 'one' }
    const one = job({ id: 'one', files: ['board.gbr'] })
    const two = job({ id: 'two', files: ['board.drl'] })
    expect(revisionFiles([one], revision, signed).groups[0].tag).toBe('submission')
    expect(revisionFiles([one, two], revision, signed).groups[0].tag).toBe('review only')
    expect(revisionFiles([one], revision, null).groups[0].tag).toBeUndefined()
    expect(revisionFiles([{ ...one, kind: 'preview' }], revision, signed).groups[0].tag).toBeUndefined()
  })
  it('reports only the newest failed runs of each kind that contribute no files', () => {
    const failed = job({ id: 'failed', kind: 'preview', status: 'failed', files: [] })
    const ready = job({ id: 'ready', kind: 'preview', files: ['pcb.svg'] })
    expect(revisionFiles([failed, ready], revision, null)).toMatchObject({ failedRuns: ['preview'], groups: [{ files: [{ name: 'pcb.svg', jobId: 'ready' }] }] })
    expect(revisionFiles([{ ...failed, files: ['pcb.svg'] }, ready], revision, null).failedRuns).toEqual([])
    expect(revisionFiles([{ ...failed, kind: 'manufacturing' }, ready], revision, null).failedRuns).toEqual(['manufacturing'])
    expect(revisionFiles([{ ...failed, revision: 'old' }, ready], revision, null).failedRuns).toEqual([])
    expect(revisionFiles([ready, failed], revision, null).failedRuns).toEqual([])
    expect(revisionFiles([failed, { ...failed, id: 'm', kind: 'manufacturing' }], revision, null).failedRuns).toEqual(['preview', 'manufacturing'])
  })
  it('filters case-insensitively while preserving metadata', () => {
    const groups = revisionFiles([job({ kind: 'preview', files: ['pcb.svg', 'schematic.svg', 'pcb-F_Cu.svg', 'drc.json'] })], revision, null).groups
    expect(filterRevisionGroups(groups, ' SCHEMATIC ')[0].files.map(file => file.name)).toEqual(['schematic.svg'])
    const across = filterRevisionGroups(groups, 'PCB')
    expect(across.map(group => group.id)).toEqual(['design', 'layers'])
    expect(across[1]).toMatchObject({ defaultFolded: true, files: [{ name: 'pcb-F_Cu.svg' }] })
    expect(across[1].badge).toBeUndefined()
    expect(filterRevisionGroups(groups, 'missing')).toEqual([])
    expect(filterRevisionGroups(groups, '  ')).toBe(groups)
    expect(filterRevisionGroups([{ ...groups[0], tag: 'review only', badge: { word: 'Partial', tone: 'warning' } }], 'pcb')[0]).toMatchObject({ tag: 'review only', badge: { word: 'Partial', tone: 'warning' }, defaultFolded: false })
  })
  it('shows unexpected source statuses as failed', () => {
    expect(revisionFiles([job({ status: 'unknown' as Job['status'], gate: undefined, files: ['pcb.svg'] })], revision, null).groups[0].badge).toEqual({ word: 'Failed', tone: 'fail' })
  })
  it('uses the first contributing run when severity ties', () => {
    const signed = job({ id: 'signed', status: 'partial', gate: gate({ status: 'signed_off' }), files: ['pcb.svg'] })
    const partial = job({ id: 'partial', kind: 'preview', status: 'partial', gate: undefined, files: ['schematic.svg'] })
    expect(revisionFiles([signed, partial], revision, null).groups[0].badge).toEqual({ word: 'Signed off', tone: 'pass' })
    expect(revisionFiles([partial, signed], revision, null).groups[0].badge).toEqual({ word: 'Partial', tone: 'warning' })
  })
})

describe('restored revision and latest job coverage', () => {
  const old = 'old-revision'
  const signed = gate({ status: 'signed_off' })
  it('uses the first history revision and disables packaging an older selection', () => {
    const data = { ...project([job()]), history: ['new-revision', revision] }
    const view = packageView(data)
    expect(view.state).toBe('stale')
    expect(view.submissionFiles).toEqual([])
    expect(view.summary).toContain('new-revision')
    expect(packageRunGuard(data, revision, false, view)).toMatchObject({ enabled: false, reason: expect.stringContaining('older revision') })
  })
  it('shows a newer failed job and its findings instead of an older signed job', () => {
    const failed = job({ id: 'new', status: 'failed', gate: undefined, files: [], findings: [{ severity: 'error', code: 'drc_short', message: 'Pad short to GND', ref: 'U1' }] })
    const view = packageView(project([failed, job({ gate: signed })]))
    expect(view).toMatchObject({ state: 'blocked', jobId: 'new', submissionFiles: [], steps: [] })
    expect(view.blockers.map(item => item.code)).toEqual(['job_not_ready', 'drc_short'])
  })
  it('does not fall back to a previous gate when a newer job has no gate', () => {
    expect(packageView(project([job({ id: 'new', status: 'partial', files: [], gate: undefined }), job({ gate: signed })])).state).toBe('blocked')
  })
  it.each(['running', 'ready'] as const)('ignores a newer historical %s job in favour of the current result', status => {
    const prior = job({ id: 'old', revision: old, status, gate: gate({ revision: old, job_id: 'old' }) })
    const view = packageView(project([prior, job({ gate: signed })]))
    expect(view).toMatchObject({ state: 'signed-off', jobId: 'job', submissionFiles: ['pcbway-submission.zip'] })
  })
  it('shows a running current attempt and ignores an unrelated historical running attempt', () => {
    expect(packageView(project([job({ id: 'new', status: 'running', gate: undefined }), job({ gate: signed })])).state).toBe('running')
    expect(packageView(project([job({ id: 'old', revision: old, status: 'running', gate: undefined })]))).toMatchObject({ state: 'idle', summary: 'Not run for this revision' })
  })
  it('falls back to a historical result as stale with review files only', () => {
    const prior = job({ id: 'old', revision: old, gate: gate({ revision: old, job_id: 'old', review_files: ['pcbway-review.zip', 'manifest.json'] }) })
    expect(packageView(project([prior]))).toMatchObject({ state: 'stale', submissionFiles: [], reviewFiles: ['pcbway-review.zip', 'manifest.json'] })
  })
  it('shows idle when the latest ready job has no gate', () => {
    expect(packageView(project([job({ gate: undefined })]))).toMatchObject({ state: 'idle', summary: 'Not run for this revision' })
  })
  it('marks a step from another revision stale and retains only review files on a blocked gate', () => {
    const steps: Gate['steps'] = [{ id: 'simulation', label: 'Simulation', status: 'pass', detail: '', revision: old }]
    expect(packageView(project([job({ gate: gate({ steps }) })]))).toMatchObject({ state: 'stale', submissionFiles: [] })
    expect(packageView(project([job({ gate: gate({ status: 'blocked', review_files: ['pcbway-review.zip', 'pcbway-submission.zip'] }) })]))).toMatchObject({ state: 'blocked', submissionFiles: [], reviewFiles: ['pcbway-review.zip'] })
  })
  it('guards busy runs, deduplicates history, tags jobs and labels copy feedback', () => {
    const running = project([job({ status: 'running', gate: undefined })])
    expect(packageRunGuard(running, revision, false, packageView(running)).enabled).toBe(false)
    const idle = project([job({ gate: undefined })])
    expect(packageRunGuard(idle, revision, true, packageView(idle)).enabled).toBe(false)
    expect(packageRunGuard(idle, revision, false, packageView(idle)).enabled).toBe(true)
    expect(historyFiles(job({ files: ['pcbway-review.zip', 'pcbway-submission.zip', 'pcbway-review.zip'] }))).toEqual(['pcbway-review.zip'])
    expect(historyFiles(job({ files: ['pcbway-submission.zip'] }))).toEqual([])
    const data = project([job({ gate: signed })])
    expect(jobTag(data.jobs[0], packageView(data))).toBe('submission')
    expect(jobTag(job({ kind: 'preview' }), packageView(data))).toBeUndefined()
    expect(['idle', 'copied', 'failed'].map(state => copyLabel(state as 'idle' | 'copied' | 'failed'))).toEqual(['Copy', 'Copied', 'Copy failed'])
    const repeated = { code: 'drc', message: 'Clearance', step: 'checks', ref: 'C1' }
    const groups = groupBlockers([repeated, repeated, repeated, { ...repeated, ref: 'C2' }])
    expect(groups.map(group => [group.blocker.ref, group.count])).toEqual([['C1', 3], ['C2', 1]])
    expect(new Set(groups.map(group => group.key)).size).toBe(groups.length)
  })
})

describe('restored path decisions', () => {
  const view = packageView(project([]))
  const answer: ChipsAnswer = { revision, catalog: { label: '', version: null, available: true }, suppliers: [], stated: [], accepted: [], open: [] }
  const openChip: ChipsAnswer['open'][number] = { ref: 'U1', mpn: null, value: null, can_declare: true, found: null, statement: null, note: null }
  const accepted: ChipsAnswer['accepted'][number] = { ref: 'U2', mpn: '', catalog: '', version: null, category: '', entry: '', description: null, source: '' }
  const stated: ChipsAnswer['stated'][number] = { ref: 'U3', mpn: '', reason: '', source: '' }
  it.each([
    [{ load: 'error', answer }, 'Error', 'fail'],
    [{ load: 'loading', answer }, 'Checking…', 'todo'],
    [{ load: 'ready', answer: null }, 'Checking…', 'todo'],
    [{ load: 'ready', answer: { ...answer, open: [openChip] as ChipsAnswer['open'], accepted: [accepted] as ChipsAnswer['accepted'] } }, '1 open', 'attention'],
    [{ load: 'ready', answer: { ...answer, accepted: [accepted] as ChipsAnswer['accepted'], stated: [stated] as ChipsAnswer['stated'] } }, '2 accepted', 'done'],
    [{ load: 'ready', answer }, 'None', 'none'],
  ] as const)('classifies chip state %#', (input, word, state) => {
    expect(packagePath(view, { qualification: null, error: '' }, input)[0]).toMatchObject({ word, state })
  })
  it.each([
    [{ qualification: firmware, error: 'failed' }, 'Error', 'fail'],
    [{ qualification: null, error: '' }, 'Loading…', 'todo'],
    [{ qualification: firmware, error: '' }, 'Pass', 'done'],
    [{ qualification: { ...firmware, status: 'not-applicable' }, error: '' }, 'Not applicable', 'none'],
    [{ qualification: { ...firmware, status: 'blocked', blockers: ['one', 'two'] as string[] }, error: '' }, '2 to sign off', 'attention'],
    [{ qualification: { ...firmware, status: 'blocked' }, error: '' }, 'Blocked', 'attention'],
  ] as const)('classifies firmware state %#', (input, word, state) => {
    expect(packagePath(view, input, chips)[1]).toMatchObject({ word, state })
  })
  it.each([
    [[], [], 'Not built', 'locked'], [[], ['review'], 'Review only', 'attention'],
    [['submission'], ['review'], 'Ready', 'done'], [['submission'], [], 'Ready', 'done'],
  ])('classifies file availability %#', (submissionFiles, reviewFiles, word, state) => {
    expect(packagePath({ ...view, submissionFiles: submissionFiles as string[], reviewFiles: reviewFiles as string[] }, { qualification: firmware, error: '' }, chips)[4]).toMatchObject({ word, state })
  })
  it.each([
    ['done', 'pass'], ['attention', 'warning'], ['fail', 'fail'], ['running', 'info'], ['todo', 'neutral'], ['locked', 'neutral'], ['none', 'neutral'],
  ] as const)('maps %s tone', (state, tone) => expect(pathStepTone(state)).toBe(tone))
})
const job = (overrides: Partial<Job> = {}): Job => ({
  id: 'job', revision, kind: 'manufacturing', status: 'ready', findings: [], files: ['pcbway-review.zip', 'pcbway-submission.zip'], gate: gate(), ...overrides,
})
const project = (jobs: Job[] = [job()]): Project => ({
  name: 'garage', revision, history: [revision], design: { name: 'garage', width: 1, height: 1, layers: 2, components: [] }, findings: [], jobs,
})
const chips = { load: 'loading' as const, answer: null }

describe('package gate', () => {
  it('uses gate status even if job or steps are not passing', () => {
    const view = packageView(project([job({ status: 'partial', gate: gate({ points: [error] }) })]))
    expect(view.state).toBe('needs-sign-off')
    expect(view.summary).toBe('1 point to sign off at revision abcdefghijkl. 1 of them is an error.')
    expect(view.submissionFiles).toEqual([])
  })
  it('summarises no points and plural errors', () => {
    expect(packageView(project()).summary).toBe('Nothing is open at revision abcdefghijkl. Sign off to get the files.')
    expect(packageView(project([job({ gate: gate({ points: [error, error] }) })])).summary).toBe('2 points to sign off at revision abcdefghijkl. 2 of them are errors.')
  })
  it('gives broken checks precedence over missing risks', () => {
    const blocked = (points: SignOffPoint[]) => packageView(project([job({ gate: gate({ status: 'blocked', points }) })]))
    expect(blocked([record]).summary).toBe('Blocked: 1 point has no written risk yet.')
    expect(blocked([record, record]).summary).toBe('Blocked: 2 points have no written risk yet.')
    expect(blocked([record, broken]).summary).toBe('Blocked: a check could not run. Run again.')
  })
  it('shows signed-off files and first-board points', () => {
    const view = packageView(project([job({ gate: gate({ status: 'signed_off', points: [{ ...record, kind: 'built_board' }], sign_off: { name: 'Matt', at: 'now', note: '' } }) })]))
    expect(view.summary).toBe('Signed off by Matt at revision abcdefghijkl. Measure 1 point on the first board.')
    expect(view.submissionFiles).toEqual(['pcbway-submission.zip'])
  })
  it('withdraws old and explicitly stale gates', () => {
    const old = packageView(project([job({ gate: gate({ status: 'blocked', points: undefined }) })]))
    expect(old.summary).toBe('This package has no sign-off list. Run again.')
    expect(groupBlockers(old.blockers)[0].blocker.code).toBe('old_gate')
    const view = packageView(project([job({ gate: gate({ status: 'blocked', blockers: [{ code: 'stale', message: 'Run again.', step: 'checks' }] }) })]))
    expect(view.state).toBe('stale')
    expect(view.summary).toBe('Run again.')
  })
  it('retains idle, running, no-gate and older revision handling', () => {
    expect(packageView(project([])).state).toBe('idle')
    expect(packageView(project([job({ status: 'running', gate: undefined })])).state).toBe('running')
    const failed = packageView(project([job({ status: 'failed', gate: undefined })]))
    expect(failed.state).toBe('blocked')
    expect(groupBlockers(failed.blockers)[0].blocker.code).toBe('job_not_ready')
    const older = { ...project(), history: ['new', revision] }
    expect(packageView(older).state).toBe('stale')
    expect(packageRunGuard(older, revision, false, packageView(older)).enabled).toBe(false)
  })
  it('revalidates firmware for both sign-off states', () => {
    for (const status of ['needs_sign_off', 'signed_off'] as const) {
      const steps: Gate['steps'] = [{ id: 'firmware', label: 'Firmware', status: 'pass', detail: '', revision }]
      const data = project([job({ gate: gate({ status, firmware, steps }) })])
      const view = packageView(data)
      expect(revalidatePackageView(data, view, firmware).state).toBe(view.state)
      expect(revalidatePackageView(data, view, null)).toBe(view)
      expect(revalidatePackageView(data, view, { ...firmware, blockers: ['changed details'] })).toBe(view)
      const changed = revalidatePackageView(data, view, { ...firmware, fingerprint: 'changed' })
      expect(changed).toMatchObject({ state: 'stale', summary: 'The firmware tests changed. Run again.', blockers: [{ code: 'stale' }] })
      expect(changed.submissionFiles).toEqual([])
      expect(changed.steps.find(step => step.id === 'firmware')?.status).toBe('stale')
      expect(revalidatePackageView(data, view, { ...firmware, status: 'blocked' }).state).toBe('stale')
    }
  })
})

describe('package path and files', () => {
  it('opens signed sign-off and shows blocked firmware as accepted', () => {
    const view = packageView(project([job({ gate: gate({ status: 'signed_off' }) })]))
    for (const count of [0, 1, 2]) {
      const path = packagePath(view, { qualification: { ...firmware, status: 'blocked', blockers: Array(count).fill('failed') }, error: '' }, chips)
      expect(path[1]).toMatchObject({ word: `${count} accepted`, state: 'done' })
      expect(path[3]).toMatchObject({ state: 'done', open: true })
    }
  })
  it.each([
    ['signed_off', 'Signed off', 'pass'], ['needs_sign_off', 'Needs sign-off', 'warning'], ['blocked', 'Blocked', 'fail'],
  ] as const)('badges finished manufacturing gate %s', (status, word, tone) => {
    expect(jobBadge(job({ status: 'partial', gate: gate({ status }) }))).toEqual({ word, tone })
    expect(revisionFiles([job({ status: 'partial', gate: gate({ status }), files: ['pcb.svg'] })], revision, null).groups[0].badge).toEqual({ word, tone })
  })
  it.each([
    ['queued', 'Queued', 'neutral'], ['running', 'Running', 'neutral'], ['ready', 'Ready', 'neutral'], ['partial', 'Partial', 'warning'], ['failed', 'Failed', 'fail'],
  ] as const)('badges ordinary %s jobs', (status, word, tone) => {
    expect(jobBadge(job({ kind: 'preview', status, gate: undefined }))).toEqual({ word, tone })
  })
  it('uses ordinary status for non-manufacturing or unfinished gates', () => {
    expect(jobBadge(job({ kind: 'preview', status: 'partial', gate: gate({ status: 'signed_off' }) }))).toEqual({ word: 'Partial', tone: 'warning' })
    expect(jobBadge(job({ status: 'running', gate: gate({ status: 'running' }) }))).toEqual({ word: 'Running', tone: 'neutral' })
    expect(revisionFiles([job({ status: 'running', gate: undefined, files: ['pcb.svg'] })], revision, null).groups[0].badge).toEqual({ word: 'Running', tone: 'neutral' })
    expect(revisionFiles([job({ status: 'ready', gate: gate({ status: 'signed_off' }), files: ['pcb.svg'] })], revision, null).groups[0].badge).toEqual({ word: 'Signed off', tone: 'pass' })
  })
  it('reports an unexplained blocked gate consistently, even with errors', () => {
    for (const points of [[], [error]]) {
      const view = packageView(project([job({ gate: gate({ status: 'blocked', points }) })]))
      const path = packagePath(view, { qualification: firmware, error: '' }, chips)
      expect(view.summary).toBe('Blocked: a check could not run. Run again.')
      expect(path[2]).toMatchObject({ state: 'fail', word: 'Could not run' })
      expect(path[3]).toMatchObject({ state: 'fail', word: 'Blocked' })
      expect(path[3].count).toBeUndefined()
    }
  })
  it('shows five steps, errors and missing risks', () => {
    const view = packageView(project([job({ gate: gate({ status: 'blocked', points: [error, record] }) })]))
    const path = packagePath(view, { qualification: firmware, error: '' }, chips)
    expect(path.map(step => step.id)).toEqual(['chips', 'firmware', 'run', 'sign-off', 'files'])
    expect(path[2].word).toBe('1 error')
    expect(path[3]).toMatchObject({ word: 'Risks missing', count: 1 })
    expect(packageStateBadge('signed-off')).toEqual({ tone: 'pass', word: 'Signed off' })
  })
  it('groups files and excludes submission from history', () => {
    expect(groupJobFiles(['pcb.svg', 'drc.json', 'board.gbr']).map(group => group.id)).toEqual(['design', 'reports', 'manufacturing'])
    expect(historyFiles(job())).toEqual(['pcbway-review.zip'])
    expect(revisionFiles([job()], revision, null).groups.flatMap(group => group.files.map(file => file.name))).toEqual(['pcbway-review.zip'])
  })
  it('preserves file ordering, fallbacks, filtering and run statuses', () => {
    const jobs = [job({ kind: 'preview', status: 'partial', files: ['pcb.svg', 'schematic.svg'] }), job({ id: 'old', kind: 'preview', status: 'failed', files: ['pcb.svg', 'board.glb'] })]
    const result = revisionFiles(jobs, revision, null)
    expect(result.groups[0]).toMatchObject({ badge: { word: 'Failed', tone: 'fail' }, files: [{ name: 'pcb.svg', jobId: 'job' }, { name: 'schematic.svg', jobId: 'job' }, { name: 'board.glb', jobId: 'old' }] })
    expect(filterRevisionGroups(result.groups, ' SCHEMATIC ')[0].files).toEqual([{ name: 'schematic.svg', jobId: 'job' }])
    expect(filterRevisionGroups(result.groups, 'missing')).toEqual([])
    expect(revisionFiles([job({ status: 'running', files: [] }), job({ id: 'old', revision: 'old', files: ['pcb.svg'] })], revision, null)).toMatchObject({ revision: 'old', fallback: true, pending: true })
    expect(revisionFiles([job({ status: 'failed', files: [] })], revision, null).failedRuns).toEqual(['manufacturing'])
  })
  it('keeps helper labels, blocker grouping and job tags', () => {
    const repeated = { code: 'drc', message: 'Clearance', step: 'checks', ref: 'C1' }
    expect(groupBlockers([repeated, repeated, { ...repeated, ref: 'C2' }]).map(group => group.count)).toEqual([2, 1])
    expect(copyLabel('failed')).toBe('Copy failed')
    expect(pathStepTone('attention')).toBe('warning')
    expect(jobTag(job(), packageView(project()))).toBe('review only')
    const signed = project([job({ gate: gate({ status: 'signed_off' }) })])
    expect(jobTag(signed.jobs[0], packageView(signed))).toBe('submission')
  })
})
