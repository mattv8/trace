import { afterEach, describe, expect, it, vi } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { Package } from './Package.tsx'
import { copyLabel, engineeringDecisionCount, filterRevisionGroups, groupBlockers, groupJobFiles, historyFiles, jobTag, packagePath, packageRunGuard, packageView, pathStepTone, revalidatePackageView, revisionFiles, stepDetail } from './package'
import type { PackageView } from './package'
import type { ChipsAnswer, ChipsState } from './chips'
import type { FirmwareQualification } from './firmwareLive'
import type { Gate, GateStep, GateStepId, Job, Project } from './types'
import { createApi } from './api'
import { initialChipsState } from './chips'
import type { ChipsActions } from './useChips'

// Realistic API shape: history is newest-first, history[0] is current, project.revision is the selected one.
const current = 'a'.repeat(40)
const older = 'b'.repeat(40)
const stepIds: GateStepId[] = ['checks', 'simulation', 'firmware', 'pcbway_rules', 'review_package', 'submission_package']
const shortCurrent = current.slice(0, 12)

it('counts only explicitly classified checks decisions', () => {
  const action = { step: 'checks', action: 'Review', code: 'x', count: 1 }
  expect(engineeringDecisionCount([
    { ...action, source_kind: 'decision' },
    { ...action, source_kind: 'kicad', evidence_id: 'native' },
    { ...action, evidence_id: 'legacy' },
    action,
    { ...action, step: 'simulation', source_kind: 'decision' },
  ])).toBe(1)
})

describe('stepDetail', () => {
  const baseStep = { id: 'simulation' as const, label: 'Simulation', status: 'skipped' as const, detail: '' }

  it('suppresses exact and simulation-prefixed skipped causes', () => {
    const cause = 'Corners that change a BOM value: references/low.'
    expect(stepDetail({ ...baseStep, detail: cause, skipped: [{ cause, cases: ['a/b'] }] })).toBe('')
    expect(stepDetail({ ...baseStep, detail: `simulation: ${cause}`, skipped: [{ cause, cases: ['a/b'] }] })).toBe('')
    expect(stepDetail({ ...baseStep, detail: `  Simulation:   ${cause}  `, skipped: [{ cause: ` ${cause} `, cases: [] }] })).toBe('')
  })

  it('preserves distinct detail on a skipped step', () => {
    expect(stepDetail({
      ...baseStep,
      detail: 'simulation: Additional coverage finding',
      skipped: [{ cause: 'Approval missing', cases: ['a/b'] }],
    })).toBe('simulation: Additional coverage finding')
  })

  it('preserves detail when skipped has no groups or when step is not skipped', () => {
    expect(stepDetail({
      id: 'submission_package',
      label: 'Submission package',
      status: 'skipped',
      detail: 'Withheld until blocking gates pass.',
    })).toBe('Withheld until blocking gates pass.')
    expect(stepDetail({
      ...baseStep,
      status: 'fail',
      detail: 'simulation: Approval missing',
      skipped: [{ cause: 'Approval missing', cases: ['a/b'] }],
    })).toBe('simulation: Approval missing')
  })
})

function step(id: GateStepId, overrides: Partial<GateStep> = {}): GateStep {
  return { id, label: `${id} label`, status: 'pass', detail: '', revision: current, job_id: 'job-1', ...overrides }
}

function gate(overrides: Partial<Gate> = {}): Gate {
  return {
    revision: current,
    status: 'eligible',
    steps: stepIds.map((id) => step(id)),
    blockers: [],
    review_files: ['pcbway-review.zip', 'manifest.json'],
    submission_files: ['pcbway-submission.zip'],
    job_id: 'job-1',
    ...overrides,
  }
}

function job(overrides: Partial<Job> = {}): Job {
  return {
    id: 'job-1',
    revision: current,
    kind: 'manufacturing',
    status: 'ready',
    findings: [],
    files: ['pcbway-review.zip', 'pcbway-submission.zip', 'simulation.json', 'pcbway-checklist.md'],
    ...overrides,
  }
}

describe('job file groups', () => {
  it('classifies files in group and input order, keeping pcb.svg in design', () => {
    expect(groupJobFiles(['pcb-F_Cu.svg', 'pcb.svg', 'schematic.svg', 'drc.json', 'report.txt', 'manifest.json', 'gerber.gbr', 'parts-bom.csv', 'note.bin'])).toEqual([
      { id: 'design', label: 'Design & 3D', files: ['pcb.svg', 'schematic.svg'], defaultFolded: false },
      { id: 'reports', label: 'Checks & reports', files: ['drc.json', 'report.txt'], defaultFolded: false },
      { id: 'manufacturing', label: 'Manufacturing', files: ['manifest.json', 'gerber.gbr', 'parts-bom.csv'], defaultFolded: false },
      { id: 'layers', label: 'PCB layers', files: ['pcb-F_Cu.svg'], defaultFolded: true },
      { id: 'other', label: 'Other', files: ['note.bin'], defaultFolded: false },
    ])
    expect(groupJobFiles([])).toEqual([])
    expect(groupJobFiles(['PCB.SVG']).map(group => group.id)).toEqual(['design'])
  })
  it('groups backend manufacturing outputs', () => {
    const files = ['position.csv', 'assembly.pdf', 'report.pdf', 'board.step', 'board-F_Cu.gtl', 'board-B_Cu.gbl', 'board.drl']
    expect(groupJobFiles(files)).toEqual([{ id: 'manufacturing', label: 'Manufacturing', files, defaultFolded: false }])
  })
})

