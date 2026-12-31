import { describe, expect, it } from 'vitest'
import { canDisclosePackageBuild, copyLabel, displayVendor, failedRunTermination, fabricationAriaSummary, fabricationSummaryItems, filterRevisionGroups, groupJobFiles, hasFailedFirmware, hasLivePreBuildBlockers, historyFiles, isReservedProfileVendor, isRetryableTermination, needsLabel, normalizeGateText, packageActions, packageBlockers, packageDisclaimer, packageRunGuard, packageView, passedChecks, releaseBlockerCount, resolveFabricationTarget, retryAdvice, revalidatePackageView, revisionFiles, sameFabricationTarget, stepDetail } from './package'
import type { ProjectReview, ReviewItem } from './engineeringReview'
import type { FirmwareQualification } from './firmwareLive'
import type { Finding, Gate, GateAction, GateStep, GateStepId, Job, JobTermination, Project, ReleaseDecisionsView } from './types'

it('resolves and compares manufacturing targets and formats their summaries', () => {
  const fallback = resolveFabricationTarget()
  expect(fallback).toEqual({ profile: 'generic', scope: 'assembly', vendor: null, is_default: true })
  const target = resolveFabricationTarget({ fabrication: { profile: 'generic', scope: 'bare_board', vendor: 'Eurocircuits' } })
  expect(target.is_default).toBe(false)
  expect(sameFabricationTarget(target, { ...target, vendor: null })).toBe(false)
  expect(sameFabricationTarget(target, { ...target })).toBe(true)
  expect(fabricationSummaryItems(target)).toEqual(['Generic', 'Eurocircuits', 'Bare board'])
  expect(fabricationSummaryItems(fallback, { includeDefault: true })).toEqual(['Generic', 'Fabrication & assembly', 'Default'])
  expect(fabricationAriaSummary(fallback)).toBe('Generic, Fabrication and assembly')
  expect(isReservedProfileVendor(' OSH PARK ')).toBe(true)
  expect(isReservedProfileVendor('Eurocircuits')).toBe(false)
  for (const vendor of ['generic', 'JLCPCB', 'PCBWay', 'oshpark']) expect(isReservedProfileVendor(vendor)).toBe(true)
  expect(resolveFabricationTarget({ fabrication: null })).toEqual(fallback)
  expect(fabricationSummaryItems({ ...target, profile: 'jlcpcb' })).toEqual(['JLCPCB', 'Bare board'])
})

it('includes decided PCBWay choices in target summaries and comparisons', () => {
  const choices = { process: 'standard' as const, outer_copper_oz: 1 as const, solder_mask_color: 'black' as const }
  const target = resolveFabricationTarget({ fabrication: { profile: 'pcbway', scope: 'assembly', pcbway: choices } })
  expect(fabricationSummaryItems(target)).toEqual(['PCBWay', 'Standard PCB', '1 oz', 'Black mask', 'Fabrication & assembly'])
  expect(fabricationAriaSummary(target)).toContain('Standard PCB, 1 oz, Black mask')
  expect(fabricationAriaSummary({ ...target, pcbway: { ...choices, solder_mask_color: 'other' } })).toContain('Other mask color')
  expect(sameFabricationTarget(target, { ...target, pcbway: { ...choices, solder_mask_color: 'green' } })).toBe(false)
  expect(sameFabricationTarget({ ...target, pcbway: null }, { ...target, pcbway: { process: null, outer_copper_oz: null, solder_mask_color: null } })).toBe(true)
})

// Realistic API shape: history is newest-first, history[0] is current, project.revision is the selected one.
const current = 'a'.repeat(40)
const older = 'b'.repeat(40)
const stepIds: GateStepId[] = ['checks', 'simulation', 'firmware', 'manufacturing_rules', 'review_package', 'submission_package']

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
    review_files: ['manufacturing-review.zip', 'manifest.json'],
    submission_files: ['manufacturing-submission.zip'],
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
    files: ['manufacturing-review.zip', 'manufacturing-submission.zip', 'simulation.json', 'manufacturing-checklist.md'],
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

it('retains the gate target for current, running and stale views', () => {
  const fabrication = { profile: 'oshpark' as const, scope: 'bare_board' as const, vendor: null, is_default: false }
  const savedGate = gate({ fabrication })
  expect(packageView(project([job({ gate: savedGate })])).fabrication).toEqual(fabrication)
  expect(packageView(project([job({ status: 'running', gate: savedGate })])).fabrication).toEqual(fabrication)
  expect(packageView(project([job({ revision: older, gate: { ...savedGate, revision: older } })])).fabrication).toEqual(fabrication)
})