function project(jobs: Job[], selected = current): Project {
  return {
    name: 'garage', revision: selected, history: [current, older],
    design: { name: 'garage', width: 40, height: 30, layers: 4, components: [] }, findings: [], jobs,
  }
}

describe('first-article package', () => {
  const archive = 'pcbway-first-article.zip'
  const approval = { revision: current, fingerprint: 'fingerprint', approved_by: 'owner', approved_at: '2026-01-01', deferred: [] }
  const prototypeGate = () => gate({ release: 'first_article', first_article: approval, exploratory: ['uncorrelated'], excluded: ['H1'], submission_files: [archive] } as Partial<Gate>)
  const prototypeJob = () => job({ release: 'first_article', gate: prototypeGate(), files: ['pcbway-review.zip', archive, 'board.gbr'] } as Partial<Job>)

  it('permits a validated first-article archive and labels its evidence', () => {
    const source = prototypeJob()
    const view = packageView(project([source]))
    expect(view).toMatchObject({ state: 'eligible', release: 'first_article', submissionFiles: [archive], exploratory: ['uncorrelated'], excluded: ['H1'] })
    expect(view.summary.toLowerCase()).toContain('first article')
    expect(jobTag(source, view)).toBe('first article')
    expect(revisionFiles([source], current, view).groups.find(group => group.id === 'manufacturing')?.tag).toBe('first article')
  })

  it.each([
    { release: undefined, first_article: approval },
    { release: 'production', first_article: approval },
    { release: 'first_article', first_article: undefined },
    ...['revision', 'approved_by', 'approved_at', 'fingerprint'].map(field => ({ release: 'first_article', first_article: { ...approval, [field]: field === 'revision' ? older : ' ' } })),
  ])('withholds the prototype for mismatched release or invalid approval %#', changes => {
    const source = prototypeJob()
    source.gate = { ...prototypeGate(), ...changes } as Gate
    expect(packageView(project([source])).submissionFiles).toEqual([])
  })

  it('never exposes either archive through review or history', () => {
    const source = prototypeJob()
    source.gate = { ...prototypeGate(), review_files: [archive, 'pcbway-submission.zip', 'pcbway-review.zip'] }
    expect(packageView(project([source])).reviewFiles).toEqual(['pcbway-review.zip'])
    expect(historyFiles(source)).not.toContain(archive)
    expect(historyFiles(job({ files: [archive] }))).toEqual([])
    expect(revisionFiles([source], current, null).groups.flatMap(group => group.files.map(file => file.name))).not.toContain(archive)
  })

  it('never exposes prototype archives from a production gate', () => {
    const source = job({ gate: gate({ submission_files: ['pcbway-submission.zip', archive] }), files: ['pcbway-submission.zip', archive] })
    expect(packageView(project([source])).submissionFiles).not.toContain(archive)
  })

  it('requires a matching job release and current job revision', () => {
    const source = prototypeJob()
    expect(packageView(project([{ ...source, release: undefined } as Job])).state).toBe('blocked')
    expect(packageView(project([{ ...source, revision: older }])).submissionFiles).toEqual([])
    expect(packageView(project([{ ...source, status: 'failed' }])).submissionFiles).toEqual([])
  })

  it('preserves production behavior when release fields are absent', () => {
    const view = packageView(project([job({ gate: gate() })]))
    expect(view.state).toBe('eligible')
    expect(view.submissionFiles).toContain('pcbway-submission.zip')
  })
})