it('keeps the gate target on a blocked view and passes is_default through', () => {
  const fabrication = { profile: 'generic' as const, scope: 'assembly' as const, vendor: null, is_default: true }
  const view = packageView(project([job({ gate: blockedGate({ fabrication }) })]))
  expect(view.state).toBe('blocked')
  expect(view.fabrication).toEqual(fabrication)
})

describe('packageDisclaimer and displayVendor', () => {
  const base = 'Trace places no order. Verify the package before fabrication.'

  it('adds the prototype limit and the checked profile, never a vendor confirmation', () => {
    expect(packageDisclaimer(undefined, { profile: 'generic' })).toBe(base)
    expect(packageDisclaimer('production', { profile: 'generic' })).toBe(base)
    expect(packageDisclaimer('first_article', { profile: 'generic' })).toBe(`${base} Prototype only — not for production.`)
    expect(packageDisclaimer('production', { profile: 'pcbway' })).toBe(`${base} Checked against Trace's PCBWay profile, not confirmed by PCBWay.`)
    expect(packageDisclaimer('first_article', { profile: 'oshpark' })).toBe(`${base} Prototype only — not for production. Checked against Trace's OSH Park profile, not confirmed by OSH Park.`)
  })

  it('names a vendor only on a generic target', () => {
    expect(displayVendor({ profile: 'generic', vendor: 'Acme' })).toBe('Acme')
    expect(displayVendor({ profile: 'generic', vendor: null })).toBeNull()
    expect(displayVendor({ profile: 'jlcpcb', vendor: 'Acme' })).toBeNull()
  })
})

describe('first-article package', () => {
  const archive = 'manufacturing-first-article.zip'
  const approval = { revision: current, fingerprint: 'fingerprint', approved_by: 'owner', approved_at: '2026-01-01', deferred: [] }
  const prototypeGate = () => gate({ release: 'first_article', first_article: approval, exploratory: ['uncorrelated'], excluded: ['H1'], submission_files: [archive] } as Partial<Gate>)
  const prototypeJob = () => job({ release: 'first_article', gate: prototypeGate(), files: ['manufacturing-review.zip', archive, 'board.gbr'] } as Partial<Job>)

  it('permits a validated first-article archive and labels its evidence', () => {
    const source = prototypeJob()
    const view = packageView(project([source]))
    expect(view).toMatchObject({ state: 'eligible', release: 'first_article', submissionFiles: [archive], exploratory: ['uncorrelated'], excluded: ['H1'] })
    expect(view.summary.toLowerCase()).toContain('first article')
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
    source.gate = { ...prototypeGate(), review_files: [archive, 'manufacturing-submission.zip', 'manufacturing-review.zip'] }
    expect(packageView(project([source])).reviewFiles).toEqual(['manufacturing-review.zip'])
    expect(historyFiles(source)).not.toContain(archive)
    expect(historyFiles(job({ files: [archive] }))).toEqual([])
    expect(revisionFiles([source], current).groups.flatMap(group => group.files.map(file => file.name))).not.toContain(archive)
  })

  it('never exposes prototype archives from a production gate', () => {
    const source = job({ gate: gate({ submission_files: ['manufacturing-submission.zip', archive] }), files: ['manufacturing-submission.zip', archive] })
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
    expect(view.submissionFiles).toContain('manufacturing-submission.zip')
  })
})