describe('revision files', () => {
  it('merges newest files in run order, excludes submission files and computes source status', () => {
    const jobs = [
      job({ id: 'new', kind: 'preview', status: 'partial', files: ['pcb.svg', 'schematic.svg', 'pcbway-submission.zip'] }),
      job({ id: 'old', kind: 'preview', status: 'failed', files: ['pcb.svg', 'board.glb', 'pcb-F_Cu.svg'] }),
    ]
    const result = revisionFiles(jobs, current, null)
    expect(result).toEqual({ revision: current, fallback: false, pending: false, failedRuns: [], groups: [
      { id: 'design', label: 'Design & 3D', defaultFolded: false, status: 'failed', files: [{ name: 'pcb.svg', jobId: 'new' }, { name: 'schematic.svg', jobId: 'new' }, { name: 'board.glb', jobId: 'old' }] },
      { id: 'layers', label: 'PCB layers', defaultFolded: true, status: 'failed', files: [{ name: 'pcb-F_Cu.svg', jobId: 'old' }] },
    ] })
  })

  it.each(['failed', 'partial', 'running', 'queued', 'ready'] as const)('orders severity with %s as worst', status => {
    const order = ['failed', 'partial', 'running', 'queued', 'ready'] as const
    const jobs = order.slice(order.indexOf(status)).map((value, i) => job({ id: value, status: value, files: [`file${i}.png`] }))
    expect(revisionFiles(jobs, current, null).groups[0].status).toBe(status)
  })

  it('falls back to all runs of the newest revision with visible files while retaining pending', () => {
    const jobs = [job({ status: 'running', files: ['pcbway-submission.zip'] }), job({ id: 'old1', revision: older, files: ['pcb.svg'] }), job({ id: 'old2', revision: older, files: ['schematic.svg'] })]
    expect(revisionFiles(jobs, current, null)).toMatchObject({ revision: older, fallback: true, pending: true, groups: [{ files: [{ name: 'pcb.svg', jobId: 'old1' }, { name: 'schematic.svg', jobId: 'old2' }] }] })
    expect(revisionFiles([job({ status: 'queued', files: [] })], current, null)).toEqual({ revision: current, fallback: false, pending: true, groups: [], failedRuns: [] })
    expect(revisionFiles([], current, null)).toEqual({ revision: current, fallback: false, pending: false, groups: [], failedRuns: [] })
    expect(revisionFiles([job({ status: 'ready', files: [] }), job({ status: 'running', files: [] })], current, null).pending).toBe(false)
  })

  it('tags only manufacturing sources and treats mixed manufacturing sources as review only', () => {
    const eligible = { ...packageView(project([])), state: 'eligible' as const, jobId: 'one' }
    const one = job({ id: 'one', files: ['board.gbr'] })
    const two = job({ id: 'two', files: ['board.drl'] })
    expect(revisionFiles([one], current, eligible).groups[0].tag).toBe('submission')
    expect(revisionFiles([one, two], current, eligible).groups[0].tag).toBe('review only')
    expect(revisionFiles([one], current, null).groups[0].tag).toBeUndefined()
    expect(revisionFiles([{ ...one, kind: 'preview' }], current, eligible).groups[0].tag).toBeUndefined()
  })

  it('reports only newest failed runs of each kind that contribute no files', () => {
    const failed = job({ id: 'failed', kind: 'preview', status: 'failed', files: [] })
    const ready = job({ id: 'ready', kind: 'preview', files: ['pcb.svg'] })
    const result = revisionFiles([failed, ready], current, null)
    expect(result.failedRuns).toEqual(['preview'])
    expect(result.groups[0]).toMatchObject({ status: 'ready', files: [{ name: 'pcb.svg', jobId: 'ready' }] })
    expect(revisionFiles([{ ...failed, files: ['pcb.svg'] }, ready], current, null).failedRuns).toEqual([])
    expect(revisionFiles([{ ...failed, kind: 'manufacturing' }, ready], current, null).failedRuns).toEqual(['manufacturing'])
    expect(revisionFiles([{ ...failed, revision: older }, ready], current, null).failedRuns).toEqual([])
    expect(revisionFiles([ready, failed], current, null).failedRuns).toEqual([])
    expect(revisionFiles([failed, { ...failed, id: 'm', kind: 'manufacturing' }], current, null).failedRuns).toEqual(['preview', 'manufacturing'])
  })

  it('filters groups case-insensitively while preserving group metadata', () => {
    const groups = revisionFiles([job({ kind: 'preview', files: ['pcb.svg', 'schematic.svg', 'pcb-F_Cu.svg', 'drc.json'] })], current, null).groups
    const one = filterRevisionGroups(groups, ' SCHEMATIC ')
    expect(one).toHaveLength(1)
    expect(one[0].files.map(file => file.name)).toEqual(['schematic.svg'])
    const across = filterRevisionGroups(groups, 'PCB')
    expect(across.map(group => group.id)).toEqual(['design', 'layers'])
    expect(across[1]).toMatchObject({ defaultFolded: true, status: 'ready', files: [{ name: 'pcb-F_Cu.svg' }] })
    expect(filterRevisionGroups(groups, 'missing')).toEqual([])
    expect(filterRevisionGroups(groups, '  ')).toBe(groups)
    const tagged = [{ ...groups[0], tag: 'review only', status: 'partial' as const }]
    expect(filterRevisionGroups(tagged, 'pcb')[0]).toMatchObject({ tag: 'review only', status: 'partial', defaultFolded: false })
  })

  it('uses a visible failed status for an unexpected source status', () => {
    const unexpected = job({ status: 'unknown' as Job['status'], files: ['pcb.svg'] })
    expect(revisionFiles([unexpected], current, null).groups[0].status).toBe('failed')
  })
})