describe('revision files', () => {
  it('merges newest files in run order, excludes submission files and computes source status', () => {
    const jobs = [
      job({ id: 'new', kind: 'preview', status: 'partial', files: ['pcb.svg', 'schematic.svg', 'manufacturing-submission.zip'] }),
      job({ id: 'old', kind: 'preview', status: 'failed', files: ['pcb.svg', 'board.glb', 'pcb-F_Cu.svg'] }),
    ]
    const result = revisionFiles(jobs, current)
    expect(result).toEqual({ revision: current, fallback: false, pending: false, failedRuns: [], groups: [
      { id: 'design', label: 'Design & 3D', defaultFolded: false, status: 'failed', files: [{ name: 'pcb.svg', jobId: 'new' }, { name: 'schematic.svg', jobId: 'new' }, { name: 'board.glb', jobId: 'old' }] },
      { id: 'layers', label: 'PCB layers', defaultFolded: true, status: 'failed', files: [{ name: 'pcb-F_Cu.svg', jobId: 'old' }] },
    ] })
  })

  it.each(['failed', 'partial', 'running', 'queued', 'ready'] as const)('orders severity with %s as worst', status => {
    const order = ['failed', 'partial', 'running', 'queued', 'ready'] as const
    const jobs = order.slice(order.indexOf(status)).map((value, i) => job({ id: value, status: value, files: [`file${i}.png`] }))
    expect(revisionFiles(jobs, current).groups[0].status).toBe(status)
  })

  it('falls back to all runs of the newest revision with visible files while retaining pending', () => {
    const jobs = [job({ status: 'running', files: ['manufacturing-submission.zip'] }), job({ id: 'old1', revision: older, files: ['pcb.svg'] }), job({ id: 'old2', revision: older, files: ['schematic.svg'] })]
    expect(revisionFiles(jobs, current)).toMatchObject({ revision: older, fallback: true, pending: true, groups: [{ files: [{ name: 'pcb.svg', jobId: 'old1' }, { name: 'schematic.svg', jobId: 'old2' }] }] })
    expect(revisionFiles([job({ status: 'queued', files: [] })], current)).toEqual({ revision: current, fallback: false, pending: true, groups: [], failedRuns: [] })
    expect(revisionFiles([], current)).toEqual({ revision: current, fallback: false, pending: false, groups: [], failedRuns: [] })
    expect(revisionFiles([job({ status: 'ready', files: [] }), job({ status: 'running', files: [] })], current).pending).toBe(false)
  })

  it('reports only newest failed runs of each kind that contribute no files', () => {
    const failed = job({ id: 'failed', kind: 'preview', status: 'failed', files: [] })
    const ready = job({ id: 'ready', kind: 'preview', files: ['pcb.svg'] })
    const result = revisionFiles([failed, ready], current)
    expect(result.failedRuns).toEqual(['preview'])
    expect(result.groups[0]).toMatchObject({ status: 'ready', files: [{ name: 'pcb.svg', jobId: 'ready' }] })
    expect(revisionFiles([{ ...failed, files: ['pcb.svg'] }, ready], current).failedRuns).toEqual([])
    expect(revisionFiles([{ ...failed, kind: 'manufacturing' }, ready], current).failedRuns).toEqual(['manufacturing'])
    expect(revisionFiles([{ ...failed, revision: older }, ready], current).failedRuns).toEqual([])
    expect(revisionFiles([ready, failed], current).failedRuns).toEqual([])
    expect(revisionFiles([failed, { ...failed, id: 'm', kind: 'manufacturing' }], current).failedRuns).toEqual(['preview', 'manufacturing'])
  })

  it('filters groups case-insensitively while preserving group metadata', () => {
    const groups = revisionFiles([job({ kind: 'preview', files: ['pcb.svg', 'schematic.svg', 'pcb-F_Cu.svg', 'drc.json'] })], current).groups
    const one = filterRevisionGroups(groups, ' SCHEMATIC ')
    expect(one).toHaveLength(1)
    expect(one[0].files.map(file => file.name)).toEqual(['schematic.svg'])
    const across = filterRevisionGroups(groups, 'PCB')
    expect(across.map(group => group.id)).toEqual(['design', 'layers'])
    expect(across[1]).toMatchObject({ defaultFolded: true, status: 'ready', files: [{ name: 'pcb-F_Cu.svg' }] })
    expect(filterRevisionGroups(groups, 'missing')).toEqual([])
    expect(filterRevisionGroups(groups, '  ')).toBe(groups)
    const partial = [{ ...groups[0], status: 'partial' as const }]
    expect(filterRevisionGroups(partial, 'pcb')[0]).toMatchObject({ status: 'partial', defaultFolded: false })
  })

  it('uses a visible failed status for an unexpected source status', () => {
    const unexpected = job({ status: 'unknown' as Job['status'], files: ['pcb.svg'] })
    expect(revisionFiles([unexpected], current).groups[0].status).toBe('failed')
  })
})

function blockedGate(overrides: Partial<Gate> = {}): Gate {
  return gate({
    status: 'blocked',
    steps: stepIds.map((id) => step(id, id === 'manufacturing_rules' ? { status: 'partial' } : {})),
    blockers: [{ code: 'manufacturing_gap', message: 'Missing stackup note', step: 'manufacturing_rules', ref: 'U1' }],
    ...overrides,
  })
}