describe('package path', () => {
  const view = packageView(project([]))
  const answer: ChipsAnswer = { revision: current, catalog: { label: '', version: null, available: true }, suppliers: [], stated: [], accepted: [], open: [] }
  const openChip: ChipsAnswer['open'][number] = { ref: 'U1', mpn: null, value: null, can_declare: true, found: null, statement: null, note: null }
  const acceptedChip: ChipsAnswer['accepted'][number] = { ref: 'U2', mpn: '', catalog: '', version: null, category: '', entry: '', description: null, source: '' }
  const statedChip: ChipsAnswer['stated'][number] = { ref: 'U3', mpn: '', reason: '', source: '' }
  const qualification: FirmwareQualification = { status: 'pass', rows: [], blockers: [], fingerprint: '', can_review: false }
  const firmware = { qualification: null, error: '' }
  const chips: Pick<ChipsState, 'load' | 'answer'> = { load: 'ready', answer }

  it('returns four ordered steps with their labels and default open states', () => {
    expect(packagePath(view, firmware, chips)).toEqual([
      { id: 'chips', label: 'Chips without firmware', state: 'none', word: 'None', open: false },
      { id: 'firmware', label: 'Firmware qualification', state: 'todo', word: 'Loading…', open: false },
      { id: 'run', label: 'Checks', state: 'todo', word: 'Not run', open: false },
      { id: 'files', label: 'Package files', state: 'locked', word: 'Not built', open: false },
    ])
  })

  it.each([
    [{ load: 'error', answer }, { state: 'fail', word: 'Error', open: true }],
    [{ load: 'loading', answer }, { state: 'todo', word: 'Checking…', open: false }],
    [{ load: 'ready', answer: null }, { state: 'todo', word: 'Checking…', open: false }],
    [{ load: 'ready', answer: { ...answer, open: [openChip] as ChipsAnswer['open'], accepted: [acceptedChip] as ChipsAnswer['accepted'] } }, { state: 'attention', word: '1 open', open: true }],
    [{ load: 'ready', answer: { ...answer, accepted: [acceptedChip] as ChipsAnswer['accepted'], stated: [statedChip] as ChipsAnswer['stated'] } }, { state: 'done', word: '2 accepted', open: false }],
    [{ load: 'ready', answer }, { state: 'none', word: 'None', open: false }],
  ] as const)('classifies chips %#', (input, expected) => {
    expect(packagePath(view, firmware, input)[0]).toEqual({ id: 'chips', label: 'Chips without firmware', ...expected })
  })

  it.each([
    [{ qualification, error: 'failed' }, { state: 'fail', word: 'Error', open: true }],
    [{ qualification: null, error: '' }, { state: 'todo', word: 'Loading…', open: false }],
    [{ qualification, error: '' }, { state: 'done', word: 'Pass', open: false }],
    [{ qualification: { ...qualification, status: 'not-applicable' }, error: '' }, { state: 'none', word: 'Not applicable', open: false }],
    [{ qualification: { ...qualification, status: 'exception' }, error: '' }, { state: 'attention', word: 'Eligible with exceptions', open: true }],
    [{ qualification: { ...qualification, status: 'blocked' }, error: '' }, { state: 'attention', word: 'Blocked', open: true }],
  ] as const)('classifies firmware %#', (input, expected) => {
    expect(packagePath(view, input, chips)[1]).toEqual({ id: 'firmware', label: 'Firmware qualification', ...expected })
  })

  it.each([
    [{ state: 'idle', blockers: [] }, { state: 'todo', word: 'Not run', open: false }],
    [{ state: 'running', blockers: [] }, { state: 'running', word: 'Running…', open: true }],
    [{ state: 'blocked', blockers: [] }, { state: 'fail', word: 'Blocked', open: true }],
    [{ state: 'blocked', blockers: [{ code: 'x', message: 'x', step: 'checks' }] }, { state: 'fail', word: 'Blocked', count: 1, open: true }],
    [{ state: 'stale', blockers: [] }, { state: 'attention', word: 'Stale', open: true }],
    [{ state: 'eligible', blockers: [] }, { state: 'done', word: 'Pass', open: false }],
  ] as const)('classifies checks %#', (input, expected) => {
    expect(packagePath({ ...view, state: input.state, blockers: [...input.blockers] }, firmware, chips)[2]).toEqual({ id: 'run', label: 'Checks', ...expected })
  })

  it.each([
    [[], [], { state: 'locked', word: 'Not built', open: false }],
    [[], ['review'], { state: 'attention', word: 'Review only', count: 1, open: true }],
    [['submission'], ['review'], { state: 'done', word: 'Ready', count: 2, open: true }],
    [['submission'], [], { state: 'done', word: 'Ready', count: 1, open: true }],
  ])('classifies package files %#', (submissionFiles, reviewFiles, expected) => {
    expect(packagePath({ ...view, submissionFiles: submissionFiles as string[], reviewFiles: reviewFiles as string[] }, firmware, chips)[3]).toEqual({ id: 'files', label: 'Package files', ...expected })
  })

  it.each([
    ['done', 'pass'], ['attention', 'warning'], ['fail', 'fail'],
    ['running', 'info'], ['todo', 'neutral'], ['locked', 'neutral'], ['none', 'neutral'],
  ] as const)('maps %s to %s', (state, tone) => {
    expect(pathStepTone(state)).toBe(tone)
  })
})

function render(data: Project, view: PackageView = packageView(data), requestedRevision = data.revision) {
  return renderToStaticMarkup(createElement(Package, {
    project: data, api: createApi(''), firmware: { qualification: null, error: '', reload: () => {} },
    chips: { state: initialChipsState, actions: {} as ChipsActions }, view, requestedRevision, busy: false, onRun: () => {}, onDownload: () => {}, onSelectRef: () => {},
  }))
}

it('shows all grouped action references and details', () => {
  const data = project([])
  const view = packageView(data)
  const html = render(data, { ...view, actions: [{ step: 'checks', code: 'decision', action: 'Review', count: 2, refs: ['U1', 'U2'], details: ['First detail', 'Second detail'] }] })
  expect(html).toContain('Show U1 on PCB')
  expect(html).toContain('Show U2 on PCB')
  expect(html).toContain('First detail')
  expect(html).toContain('Second detail')
})

function blockedGate(overrides: Partial<Gate> = {}): Gate {
  return gate({
    status: 'blocked',
    steps: stepIds.map((id) => step(id, id === 'pcbway_rules' ? { status: 'partial' } : {})),
    blockers: [{ code: 'pcbway_gap', message: 'Missing stackup note', step: 'pcbway_rules', ref: 'U1' }],
    ...overrides,
  })
}

afterEach(() => { vi.restoreAllMocks() })

describe('revision selection', () => {
  it('treats history[0] as current when an older revision is selected', () => {
    const data = project([job({ revision: older, gate: gate({ revision: older, steps: stepIds.map((id) => step(id, { revision: older })) }) })], older)
    const view = packageView(data)
    expect(view.state).toBe('stale')
    expect(view.submissionFiles).toEqual([])
    expect(view.summary).toContain(shortCurrent)
    const guard = packageRunGuard(data, older, false, view)
    expect(guard.enabled).toBe(false)
    expect(guard.reason).toContain('older revision')
  })

  it('does not link blocker refs when the result is stale', () => {
    const data = project([job({ gate: blockedGate({ revision: older, steps: stepIds.map((id) => step(id, { revision: older })) }) })])
    const html = render(data)
    expect(data.revision).toBe(current)
    expect(html).toContain('U1')
    expect(html).not.toContain('Show U1 on PCB')
  })
})

describe('latest manufacturing job', () => {
  it('shows a newer failed job with its blockers instead of an older eligible gate', () => {
    const failed = job({ id: 'job-2', status: 'failed', files: [], findings: [{ severity: 'error', code: 'drc_short', message: 'Pad short to GND', ref: 'U1' }] })
    const data = project([failed, job({ gate: gate() })])
    const view = packageView(data)
    expect(view.state).toBe('blocked')
    expect(view.blockers.map((blocker) => blocker.code)).toEqual(['job_not_ready', 'drc_short'])
    expect(view.submissionFiles).toEqual([])
    expect(view.steps).toEqual([])
  })

  it('never falls back to an older gate when the newest manufacturing job has no gate', () => {
    const data = project([job({ id: 'job-2', status: 'partial', files: [] }), job({ gate: gate() })])
    expect(packageView(data).state).toBe('blocked')
  })

  it('ignores a newer historical running job while the current eligible job stays eligible', () => {
    const data = project([job({ id: 'job-old', revision: older, status: 'running' }), job({ gate: gate() })])
    const view = packageView(data)
    expect(view.state).toBe('eligible')
    expect(view.jobId).toBe('job-1')
    expect(view.submissionFiles).toEqual(['pcbway-submission.zip'])
    expect(render(data)).toContain('data-package-state="eligible"')
  })

  it('ignores a newer historical finished job and keeps the current eligible result', () => {
    const olderGate = gate({ revision: older, job_id: 'job-old', steps: stepIds.map((id) => step(id, { revision: older, job_id: 'job-old' })) })
    const data = project([job({ id: 'job-old', revision: older, gate: olderGate }), job({ gate: gate() })])
    const view = packageView(data)
    expect(view.state).toBe('eligible')
    expect(view.jobId).toBe('job-1')
    expect(view.submissionFiles).toEqual(['pcbway-submission.zip'])
  })

  it('shows the latest attempt for the displayed revision when it is running', () => {
    const data = project([job({ id: 'job-2', status: 'running' }), job({ gate: gate() })])
    expect(packageView(data).state).toBe('running')
  })

  it('never shows running for an unrelated historical job when the current revision has no job', () => {
    const view = packageView(project([job({ id: 'job-old', revision: older, status: 'running' })]))
    expect(view.state).toBe('idle')
    expect(view.summary).toBe('Not run for this revision')
  })

  it('falls back to a historical finished result as stale without submission files', () => {
    const olderGate = gate({ revision: older, job_id: 'job-old', steps: stepIds.map((id) => step(id, { revision: older, job_id: 'job-old' })) })
    const view = packageView(project([job({ id: 'job-old', revision: older, gate: olderGate })]))
    expect(view.state).toBe('stale')
    expect(view.submissionFiles).toEqual([])
    expect(view.reviewFiles).toEqual(['pcbway-review.zip', 'manifest.json'])
  })

  it('shows the idle explanation when the newest ready job has no gate', () => {
    const view = packageView(project([job({ gate: undefined })]))
    expect(view.state).toBe('idle')
    expect(view.summary).toBe('Not run for this revision')
  })
})