describe('revision selection', () => {
  it('treats history[0] as current when an older revision is selected', () => {
    const data = project([job({ revision: older, gate: gate({ revision: older, steps: stepIds.map((id) => step(id, { revision: older })) }) })], older)
    const view = packageView(data)
    expect(view.state).toBe('stale')
    expect(view.submissionFiles).toEqual([])
    expect(view.summary).toContain('Rev. 2')
    expect(view.summary).not.toContain(current.slice(0, 12))
    const guard = packageRunGuard(data, older, false, view)
    expect(guard.enabled).toBe(false)
    expect(guard.reason).toContain('older revision')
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
    expect(view.submissionFiles).toEqual(['manufacturing-submission.zip'])
  })

  it('ignores a newer historical finished job and keeps the current eligible result', () => {
    const olderGate = gate({ revision: older, job_id: 'job-old', steps: stepIds.map((id) => step(id, { revision: older, job_id: 'job-old' })) })
    const data = project([job({ id: 'job-old', revision: older, gate: olderGate }), job({ gate: gate() })])
    const view = packageView(data)
    expect(view.state).toBe('eligible')
    expect(view.jobId).toBe('job-1')
    expect(view.submissionFiles).toEqual(['manufacturing-submission.zip'])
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
    expect(view.reviewFiles).toEqual(['manufacturing-review.zip', 'manifest.json'])
  })

  it('shows the idle explanation when the newest ready job has no gate', () => {
    const view = packageView(project([job({ gate: undefined })]))
    expect(view.state).toBe('idle')
    expect(view.summary).toBe('Not run for this revision')
  })
})