describe('eligibility', () => {
  it('treats a withheld submission as a consequence of upstream blockers', () => {
    const steps = stepIds.map(id => step(id, id === 'submission_package' ? { status: 'skipped' } : {}))
    const view = packageView(project([job({ status: 'partial', files: ['pcbway-review.zip'], gate: blockedGate({ steps, submission_files: [] }) })]))
    expect(view.blockers.map(item => item.code)).toEqual(['pcbway_gap'])
    expect(view.consequences?.map(item => item.code)).toEqual(['submission_withheld'])
  })

  it('flags a missing eligible submission as inconsistent', () => {
    const view = packageView(project([job({ files: ['pcbway-review.zip'], gate: gate() })]))
    expect(view.missingSubmission).toBe(true)
    expect(view.blockers.map(item => item.code)).toEqual(expect.arrayContaining(['submission_missing', 'ui_inconsistent_gate']))
  })

  it('deduplicates actions by evidence, responsible person and step', () => {
    const blockers = [
      { code: 'one', message: 'First', step: 'checks', evidence_id: 'ev', responsible: 'Reviewer', ref: 'U1', details: ['First detail'] },
      { code: 'two', message: 'Second', step: 'checks', evidence_id: 'ev', responsible: 'Reviewer', refs: ['U2'], details: ['Second detail'] },
      { code: 'three', message: 'Third', step: 'checks', evidence_id: 'ev', responsible: 'Designer' },
    ]
    const view = packageView(project([job({ gate: blockedGate({ blockers, steps: stepIds.map(id => step(id)) }) })]))
    expect(view.actions).toHaveLength(2)
    expect(view.actions?.[0]).toMatchObject({ refs: ['U1', 'U2'], details: ['First detail', 'Second detail'] })
  })

  it('displays native checks and skipped qualification evidence', () => {
    const steps = stepIds.map(id => step(id, id === 'simulation' ? { status: 'skipped', skipped: [{ cause: 'Approval missing', cases: ['start/nominal', 'start/hot', 'start/cold'] }] } : {}))
    const data = project([job({ gate: blockedGate({ steps, native_checks: { state: 'unknown', erc: null, drc: null, parity: null } }) })])
    const html = render(data)
    expect(html).toContain('data-gate-part="kicad"')
    expect(html).toContain('>Unknown<')
    expect(html).toContain('3 release cases not run:')
    expect(html).toContain('<span class="mono">start/nominal</span>')
    expect(html).toContain('<span class="mono">start/hot</span> and 1 more')
    expect(html).toContain('data-gate-detail="checks"')
    expect(html).toContain('data-gate-detail="skipped"')
    expect(html).toContain('<span class="badge" data-status="neutral">Not checked</span>')
    expect(html).toContain('<span class="badge" data-status="warning">Open</span>')
  })
  it('withholds saved submission until current firmware exactly matches its evidence', () => {
    const evidence = { status: 'pass', rows: [], blockers: [], fingerprint: 'first' } as const
    const data = project([job({ gate: gate({ firmware: evidence }) })])
    const view = packageView(data)
    expect(revalidatePackageView(data, view, null).submissionFiles).toEqual([])
    expect(revalidatePackageView(data, view, { ...evidence, rows: [], blockers: [], fingerprint: 'changed', can_review: false }).submissionFiles).toEqual([])
    expect(revalidatePackageView(data, view, { ...evidence, rows: [], blockers: [], fingerprint: 'changed', can_review: false }).steps.find(item => item.id === 'firmware')?.status).toBe('stale')
    expect(revalidatePackageView(data, view, { ...evidence, status: 'exception', rows: [], blockers: [], can_review: false }).submissionFiles).toEqual([])
    expect(revalidatePackageView(data, view, { ...evidence, rows: [], blockers: [], can_review: true }).submissionFiles).toEqual(['pcbway-submission.zip'])
  })
  it('withholds submission when firmware qualification is missing', () => {
    const steps = stepIds.filter(id => id !== 'firmware').map(id => step(id))
    const view = packageView(project([job({ gate: gate({ steps }) })]))
    expect(view.state).toBe('blocked')
    expect(view.submissionFiles).toEqual([])
  })

  it('distinguishes eligible firmware exceptions from passing firmware', () => {
    const data = project([job({ gate: gate({ firmware: { status: 'exception' } }) })])
    const view = packageView(data)
    expect(view.state).toBe('eligible')
    expect(view.summary).toContain('with firmware exceptions')
    expect(view.steps.find(item => item.id === 'firmware')?.status).toBe('exception')
  })
  it('is ready for operator review only when every condition holds', () => {
    const view = packageView(project([job({ gate: gate() })]))
    expect(view.state).toBe('eligible')
    expect(view.summary).toBe(`Ready for operator review at revision ${shortCurrent}`)
    expect(view.submissionFiles).toEqual(['pcbway-submission.zip'])
  })

  it('requires a ready job', () => {
    const view = packageView(project([job({ status: 'partial', gate: gate() })]))
    expect(view.state).toBe('blocked')
    expect(view.blockers.map((blocker) => blocker.code)).toContain('job_not_ready')
    expect(view.submissionFiles).toEqual([])
  })

  it('requires the submission ZIP in the job output', () => {
    const view = packageView(project([job({ files: ['pcbway-review.zip'], gate: gate() })]))
    expect(view.state).toBe('blocked')
    expect(view.blockers.map((blocker) => blocker.code)).toContain('submission_missing')
  })

  it.each(['partial', 'unsupported', 'unverified', 'skipped'] as const)('blocks when the evidence step is %s', (status) => {
    const steps = stepIds.map((id) => step(id, id === 'pcbway_rules' ? { status } : {}))
    const view = packageView(project([job({ gate: gate({ steps }) })]))
    expect(view.state).toBe('blocked')
    expect(view.blockers.map((blocker) => blocker.code)).toEqual(expect.arrayContaining(['step_pcbway_rules', 'ui_inconsistent_gate']))
    expect(view.submissionFiles).toEqual([])
  })

  it('treats a step bound to another revision as stale', () => {
    const steps = stepIds.map((id) => step(id, id === 'simulation' ? { revision: older } : {}))
    const view = packageView(project([job({ gate: gate({ steps }) })]))
    expect(view.state).toBe('stale')
    expect(view.submissionFiles).toEqual([])
  })

  it('withholds submission when the step job does not match the gate job', () => {
    const steps = stepIds.map((id) => step(id, id === 'checks' ? { job_id: 'other-job' } : {}))
    const view = packageView(project([job({ gate: gate({ steps }) })]))
    expect(view.state).toBe('blocked')
    expect(view.submissionFiles).toEqual([])
  })

  it('keeps the review ZIP alone and withholds submission on a blocked gate', () => {
    const view = packageView(project([job({ gate: blockedGate({ review_files: ['pcbway-review.zip', 'pcbway-submission.zip'] }) })]))
    expect(view.state).toBe('blocked')
    expect(view.summary).toBe('Blocked by 1 issue')
    expect(view.submissionFiles).toEqual([])
    expect(view.reviewFiles).toEqual(['pcbway-review.zip'])
  })
})

describe('guards, history and checks line', () => {
  it('disables running while a job is busy or running', () => {
    const running = project([job({ status: 'running' })])
    expect(packageRunGuard(running, current, false, packageView(running)).enabled).toBe(false)
    const idle = project([job({ gate: undefined })])
    expect(packageRunGuard(idle, current, true, packageView(idle)).enabled).toBe(false)
    expect(packageRunGuard(idle, current, false, packageView(idle)).enabled).toBe(true)
  })

  it('never lists the submission ZIP in job history and dedupes files', () => {
    const eligibleJob = job({ files: ['pcbway-review.zip', 'pcbway-submission.zip', 'pcbway-review.zip'], gate: gate() })
    expect(historyFiles(eligibleJob)).toEqual(['pcbway-review.zip'])
    expect(historyFiles(job({ files: ['pcbway-submission.zip'] }))).toEqual([])
  })

  it('tags manufacturing jobs as submission only when eligible and current', () => {
    const data = project([job({ gate: gate() })])
    expect(jobTag(data.jobs[0], packageView(data))).toBe('submission')
    const blocked = project([job({ gate: blockedGate() })])
    expect(jobTag(blocked.jobs[0], packageView(blocked))).toBe('review only')
    expect(jobTag(job({ kind: 'preview' }), packageView(data))).toBeUndefined()
  })

  it('summarises a failed latest run on the Checks tab', () => {
    const data = project([job({ status: 'failed', files: [] })])
    const view = packageView(data)
    expect(view.state).toBe('blocked')
    expect(view.summary).toBe('Blocked by 1 issue')
  })
})