describe('eligibility', () => {
  it('does not count a withheld submission as another blocker', () => {
    const steps = stepIds.map(id => step(id, id === 'submission_package' ? { status: 'skipped' } : {}))
    const view = packageView(project([job({ status: 'partial', files: ['manufacturing-review.zip'], gate: blockedGate({ steps, submission_files: [] }) })]))
    expect(view.blockers.map(item => item.code)).toEqual(['manufacturing_gap'])
    expect(view.summary).toBe('Blocked')
    expect(JSON.stringify([view.summary, view.blockers, view.actions])).not.toContain('manufacturing-review.zip')
  })

  it('flags a missing eligible submission as inconsistent', () => {
    const view = packageView(project([job({ files: ['manufacturing-review.zip'], gate: gate() })]))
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
    expect(view.actions?.[0]).toMatchObject({ refs: ['U1', 'U2'], details: ['First detail', 'Second', 'Second detail'] })
    expect(view.summary).toBe('Blocked')
  })

  it('withholds saved submission until current firmware exactly matches its evidence', () => {
    const evidence = { status: 'pass', rows: [], blockers: [], fingerprint: 'first' } as const
    const data = project([job({ gate: gate({ firmware: evidence }) })])
    const view = packageView(data)
    const revalidated = (qualification: FirmwareQualification | null, error = '') => revalidatePackageView(data, view, { qualification, error })
    const loaded: FirmwareQualification = { ...evidence, rows: [], blockers: [], can_review: true }
    expect(revalidated(loaded)).toBe(view)
    for (const changed of [{ ...loaded, fingerprint: 'changed' }, { ...loaded, status: 'exception' as const }]) {
      expect(revalidated(changed)).toMatchObject({ state: 'blocked', submissionFiles: [], blockers: [{ code: 'firmware_changed' }] })
      expect(revalidated(changed).steps.find(item => item.id === 'firmware')?.status).toBe('stale')
    }
    expect(revalidated(null, 'Offline')).toMatchObject({ state: 'blocked', submissionFiles: [], summary: 'Could not check the current firmware qualification.' })
  })

  it('withholds the submission without a blocker while the firmware state loads', () => {
    const data = project([job({ gate: gate() })])
    const view = revalidatePackageView(data, packageView(data), { qualification: null, error: '' })
    expect(view).toMatchObject({ state: 'eligible', checkingFirmware: true, submissionFiles: [], blockers: [] })
    expect(releaseBlockerCount({ ...noBlockers, view, review: reviewOf([]) })).toBe(0)
    expect(passedChecks({ ...noBlockers, view, review: null })).not.toContain('Firmware runs passed, emulated')
  })

  it('recognizes a consumed bypass only for its own job while it remains in history', () => {
    const decision = { id: 'd', item_id: 'simulation:reset', kind: 'bypass' as const, reason: 'Known', author: { kind: 'person' as const }, created: '2026-01-01T00:00:00Z', revision: current, job_id: 'job-1' }
    const item = { id: 'simulation:reset', kind: 'simulation' as const, title: 'Reset warning', detail: 'Outside range', decision }
    const snapshot: ReleaseDecisionsView = { revision: current, fingerprint: 'f', items: [item], history: [decision] }
    const evidence = { status: 'pass', rows: [], blockers: [], fingerprint: 'fw' }
    const data = project([job({ gate: gate({ firmware: evidence, release_decisions: snapshot }) })])
    const view = packageView(data)
    const live = { ...snapshot, fingerprint: 'consumed', items: [{ ...item, decision: null }] }
    const qualification = { ...evidence, can_review: true } as FirmwareQualification
    expect(revalidatePackageView(data, view, { qualification, error: '' }, null)).toMatchObject({ checkingFirmware: true, submissionFiles: [] })
    expect(revalidatePackageView(data, view, { qualification, error: '' }, live).submissionFiles).toContain('manufacturing-submission.zip')
    const next = { ...decision, id: 'next', job_id: null }
    const renewed = { ...live, items: [{ ...item, decision: next }], history: [decision, next] }
    expect(revalidatePackageView(data, view, { qualification, error: '' }, renewed).submissionFiles).toEqual([])
    expect(revalidatePackageView(data, view, { qualification, error: '' }, { ...live, history: [{ ...decision, withdrawn: true }] }).submissionFiles).toEqual([])
    expect(revalidatePackageView(data, view, { qualification, error: '' }, { ...live, history: [] }).submissionFiles).toEqual([])
    expect(revalidatePackageView(data, view, { qualification, error: '' }, { ...live, history: [{ ...decision, job_id: 'other' }] }).submissionFiles).toEqual([])
    expect(revalidatePackageView(data, view, { qualification, error: '' }, { ...live, history: [{ ...decision, kind: 'risk' }] }).submissionFiles).toEqual([])
    expect(revalidatePackageView(data, view, { qualification, error: '' }, { ...live, fingerprint: 'changed', items: [{ ...item, title: 'Changed', decision: null }] }).submissionFiles).toEqual([])
    expect(canDisclosePackageBuild({ view, firmware: qualification, decisions: live })).toBe(false)
  })

  it('accepts skipped firmware, because firmware runs are optional', () => {
    const steps = stepIds.map(id => step(id, id === 'firmware' ? { status: 'skipped', detail: 'Optional — no failed firmware runs.' } : {}))
    const view = packageView(project([job({ gate: gate({ steps }) })]))
    expect(view.state).toBe('eligible')
    expect(view.submissionFiles).toEqual(['manufacturing-submission.zip'])
  })

  it.each(stepIds.filter(id => id !== 'firmware'))('does not accept a skipped %s step', id => {
    const steps = stepIds.map(other => step(other, other === id ? { status: 'skipped' } : {}))
    expect(packageView(project([job({ gate: gate({ steps }) })])).state).toBe('blocked')
  })

  it.each(['fail', 'stale', 'unverified'] as const)('does not accept a firmware step that is %s', status => {
    const steps = stepIds.map(id => step(id, id === 'firmware' ? { status } : {}))
    expect(packageView(project([job({ gate: gate({ steps }) })])).state).toBe('blocked')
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
  it('is ready only when every condition holds', () => {
    const view = packageView(project([job({ gate: gate() })]))
    expect(view.state).toBe('eligible')
    expect(view.summary).toBe('Package ready at Rev. 2')
    expect(view.submissionFiles).toEqual(['manufacturing-submission.zip'])
  })

  it('requires a ready job', () => {
    const view = packageView(project([job({ status: 'partial', gate: gate() })]))
    expect(view.state).toBe('blocked')
    expect(view.blockers.map((blocker) => blocker.code)).toContain('job_not_ready')
    expect(view.submissionFiles).toEqual([])
  })

  it('requires the submission ZIP in the job output', () => {
    const view = packageView(project([job({ files: ['manufacturing-review.zip'], gate: gate() })]))
    expect(view.state).toBe('blocked')
    expect(view.blockers.map((blocker) => blocker.code)).toContain('submission_missing')
  })

  it.each(['partial', 'unsupported', 'unverified', 'skipped'] as const)('blocks when the evidence step is %s', (status) => {
    const steps = stepIds.map((id) => step(id, id === 'manufacturing_rules' ? { status } : {}))
    const view = packageView(project([job({ gate: gate({ steps }) })]))
    expect(view.state).toBe('blocked')
    expect(view.blockers.map((blocker) => blocker.code)).toEqual(expect.arrayContaining(['step_manufacturing_rules', 'ui_inconsistent_gate']))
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
    const view = packageView(project([job({ gate: blockedGate({ review_files: ['manufacturing-review.zip', 'manufacturing-submission.zip'] }) })]))
    expect(view.state).toBe('blocked')
    expect(view.summary).toBe('Blocked')
    expect(view.submissionFiles).toEqual([])
    expect(view.reviewFiles).toEqual(['manufacturing-review.zip'])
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

  it('never lists the package ZIPs in job history and dedupes files', () => {
    const eligibleJob = job({ files: ['manufacturing-review.zip', 'manufacturing-submission.zip', 'board.gbr', 'board.gbr'], gate: gate() })
    expect(historyFiles(eligibleJob)).toEqual(['board.gbr'])
    expect(historyFiles(job({ files: ['manufacturing-submission.zip', 'manufacturing-review.zip'] }))).toEqual([])
  })

  it('summarises a failed latest run on the Checks tab', () => {
    const data = project([job({ status: 'failed', files: [] })])
    const view = packageView(data)
    expect(view.state).toBe('blocked')
    expect(view.summary).toBe('Blocked')
  })
})

describe('copy', () => {
  it('labels copy feedback', () => {
    expect(copyLabel('idle')).toBe('Copy')
    expect(copyLabel('copied')).toBe('Copied')
    expect(copyLabel('failed')).toBe('Copy failed')
  })
})

const firmwareRow = (status: string): FirmwareQualification['rows'][number] => ({ ref: 'U1', scenario: 'boot', image: 'i', status, detail: '', exception: null, can_except: false })
const firmware = (...statuses: string[]): FirmwareQualification => ({ status: 'blocked', rows: statuses.map(firmwareRow), blockers: [], fingerprint: 'f', can_review: false })
const reviewItem = (overrides: Partial<ReviewItem> = {}) => ({ id: 'power', state: 'open', required: true, disposition: null, findings: [], ...overrides }) as ReviewItem
const needs = (kind: string) => ({ needs: kind, responsible: 'Lee', action: 'Do it' }) as ReviewItem['disposition']
const reviewOf = (items: ReviewItem[], kicad: ProjectReview['kicad']['state'] = 'clean') => ({ revision: current, items, kicad: { state: kicad, erc: 0, drc: 0, parity: 0 } }) as unknown as ProjectReview
const finding = (severity: Finding['severity']) => ({ finding: { severity, code: 'x', message: 'x' }, count: 1 })
const noBlockers = { review: null, firmware: null, groupedFindings: [] }

describe('pre-build blockers', () => {
  it('counts any failed firmware row, but no optional or missing run', () => {
    expect(hasFailedFirmware(null)).toBe(false)
    expect(hasFailedFirmware(firmware())).toBe(false)
    expect(hasFailedFirmware(firmware('missing', 'unknown', 'unsupported', 'exception', 'pass'))).toBe(false)
    expect(hasFailedFirmware(firmware('pass', 'fail'))).toBe(true)
  })

  it('stays open while nothing has loaded', () => {
    expect(hasLivePreBuildBlockers(noBlockers)).toBe(false)
  })

  it.each([
    ['an error finding', { groupedFindings: [finding('error')] }, true],
    ['a warning finding', { groupedFindings: [finding('warning')] }, false],
    ['KiCad findings', { review: reviewOf([], 'findings') }, true],
    ['unknown KiCad results', { review: reviewOf([], 'unknown') }, false],
    ['an open required item', { review: reviewOf([reviewItem()]) }, false],
    ['an open item for the designer', { review: reviewOf([reviewItem({ disposition: needs('design') })]) }, false],
    ['an open built-board item', { review: reviewOf([reviewItem({ disposition: needs('built-board') })]) }, false],
    ['an open optional item', { review: reviewOf([reviewItem({ required: false })]) }, false],
    ['a resolved required item', { review: reviewOf([reviewItem({ state: 'resolved' })]) }, false],
    ['a failed firmware run', { firmware: firmware('fail') }, true],
    ['a missing firmware run', { firmware: firmware('missing') }, false],
  ])('judges %s', (_name, overrides, expected) => {
    expect(hasLivePreBuildBlockers({ ...noBlockers, ...overrides })).toBe(expected)
  })

  it('allows a blocked run to be rechecked when live blockers are gone', () => {
    const idle = packageView(project([]))
    expect(canDisclosePackageBuild({ view: idle, firmware: null })).toBe(true)
    expect(canDisclosePackageBuild({ view: { ...idle, state: 'stale' }, firmware: null })).toBe(true)
    expect(canDisclosePackageBuild({ view: { ...idle, state: 'blocked' }, firmware: null })).toBe(true)
    expect(canDisclosePackageBuild({ view: idle, firmware: firmware('fail') })).toBe(false)
  })
})

describe('package blocker groups', () => {
  const blockedView = (steps: GateStep[], blockers: Gate['blockers'], overrides: Partial<Gate> = {}) =>
    packageView(project([job({ gate: blockedGate({ steps, blockers, ...overrides }) })]))

  it('orders the active groups and leaves out what passed or is optional', () => {
    const steps = stepIds.map(id => step(id, id === 'simulation' || id === 'firmware' ? { status: 'skipped' } : id === 'manufacturing_rules' ? { status: 'fail' } : {}))
    const view = blockedView(steps, [{ code: 'gap', message: 'Gap', step: 'manufacturing_rules' }])
    const checks = { ...noBlockers, view, review: reviewOf([reviewItem()], 'findings'), firmware: firmware('missing') }
    expect(packageBlockers(checks)).toEqual({ groups: ['kicad', 'simulation', 'manufacturing'], otherActions: [] })
    expect(packageBlockers({ ...checks, firmware: firmware('fail') }).groups).toContain('firmware')
  })

  it('counts one release blocker for each card, and none once a build is offered', () => {
    const steps = stepIds.map(id => step(id, id === 'simulation' ? { status: 'skipped' } : {}))
    const gap = { code: 'gap', message: 'Gap', step: 'simulation' }
    const view = blockedView(steps, [gap, { ...gap, code: 'other', message: 'Other' }])
    const live = { ...noBlockers, review: reviewOf([reviewItem(), reviewItem({ id: 'second' })], 'findings') }
    expect(releaseBlockerCount({ ...live, view })).toBe(2)
    expect(releaseBlockerCount({ ...live, view: { ...view, state: 'idle' } })).toBe(1)
    expect(releaseBlockerCount({ ...noBlockers, view, review: reviewOf([]) })).toBe(1)
    expect(releaseBlockerCount({ ...noBlockers, view: { ...view, state: 'idle' }, review: reviewOf([], 'unknown') })).toBe(1)
    expect(releaseBlockerCount({ ...live, view: { ...view, state: 'eligible' } })).toBe(1)
    const missing = packageView(project([job({ files: ['manufacturing-review.zip'], gate: gate() })]))
    expect(releaseBlockerCount({ ...noBlockers, view: missing, review: reviewOf([]) })).toBe(1)
  })

  it('ignores a historical review action', () => {
    const view = blockedView(stepIds.map(id => step(id)), [{ code: 'pin_review', message: 'Review pins', step: 'checks', source_kind: 'decision' }])
    const result = packageBlockers({ ...noBlockers, view, review: reviewOf([]) })
    expect(result.groups).toEqual([])
    expect(result.otherActions).toEqual([])
  })

  it('ignores the last run while a new one replaces it', () => {
    const view = { ...blockedView(stepIds.map(id => step(id, { status: 'fail' })), []), state: 'running' as const }
    expect(packageBlockers({ ...noBlockers, view, review: reviewOf([], 'unknown') }).groups).toEqual([])
  })

  it('falls back to the blockers when the gate named no actions', () => {
    const view = packageView(project([job({ status: 'failed', files: [], findings: [
      { severity: 'error', code: 'short', message: 'Short on U1', ref: 'U1' }, { severity: 'error', code: 'short', message: 'Short on U2', ref: 'U2' },
    ] })]))
    expect(packageActions(view).map(action => action.code)).toEqual(['job_not_ready', 'short'])
    expect(packageActions(view)[1]).toMatchObject({ refs: ['U1', 'U2'], details: ['Short on U2'] })
  })

  it('says what passed without claiming that skipped firmware did', () => {
    const steps = stepIds.map(id => step(id, id === 'firmware' ? { status: 'skipped' } : {}))
    const view = packageView(project([job({ gate: gate({ steps }) })]))
    const checks = { ...noBlockers, view, review: reviewOf([]) }
    expect(passedChecks(checks)).toEqual(['KiCad checks clean', 'Simulation passed', 'Firmware not run (optional)', 'Manufacturing rules passed'])
    expect(passedChecks({ ...checks, view: { ...view, state: 'stale' } })).toEqual(['KiCad checks clean'])
    expect(passedChecks({ ...checks, groupedFindings: [finding('error')], firmware: firmware('fail') })).toEqual(['Simulation passed', 'Manufacturing rules passed'])
  })
})
describe('gate text', () => {
  it('drops the machine prefix, doubled stops and a repeated step name', () => {
    expect(normalizeGateText('evidence: Measure the rail.. Limit: 3 V')).toBe('Measure the rail. Limit: 3 V')
    expect(normalizeGateText('Simulation: simulation: Approval missing')).toBe('Simulation: Approval missing')
    expect(normalizeGateText('Keep the fuse rated..')).toBe('Keep the fuse rated.')
  })

  it('labels known and unknown disposition needs', () => {
    expect(needsLabel('built-board')).toBe('built board')
    expect(needsLabel('vendor')).toBe('vendor answer')
    expect(needsLabel('other-action')).toBe('other action')
  })
})

describe('gate actions', () => {
  it('keeps the whole disposition sentence and the facts that explain it when two sources merge', () => {
    const actions: GateAction[] = [
      { code: 'evidence', step: 'checks', evidence_id: 'rail', responsible: 'Lee', action: 'Measure the 5 V rail under load. Keep the fuse rated for 48 V peak.', needs: 'measurement', limit: 'Limit: 48 V peak, 0.25 A', source: 'disposition', count: 1 },
      { code: 'evidence', step: 'checks', evidence_id: 'rail', responsible: 'Lee', action: 'Measure the 5 V rail under load.', finding: '100 V connector', source: 'finding', count: 1 },
    ]
    const view = packageView(project([job({ gate: blockedGate({ actions, steps: stepIds.map(id => step(id)) }) })]))
    expect(view.actions).toHaveLength(1)
    expect(view.actions?.[0]).toMatchObject({
      action: 'Measure the 5 V rail under load. Keep the fuse rated for 48 V peak.', needs: 'measurement', limit: 'Limit: 48 V peak, 0.25 A', finding: '100 V connector', source: 'disposition',
    })
  })
})

describe('retry advice', () => {
  it('repeats only a transient stop, and a timeout is judged by whether the server was busy', () => {
    expect(isRetryableTermination({ kind: 'memory', step: 'drc.json', transient: true })).toBe(true)
    expect(isRetryableTermination({ kind: 'timeout', step: 'parity.json', transient: false })).toBe(false)
    expect(retryAdvice({ kind: 'memory', step: 'drc.json', transient: true })?.state).toBe('advised')
    expect(retryAdvice({ kind: 'memory', step: 'drc.json', transient: false })).toBeNull()
    expect(retryAdvice({ kind: 'exit', step: 'drc.json', transient: true, exit_code: 1 })).toBeNull()
    expect(retryAdvice({ kind: 'timeout', step: 'parity.json', transient: false, retry_advised: true })?.state).toBe('advised')
    expect(retryAdvice({ kind: 'timeout', step: 'parity.json', transient: false, retry_advised: false })?.state).toBe('not-advised')
    expect(retryAdvice({ kind: 'timeout', step: 'parity.json', transient: false })?.state).toBe('unknown')
    expect(retryAdvice(undefined)).toBeNull()
  })

  it('words the timeout advice for Checks and Files alike', () => {
    expect(retryAdvice({ kind: 'timeout', step: 'parity.json', transient: false, retry_advised: true })?.text).toBe('Server load was active; recheck the package in Checks once idle.')
    expect(retryAdvice({ kind: 'timeout', step: 'parity.json', transient: false, retry_advised: false })?.text).toBe('No server load was detected; retrying unchanged inputs is unlikely to help.')
  })

  it('reports the stop of the latest failed attempt that left no gate', () => {
    const termination: JobTermination = { kind: 'timeout', step: 'parity.json', transient: false, retry_advised: true }
    expect(failedRunTermination(project([job({ status: 'failed', termination })]))).toEqual(termination)
    expect(failedRunTermination(project([job({ status: 'ready', termination })]))).toBeUndefined()
  })
})