describe('blockers and copy', () => {
  it('groups repeated blockers with a count and unique keys', () => {
    const repeated = { code: 'drc', message: 'Clearance', step: 'checks', ref: 'C1' }
    const groups = groupBlockers([repeated, repeated, repeated, { ...repeated, ref: 'C2' }])
    expect(groups.map((group) => [group.blocker.ref, group.count])).toEqual([['C1', 3], ['C2', 1]])
    expect(new Set(groups.map((group) => group.key)).size).toBe(groups.length)
  })

  it('labels copy feedback', () => {
    expect(copyLabel('idle')).toBe('Copy')
    expect(copyLabel('copied')).toBe('Copied')
    expect(copyLabel('failed')).toBe('Copy failed')
  })
})

describe('panel render', () => {
  it('renders the hooks, list roles and no submit or order wording when eligible', () => {
    const data = project([job({ gate: gate() })])
    const html = render(data)
    for (const hook of ['id="package-panel"', 'id="package-summary"', 'id="package-run"', 'id="package-revision"', 'id="package-steps"', 'id="package-submission"', 'id="package-review"', 'data-gate-step="submission_package"', 'data-file-name="pcbway-submission.zip"', 'data-file-name="pcbway-review.zip"', 'role="list"']) {
      expect(html).toContain(hook)
    }
    expect(html).toContain('Ready for operator review')
    expect(html).not.toContain('Submit<')
    expect(html).not.toContain('Order')
  })

  it('shows the disclaimer before the submission download', () => {
    const html = render(project([job({ gate: gate() })]))
    expect(html.indexOf('No order is placed')).toBeLessThan(html.indexOf('data-file-name="pcbway-submission.zip"'))
  })

  it('exposes semantic hooks on the submission and review file lists', () => {
    const html = render(project([job({ gate: gate() })]))
    expect(html).toContain('id="package-submission-files"')
    expect(html).toContain('id="package-review-files"')
  })

  it('distinguishes blocker rows that share a code by their content', () => {
    const first = { code: 'drc_short', message: 'Pad short to GND', step: 'checks', ref: 'U1' }
    const second = { code: 'drc_short', message: 'Pad short to GND', step: 'checks', ref: 'U2' }
    const html = render(project([job({ gate: blockedGate({ blockers: [first, second] }) })]))
    const rows = html.match(/data-blocker-code="drc_short"[^>]*data-blocker-key="[^"]*"/g) ?? []
    expect(rows).toHaveLength(2)
    expect(new Set(rows.map((row) => row.match(/data-blocker-key="([^"]*)"/)?.[1])).size).toBe(2)
  })

  it('renders no submission section and no submission file when blocked', () => {
    const html = render(project([job({ gate: blockedGate({ review_files: ['pcbway-review.zip', 'pcbway-submission.zip'] }) })]))
    expect(html).toContain('data-blocker-code="pcbway_gap"')
    expect(html).not.toContain('id="package-submission"')
    expect(html).not.toContain('pcbway-submission.zip')
  })

  it('running shows no invented progress counts or dimming', () => {
    const html = render(project([job({ status: 'running' })]))
    expect(html).toContain('Running…')
    expect(html).not.toMatch(/of 5|step \d/)
    expect(html).not.toContain('package-dimmed')
  })

  it('idle explains what Run does', () => {
    const html = render(project([job({ gate: undefined })]))
    expect(html).toContain('Runs engineering checks')
  })

  it('renders repeated blockers once and no duplicate keys', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const repeated = { code: 'drc', message: 'Clearance', step: 'checks', ref: 'C1' }
    const data = project([job({ gate: blockedGate({ blockers: [repeated, repeated, repeated], review_files: ['pcbway-review.zip', 'pcbway-review.zip'] }) })])
    const html = render(data)
    expect(html.match(/data-blocker-code="drc"/g)).toHaveLength(1)
    expect(html).toContain('× 3')
    expect(html.match(/data-file-name="pcbway-review.zip"/g)).toHaveLength(1)
    expect(spy.mock.calls.filter((args) => String(args[0]).includes('same key'))).toHaveLength(0)
  })

  it('does not link blocker refs when stale and uses the step label', () => {
    const data = project([job({ gate: blockedGate({ revision: older, steps: stepIds.map((id) => step(id, { revision: older })) }) })], older)
    const html = render(data)
    expect(html).not.toContain('Show U1 on PCB')
    expect(html).toContain('pcbway_rules label')
  })
})
