import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { createRoot, type Root } from 'react-dom/client'
import type { ComponentProps } from 'react'
import { groupFirmwareRows, pollFirmware } from './FirmwareExceptions'
import { Package } from './Package.tsx'
import { packageView } from './package'
import { FakeNode, createTestPage, installTestPage } from './reactTestPage'
import { ApiError, type createApi } from './api'
import { usePackageTargetSession, type PackageTargetSession } from './PackageTarget'
import type { ProjectReview, ReviewItem } from './engineeringReview'
import type { FirmwareQualification } from './firmwareLive'
import type { PackageView } from './package'
import type { FirstArticle, GateAction, JobTermination, Project, SimulationReconciliation } from './types'
import { buildSimulationPrompt } from './checkPrompts'

const row: FirmwareQualification['rows'][number] = {
  ref: 'U1', scenario: 'functional', image: 'image', status: 'missing',
  detail: 'Missing coverage', exception: null, can_except: true,
}
const qualification: FirmwareQualification = {
  status: 'blocked', rows: [row], blockers: [], fingerprint: 'fingerprint', can_review: true,
}
const project = { name: 'board', revision: 'r', history: ['r'], jobs: [], design: { components: [] } } as unknown as Project
const older = { ...project, history: ['new', 'r'] }
const idle = packageView(project)
const viewOf = (overrides: Partial<PackageView>): PackageView => ({ ...idle, ...overrides })
const firmwareOf = (rows: FirmwareQualification['rows'], error = '') => ({ qualification: { ...qualification, rows }, error, reload: () => undefined })
const failedRow = { ...row, ref: 'U9', status: 'fail', detail: 'Boot timed out', can_except: false }
const openItem = (id: string, overrides: Partial<ReviewItem> = {}) => ({ id, state: 'open', required: true, disposition: null, findings: [], ...overrides }) as unknown as ReviewItem
const reviewOf = (items: ReviewItem[], kicad: Partial<ProjectReview['kicad']> = {}) => ({ revision: 'r', items, kicad: { state: 'clean', erc: 0, drc: 0, parity: 0, ...kicad } }) as unknown as ProjectReview
const errorFinding = { finding: { severity: 'error' as const, code: 'drc', message: 'Short' }, count: 1 }
const skippedSimulation = { id: 'simulation' as const, label: 'Simulation', status: 'skipped' as const, detail: '', skipped: [{ cause: 'Simulation unavailable', cases: ['a/1'] }] }

type Props = ComponentProps<typeof Package>

function panel(overrides: Partial<Props> = {}) {
  return <Package project={project} api={{} as ReturnType<typeof createApi>} firmware={firmwareOf([row])} view={idle} requestedRevision="r" busy={false}
    onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} onOpenStage={() => undefined} onOpenLab={() => undefined} {...overrides} />
}
const render = (overrides: Partial<Props> = {}) => renderToStaticMarkup(panel(overrides))
const groupsIn = (html: string) => [...html.matchAll(/data-blocker-group="([^"]+)"/g)].map(match => match[1])
const primaryButtons = (html: string) => [...html.matchAll(/<button[^>]*data-variant="primary"[^>]*>(.*?)<\/button>/g)].map(match => match[1])

describe('package phases', () => {
  it.each([
    ['running', { view: viewOf({ state: 'running' }) }],
    ['busy', { busy: true }],
    ['busy with a finished package', { busy: true, view: viewOf({ state: 'eligible', submissionFiles: ['manufacturing-submission.zip'] }) }],
  ])('shows only the build state while %s', (_name, overrides) => {
    const html = render({ ...overrides, review: reviewOf([openItem('power')]) })
    expect(html).toContain('data-status="info" data-variant="tag">Building…</span>')
    expect(groupsIn(html)).toEqual([])
    expect(html).not.toContain('1 required')
    expect(html).not.toContain('Review 1 required item')
    expect(html).not.toContain('id="package-run"')
    expect(primaryButtons(html)).toEqual([])
  })

  it('offers the download first and a rebuild second when eligible', () => {
    const html = render({ view: viewOf({ state: 'eligible', submissionFiles: ['manufacturing-submission.zip'], reviewFiles: ['manufacturing-review.zip'], excluded: ['H1'], steps: [
      { id: 'simulation', label: 'Simulation', status: 'pass', detail: '' }, { id: 'firmware', label: 'Firmware', status: 'skipped', detail: 'Optional' },
    ] }) })
    expect(html).toContain('data-status="pass" data-variant="tag">Ready</span>')
    expect(primaryButtons(html)).toEqual(['Download manufacturing-submission.zip'])
    expect(html).toMatch(/id="package-run"[^>]*data-variant="secondary"[^>]*>Rebuild</)
    expect(html).toContain('Trace places no order. Verify the package before fabrication.')
    expect(html).toMatch(/id="package-excluded">Excluded from assembly: <span class="mono">H1/)
    expect(html).toMatch(/id="package-passed"[^>]*>.*Simulation passed.*Firmware not run \(optional\)/)
    expect(html).not.toContain('Prototype only')
    expect(html).not.toContain('manufacturing-review.zip')
    expect(html).not.toContain('id="package-release"')
  })

  it('keeps the download while another job starts, and only withholds the rebuild', () => {
    const html = render({ disabled: true, view: viewOf({ state: 'eligible', submissionFiles: ['manufacturing-submission.zip'] }) })
    expect(primaryButtons(html)).toEqual(['Download manufacturing-submission.zip'])
    expect(html).not.toContain('Building…')
    expect(html).toMatch(/id="package-run"[^>]*aria-disabled="true"[^>]*>Rebuild</)
  })

  it('has one primary download when there are several files', () => {
    expect(primaryButtons(render({ view: viewOf({ state: 'eligible', submissionFiles: ['a.zip', 'b.zip'] }) }))).toEqual(['Download a.zip'])
  })

  it('is the panel of its stage tab and counts its cards, not the actions in them', () => {
    const actions = ['a', 'b', 'c'].map(code => ({ code, step: 'simulation' as const, action: code, count: 1 }))
    const html = render({ groupedFindings: [errorFinding], view: viewOf({ state: 'blocked', actions, steps: [skippedSimulation] }) })
    expect(html).toContain('role="tabpanel" aria-labelledby="checks-stage-package"')
    expect(groupsIn(html)).toHaveLength(2)
    expect(html).toContain('>2 blockers remaining</p>')
  })

  it('withholds the package without a blocker while the firmware state loads', () => {
    const html = render({ view: viewOf({ state: 'eligible', checkingFirmware: true, summary: 'Checking current firmware qualification.' }) })
    expect(html).toContain('data-status="info" data-variant="tag">Checking…</span>')
    expect(html).toContain('class="muted" aria-live="polite">Checking current firmware qualification.')
    expect(html).not.toContain('id="package-run"')
    expect(html).not.toContain('Download')
    expect(groupsIn(html)).toEqual([])
  })

  it('names the missing ZIP of its release and ends with what passed', () => {
    const html = render({ review: reviewOf([]), view: viewOf({ state: 'blocked', release: 'first_article', missingSubmission: true }) })
    expect(html).toContain('<span class="mono">manufacturing-first-article.zip</span>')
    expect(html).toMatch(/id="package-run".*id="package-passed"[^>]*>(?:(?!<\/p>).)*<\/p><\/section>$/)
  })

  it('warns that a first-article package is a prototype', () => {
    expect(render({ view: viewOf({ state: 'eligible', release: 'first_article', submissionFiles: ['manufacturing-first-article.zip'] }) })).toContain('Prototype only — not for production.')
  })

  it.each([
    ['KiCad findings', { review: reviewOf([openItem('power')], { state: 'findings', erc: 2 }) }, ['kicad'], ['View KiCad checks →']],
    ['an error finding', { groupedFindings: [errorFinding] }, ['kicad'], ['View KiCad checks →']],
    ['a failed firmware run', { firmware: firmwareOf([row, failedRow]) }, ['firmware'], []],
  ])('locks the build on %s', (_name, overrides, groups, primary) => {
    const html = render({ ...overrides, view: viewOf({ state: 'blocked', reviewFiles: ['manufacturing-review.zip'] }) })
    expect(html).toContain('<h3>Resolve remaining blockers to unlock the manufacturing package</h3>')
    expect(html).toContain('id="package-about"')
    expect(groupsIn(html)).toEqual(groups)
    expect(primaryButtons(html)).toEqual(primary)
    expect(html).not.toContain('Package build unlocks')
    expect(html).toContain('<p id="package-summary" class="sr-only"')
    expect(html).toContain('>Recheck package<')
    expect(html).not.toContain('manufacturing-review.zip')
  })

  it('names only the failed firmware rows', () => {
    const html = render({ firmware: firmwareOf([row, failedRow]) })
    expect(html).toContain('Boot timed out')
    expect(html).not.toContain('Missing coverage')
    expect(html).toContain('Open Firmware Lab →')
    expect(html).not.toContain('data-agent-prompt="firmware"')
  })

  it('offers a recheck when only the last gate blocks', () => {
    const html = render({ review: reviewOf([]), view: viewOf({ state: 'blocked', summary: 'Blocked', steps: [skippedSimulation], reviewFiles: ['manufacturing-review.zip'] }) })
    expect(groupsIn(html)).toEqual(['simulation'])
    expect(html).toContain('data-gate-detail="skipped"')
    expect(html).toContain('Open Lab →')
    expect(html).toContain('data-agent-prompt="simulation"')
    expect(html).toMatch(/id="package-run"[^>]*data-variant="secondary"[^>]*>Recheck package</)
    expect(html).toContain('1 blocker remaining')
    expect(primaryButtons(html)).toEqual([])
    expect(html).not.toContain('manufacturing-review.zip')
  })

  it('shows decision controls without a duplicate simulation failure card', () => {
    const item = { id: 'simulation:x', kind: 'simulation' as const, title: 'Correction warning', detail: 'Outside range', decision: null }
    const data = { revision: 'r', fingerprint: 'f', items: [item], history: [] }
    const decisions = { data, error: '', loading: false, saving: false, reload: () => undefined, record: async () => false, withdraw: async () => false }
    const html = render({ decisions, view: viewOf({ state: 'blocked', automaticGate: true, gateDecisions: data,
      steps: [{ id: 'simulation', label: 'Simulation', status: 'fail', detail: 'simulation: Correction warning' }],
      blockers: [{ code: 'simulation', step: 'simulation', message: 'simulation: Correction warning' }] }) })
    expect(html).toContain('Correction warning')
    expect(html).toContain('Decide…')
    expect(primaryButtons(html)).toContain('Decide…')
    expect(html).not.toContain('>Recheck package<')
    expect(groupsIn(html)).not.toContain('simulation')
  })

  it('blocks package actions while release decisions load or fail', () => {
    const base = { data: null, saving: false, reload: () => undefined, record: async () => false, withdraw: async () => false }
    const loading = render({ decisions: { ...base, error: '', loading: true }, view: viewOf({ decisionStatus: 'loading' }) })
    expect(loading).toContain('Checking…')
    expect(loading).not.toContain('id="package-run"')
    const failed = render({ decisions: { ...base, error: 'Offline', loading: false }, view: viewOf({ state: 'eligible', decisionStatus: 'error', submissionFiles: ['manufacturing-submission.zip'] }) })
    expect(failed).toContain('Offline')
    expect(failed).toContain('Retry')
    expect(failed).not.toContain('Download manufacturing-submission.zip')
    expect(failed).not.toContain('id="package-run"')
  })

  it('allows rechecking a legacy approval-only simulation skip', () => {
    const legacy = viewOf({ state: 'blocked', automaticGate: false, steps: [{ ...skippedSimulation, skipped: [{ cause: 'Approval missing', cases: ['a/1'] }] }],
      blockers: [{ code: 'simulation', step: 'simulation', message: 'simulation: Approval missing' }] })
    const html = render({ review: reviewOf([openItem('old')]), view: legacy })
    expect(html).toContain('>Recheck package<')
    expect(primaryButtons(html)).toContain('Recheck package')
    expect(html).not.toContain('Resolve remaining blockers')
    expect(html).not.toContain('data-blocker-group="simulation"')
    expect(html).not.toContain('data-agent-prompt="simulation"')
    expect(html).not.toContain('data-blocker-group="review"')
  })

  it('shows a missing submission once, with a recheck', () => {
    const html = render({ view: viewOf({ state: 'blocked', missingSubmission: true, blockers: [{ code: 'submission_missing', step: 'submission_package', message: 'Missing' }] }) })
    expect(html).toContain('id="package-submission-missing"')
    expect(groupsIn(html)).toEqual([])
    expect(html).toContain('>Recheck package<')
  })

  it('shows a blocker without a card of its own, and why the firmware state is not known', () => {
    const html = render({ firmware: { qualification: null, error: 'Server unreachable', reload: () => undefined },
      view: viewOf({ state: 'blocked', blockers: [{ code: 'firmware_changed', step: 'firmware', message: 'Checking current firmware qualification.' }] }) })
    expect(groupsIn(html)).toEqual(['run'])
    expect(html).toContain('Checking current firmware qualification.')
    expect(html).toContain('Server unreachable')
  })

  it('shows a firmware step that failed without a failed row', () => {
    const html = render({ view: viewOf({ state: 'blocked', steps: [{ id: 'firmware', label: 'Firmware', status: 'fail', detail: 'firmware: trusted current qualification required' }], blockers: [{ code: 'firmware', step: 'firmware', message: 'firmware: trusted current qualification required' }] }) })
    expect(groupsIn(html)).toEqual(['run'])
    expect(html).toContain('trusted current qualification required')
    expect(html).toContain('>Recheck package<')
  })

  it.each(['idle', 'stale'] as const)('offers the build when %s, whatever optional firmware says', state => {
    const html = render({ view: viewOf({ state }), review: null })
    expect(html).toContain('<h3>Manufacturing package</h3>')
    expect(primaryButtons(html)).toEqual(['Build manufacturing package'])
    expect(groupsIn(html)).toEqual([])
  })

  it.each(['idle', 'blocked'] as const)('says why a viewer or an older revision cannot build when %s', state => {
    const view = viewOf({ state })
    const viewer = render({ view, readOnly: true })
    expect(viewer).toMatch(/id="package-run"[^>]*aria-disabled="true"/)
    expect(viewer).toContain('Viewers cannot build packages or change the target.')
    const old = render({ view, project: older })
    expect(old).toMatch(/id="package-run"[^>]*aria-disabled="true" aria-describedby="package-disabled-reason"/)
    expect(old).toContain('Viewing an older revision.')
  })

  it('has no nested panel, fold or separator character', () => {
    const html = render({ groupedFindings: [errorFinding], firmware: firmwareOf([failedRow]), review: reviewOf([openItem('power')]), view: viewOf({ state: 'blocked', steps: [skippedSimulation] }) })
    expect(html.match(/class="panel"/g)).toHaveLength(1)
    expect(html).not.toContain('<details')
    expect(html).not.toMatch(/[·•|]/)
    expect(primaryButtons(html)).toHaveLength(1)
  })
})

describe('blocker details', () => {
  const simulation = (step: Partial<PackageView['steps'][number]>, actions: PackageView['actions'] = []) =>
    render({ view: viewOf({ state: 'blocked', actions, steps: [{ ...skippedSimulation, skipped: undefined, ...step }] }) })

  it('renders skipped simulation causes without duplicate keys or redundant detail', () => {
    const cause = 'Corners that change a BOM value: references/low.'
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const html = simulation({ detail: `simulation: ${cause}`, skipped: [{ cause, cases: ['bench/single'] }, { cause, cases: [] }, { cause: 'Simulation unavailable.', cases: ['a/1', 'a/2', 'a/3'] }] })
      expect(html).toContain('1 release case not run: <span class="mono">bench/single</span>')
      expect(html).toContain('3 release cases not run: <span class="mono">a/1</span>, <span class="mono">a/2</span> and 1 more')
      expect(html).not.toContain('0 release cases not run')
      expect(html).not.toContain(`simulation: ${cause}`)
      expect(spy.mock.calls.filter(args => String(args[0]).includes('same key'))).toHaveLength(0)
    } finally {
      spy.mockRestore()
    }
  })

  it.each([
    [{ failed: 1, total: 1, cases: ['power/hot'] }, '1 of 1 release case failed an assertion: <span class="mono">power/hot</span>'],
    [{ failed: 2, total: 3, cases: [] }, '2 of 3 release cases failed an assertion.</p>'],
  ])('counts failed simulation cases %#', (failedCases, expected) => {
    expect(simulation({ status: 'fail', failedCases })).toContain(`data-gate-detail="failed">${expected}`)
  })

  it('lists the simulation actions when the step itself explains nothing', () => {
    const html = simulation({ status: 'fail', detail: 'First reason' }, [
      { code: 'a', step: 'simulation', action: 'First reason', count: 1 }, { code: 'b', step: 'simulation', action: 'Second reason', count: 1 }])
    expect(html).toContain('First reason')
    expect(html).toContain('Second reason')
    expect(html).toContain('data-agent-prompt="simulation"')
    expect(html).not.toContain('data-gate-detail="failed"')
  })

  it('links the parts of a manufacturing rule and repeats no text', () => {
    const html = render({ view: viewOf({ state: 'blocked', steps: [{ id: 'manufacturing_rules', label: 'Manufacturing files', status: 'fail', detail: 'Run again.' }],
      actions: [{ code: 'custom', step: 'manufacturing_rules', action: 'Run again.', ref: 'U1', refs: ['U1', 'U2'], details: ['Run again.', 'Run again. Follow-up', 'Extra detail', 'Extra detail'], count: 1 }] }) })
    expect(html.match(/Run again\./g)).toHaveLength(1)
    expect(html.match(/Follow-up/g)).toHaveLength(1)
    expect(html.match(/Extra detail/g)).toHaveLength(1)
    expect(html.match(/Show U1 on PCB/g)).toHaveLength(1)
    expect(html).toContain('Show U2 on PCB')
    expect(html).toContain('data-agent-prompt="manufacturing"')
  })

  it('names a missing record once, without its machine prefix', () => {
    const steps = [{ id: 'manufacturing_rules' as const, label: 'Manufacturing files', status: 'fail' as const, detail: '' }]
    const actions = [
      { code: 'evidence', step: 'manufacturing_rules', evidence_id: 'manufacturing-stackup', action: 'evidence: manufacturing-stackup must be resolved with a source', details: ['evidence: manufacturing-stackup must be resolved with a source'], count: 1 },
      { code: 'evidence', step: 'manufacturing_rules', evidence_id: 'finish', action: 'Choose a surface', count: 1 },
    ]
    const html = render({ view: viewOf({ state: 'blocked', steps, actions }) })
    expect(html).toContain('<p>manufacturing-stackup must be resolved with a source</p></li>')
    expect(html).not.toContain('evidence: ')
    expect(html).toContain('<span class="mono">finish</span>')
  })

  it('shows the KiCad counts of the last run while there is no review', () => {
    const html = render({ view: viewOf({ state: 'blocked', nativeChecks: { state: 'unknown', erc: null, drc: 3, parity: 0 } }) })
    expect(groupsIn(html)).toEqual(['kicad'])
    expect(html).toContain('ERC unknown')
    expect(html).toContain('DRC 3')
    expect(html).toContain('data-status="warning">Unknown</span>')
  })
})

describe('building', () => {
  const deferred = [{ id: 'scope', responsible: 'Lee', action: 'Measure output', limit: '3 V' }]
  const record: FirstArticle = { revision: 'r', fingerprint: 'f', can_approve: true, approved_by: null, approved_at: null, requires_first_article: true, deferred }
  const approvedRecord = { ...record, approved_by: 'Lee', approved_at: 'now' }
  const apiOf = (firstArticle: ReturnType<typeof vi.fn>, approveFirstArticle = vi.fn()) => ({ firstArticle, approveFirstArticle }) as unknown as ReturnType<typeof createApi>
  let page: ReturnType<typeof createTestPage>
  let root: Root
  const show = async (overrides: Partial<Props>) => { root.render(panel(overrides)); await page.someTasks() }

  beforeEach(() => {
    page = installTestPage()
    root = createRoot(page.place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await page.someTasks(); vi.unstubAllGlobals() })

  it('builds for production without waiting for a bench approval', async () => {
    const onRun = vi.fn()
    const firstArticle = vi.fn()
    await show({ onRun, api: apiOf(firstArticle) })
    page.press('Build manufacturing package')
    expect(page.place.text).not.toContain('Post-build bench checks')
    expect(onRun).toHaveBeenCalledExactlyOnceWith('production')
    expect(firstArticle).not.toHaveBeenCalled()
  })

  it.each([
    ['nothing has run', idle, 'Build manufacturing package'],
    ['a check found more', viewOf({ state: 'blocked', release: 'production', steps: [skippedSimulation] }), 'Recheck package'],
    ['a prototype build was blocked', viewOf({ state: 'blocked', release: 'first_article', steps: [skippedSimulation] }), 'Recheck package'],
  ])('runs production without approval when %s', async (_name, view, label) => {
    const onRun = vi.fn()
    await show({ view, onRun, api: apiOf(vi.fn().mockResolvedValue(record)) })
    expect(page.place.text).not.toContain('Post-build bench checks')
    page.press(label)
    expect(onRun).toHaveBeenLastCalledWith('production')
  })

  it('lets an editor build but not a viewer', async () => {
    const onRun = vi.fn()
    const api = apiOf(vi.fn().mockResolvedValue({ ...record, can_approve: false }))
    await show({ onRun, api, readOnly: true })
    page.press('Build manufacturing package')
    expect(onRun).not.toHaveBeenCalled()
    await show({ onRun, api })
    page.press('Build manufacturing package')
    expect(onRun).toHaveBeenCalledExactlyOnceWith('production')
  })

  it('never asks for bench approval while blockers change', async () => {
    const firstArticle = vi.fn().mockResolvedValue(record)
    await show({ api: apiOf(firstArticle), firmware: firmwareOf([failedRow]) })
    expect(firstArticle).not.toHaveBeenCalled()
    await show({ api: apiOf(firstArticle) })
    expect(firstArticle).not.toHaveBeenCalled()
  })

  it('still builds when the bench checks cannot be loaded', async () => {
    const onRun = vi.fn()
    await show({ onRun, api: apiOf(vi.fn().mockRejectedValue(new Error('Offline'))) })
    page.press('Build manufacturing package')
    expect(onRun).toHaveBeenCalledExactlyOnceWith('production')
  })

  it('does not ask for approval after a refused build', async () => {
    const firstArticle = vi.fn().mockResolvedValueOnce(approvedRecord).mockResolvedValue(record)
    const onRun = vi.fn().mockResolvedValue(false)
    await show({ onRun, api: apiOf(firstArticle) })
    page.press('Build manufacturing package')
    await page.someTasks()
    expect(onRun).toHaveBeenCalledExactlyOnceWith('production')
    expect(firstArticle).not.toHaveBeenCalled()
    expect(page.place.text).toContain('Build manufacturing package')
  })

  it('offers a production build on a new current revision without approval', async () => {
    const api = apiOf(vi.fn().mockImplementation((_name, revision) => Promise.resolve(revision === 'r' ? approvedRecord : { ...record, revision })))
    await show({ api })
    expect(page.place.text).toContain('Build manufacturing package')
    await show({ api, project: { ...project, revision: 'r2', history: ['r2', 'r'] }, requestedRevision: 'r2' })
    expect(page.place.text).toContain('Build manufacturing package')
  })

  it.each([
    ['production' as const, 'manufacturing-submission.zip'],
    ['first_article' as const, 'manufacturing-first-article.zip'],
  ])('rebuilds and downloads a finished %s package', async (release, file) => {
    const onRun = vi.fn()
    const onDownload = vi.fn()
    await show({ onRun, onDownload, view: viewOf({ state: 'eligible', jobId: 'job', release, submissionFiles: [file] }) })
    page.press('Rebuild')
    expect(onRun).toHaveBeenCalledExactlyOnceWith('production')
    page.press(`Download ${file}`)
    expect(onDownload).toHaveBeenCalledExactlyOnceWith('job', file)
  })

  it('opens the stage and the Lab part of a blocker', async () => {
    const onOpenStage = vi.fn()
    const onOpenLab = vi.fn()
    await show({ onOpenStage, onOpenLab, review: reviewOf([openItem('power')], { state: 'findings' }), firmware: firmwareOf([failedRow]), view: viewOf({ state: 'blocked', steps: [skippedSimulation] }) })
    for (const label of ['View KiCad checks →', 'Open Lab →', 'Open Firmware Lab →']) page.press(label)
    expect(onOpenStage.mock.calls).toEqual([['kicad']])
    expect(onOpenLab.mock.calls).toEqual([['circuit'], ['firmware']])
  })
})

it('groups identical historical rows without duplicate keys', () => {
  const failed = { ...row, status: 'fail', can_except: false }
  const groups = groupFirmwareRows([failed, failed, { ...failed, detail: 'other failure' }])
  expect(groups.map(group => group.rows.length)).toEqual([3])
  expect(new Set(groups.map(group => group.key)).size).toBe(1)
})

it('polls serially after each read settles and stops on cleanup', async () => {
  vi.useFakeTimers()
  try {
    let finish!: () => void
    const read = vi.fn().mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve })).mockResolvedValue(undefined)
    const stop = pollFirmware(read, 5000)
    await vi.advanceTimersByTimeAsync(15000)
    expect(read).toHaveBeenCalledTimes(1)
    finish()
    await vi.advanceTimersByTimeAsync(5000)
    expect(read).toHaveBeenCalledTimes(2)
    stop()
    await vi.advanceTimersByTimeAsync(10000)
    expect(read).toHaveBeenCalledTimes(2)
  } finally { vi.useRealTimers() }
})

const reconciliation = (overrides: Partial<SimulationReconciliation> = {}): SimulationReconciliation => ({
  revision: 'r', available: true, operator_policy_state: 'configured', qualification_state: 'not_run', qualification_status: 'not_run',
  qualification_skipped: 0, qualification_failed: 0, failed_cases: [], release_cases_total: 27, lab_matched_pass: 27, lab_matched_fail: 0,
  lab_stale: 0, lab_missing: 0, unretained_results_count: 0, passing_assertions: 81, excluded_diagnostics: 0,
  cases: [], changed_benches: [], prerequisites: [], release_paths: [], ...overrides,
})
const simulationHtml = (rec: SimulationReconciliation | null, step = skippedSimulation, extra: Partial<PackageView> = {}) =>
  render({ review: { ...reviewOf([]), simulation_reconciliation: rec }, view: viewOf({ state: 'blocked', steps: [step], ...extra }) })
const summaryOf = (html: string) => html.match(/id="package-summary"[^>]*>([^<]*)</)?.[1]

describe('simulation evidence', () => {
  it('shows the Lab match of every release case in one quiet line', () => {
    const html = simulationHtml(reconciliation())
    expect(html).toContain('data-gate-detail="lab-evidence"')
    expect(html).toContain('data-lab-evidence="matching"')
    expect(html).toContain('data-status="neutral" data-lab-evidence="matching"')
    expect(html).toContain('Exploratory')
    expect(html).toContain('Lab: 27 of 27 match')
    expect(html).toContain('81 assertions passed')
    expect(html).not.toContain('not qualification')
    expect(html).not.toContain('excluded')
    expect(html).not.toContain('<table')
  })

  it.each([
    ['stale and expired cases', { lab_matched_pass: 24, lab_stale: 2, unretained_results_count: 1 }],
    ['a failed case', { lab_matched_pass: 25, lab_matched_fail: 1, lab_stale: 0 }],
  ])('marks partial Lab evidence for %s', (_name, overrides) => {
    expect(simulationHtml(reconciliation(overrides))).toContain('data-lab-evidence="partial"')
  })

  it('says that no Lab run matches this revision', () => {
    const html = simulationHtml(reconciliation({ lab_matched_pass: 0, passing_assertions: 0 }))
    expect(html).toContain('data-lab-evidence="none"')
    expect(html).not.toContain('data-lab-evidence="matching"')
  })

  it('shows changed benches as neutral exploratory context', () => {
    const html = simulationHtml(reconciliation({ changed_benches: ['power'] }))
    expect(html).toContain('data-status="neutral">1 changed release bench')
    expect(simulationHtml(reconciliation({ changed_benches: ['power', 'control'] }))).toContain('data-status="neutral">2 changed release benches')
    expect(html).not.toContain('awaits review')
  })

  it('shows nothing extra without reconciliation or release cases', () => {
    expect(simulationHtml(null)).not.toContain('data-gate-detail="lab-evidence"')
    expect(simulationHtml(null)).not.toContain('id="package-release-paths"')
    expect(simulationHtml(reconciliation({ release_cases_total: 0, lab_matched_pass: 0 }))).not.toContain('data-gate-detail="lab-evidence"')
  })

  it('lists each grouped prerequisite once, with its case count and who acts next', () => {
    const prerequisites: SimulationReconciliation['prerequisites'] = [
      { id: 'lab-evidence', cause: 'No passing Lab run for these cases', cases: ['power/hot'], case_count: 27, next_actor: 'editor', applies_to: 'production_only' },
      { id: 'operator-approval', cause: 'Operator approval is not configured', cases: [], case_count: 0, next_actor: 'operator', applies_to: 'both' },
    ]
    const html = simulationHtml(reconciliation({ lab_matched_pass: 0, operator_policy_state: 'missing', prerequisites }), { ...skippedSimulation, skipped: [{ cause: 'Repeated', cases: ['a/1'] }] })
    expect(html.match(/data-prerequisite="lab-evidence"/g)).toHaveLength(1)
    expect(html).toContain('data-prerequisite="lab-evidence" data-acts="editor"')
    expect(html).toContain('27 release cases')
    expect(html).toContain('Next: an editor')
    expect(html).not.toContain('Next: the server operator')
    expect(html).not.toContain('Operator approval')
    expect(html).not.toContain('Operator setup:')
    expect(html).not.toContain('Repeated')
  })

  it('does not present historical release paths or approval policies', () => {
    const paths: SimulationReconciliation['release_paths'] = [
      { id: 'lab', label: 'Circuit simulation', applies_to: 'both', first_article: 'Required before package.', production: 'Required before package.' },
      { id: 'built-board', label: 'Built-board measurements', applies_to: 'production_only', first_article: 'Deferred to post-build bench checks with owner approval.', production: 'Required before package.' },
    ]
    const html = simulationHtml(reconciliation({ operator_policy_state: 'missing', release_paths: paths }))
    expect(html).not.toContain('package-release-paths')
    expect(html).not.toContain('First article')
    expect(html).not.toContain('Operator approval')
    expect(html).not.toContain('Built-board measurements')
  })

  it('keeps the remaining action when all skipped causes are legacy approvals', () => {
    const action: GateAction = { step: 'simulation', code: 'simulation', action: 'Correct the pin map.', details: ['Approval missing'], count: 1 }
    const html = simulationHtml(null, { ...skippedSimulation, skipped: [{ cause: 'Approval missing', cases: ['a/1'] }] }, {
      automaticGate: false, actions: [action], blockers: [{ step: 'simulation', code: 'simulation', message: 'Invalid pin map' }],
    })
    expect(html).toContain(action.action)
    expect(html).toContain('data-agent-prompt="simulation"')
    expect(html).not.toContain('Approval missing')
  })

  it('hides approval-only prerequisites and historical skipped causes', () => {
    const prerequisites: SimulationReconciliation['prerequisites'] = [{ id: 'operator-approval', cause: 'Operator approval missing', cases: [], case_count: 0, next_actor: 'operator', applies_to: 'both' }]
    const html = simulationHtml(reconciliation({ prerequisites }), { ...skippedSimulation, skipped: [{ cause: 'Approval missing', cases: ['a/1'] }] })
    expect(html).not.toContain('data-prerequisite=')
    expect(html).not.toContain('Approval missing')
    expect(html).not.toContain('data-agent-prompt="simulation"')
  })

  it('leaves the blocker count and the summary as they were', () => {
    const without = render({ view: viewOf({ state: 'blocked', steps: [skippedSimulation] }) })
    const withLab = simulationHtml(reconciliation({ lab_matched_pass: 24, lab_stale: 3, operator_policy_state: 'missing' }))
    expect(summaryOf(withLab)).toBe(summaryOf(without))
    expect(summaryOf(withLab)).toContain('1 blocker remaining')
    expect(groupsIn(withLab)).toEqual(['simulation'])
  })

  it('gives the agent the counts, the stale and missing cases, the changed benches and who acts next', () => {
    const prompt = buildSimulationPrompt('board', 'rev', skippedSimulation, reconciliation({
      lab_matched_pass: 24, lab_stale: 2, changed_benches: ['power'], operator_policy_state: 'missing',
      cases: [
        { bench: 'power', corner: 'hot', status: 'stale', result_id: 'r1', passing_assertions: 0, reason: 'circuit changed' },
        { bench: 'power', corner: 'cold', status: 'missing', result_id: null, passing_assertions: 0 },
      ],
      prerequisites: [{ id: 'lab-evidence', cause: 'No passing Lab run', cases: [], case_count: 27, next_actor: 'editor', applies_to: 'production_only' }],
    }))
    expect(prompt).toContain('24 matched by a passing Lab run')
    expect(prompt).toContain('power/hot')
    expect(prompt).toContain('power/cold')
    expect(prompt).toContain('Changed benches: power')
    expect(prompt).toContain('next: editor')
    expect(prompt).not.toContain('Operator policy:')
  })
})

describe('gate actions in words', () => {
  const action = (overrides: Partial<GateAction>): GateAction => ({ step: 'manufacturing_rules', code: 'evidence', action: 'Measure the rail under load.', count: 1, ...overrides })
  const actionHtml = (...actions: GateAction[]) => render({ view: viewOf({ state: 'blocked', steps: [{ id: 'manufacturing_rules', label: 'Manufacturing rules', status: 'fail', detail: '' }], actions }) })

  it('keeps the whole disposition sentence and folds its facts into one meta row', () => {
    const html = actionHtml(action({ evidence_id: 'bus', responsible: 'Lee', needs: 'measurement', limit: 'Limit: 48 V peak, 0.25 A', source: 'disposition', action: 'Measure the rail under load. Keep the fuse rated for 48 V peak.' }))
    expect(html).toContain('<p>Measure the rail under load. Keep the fuse rated for 48 V peak.</p>')
    expect(html).toContain('data-action-needs="measurement" data-action-source="disposition"')
    expect(html).toContain('Responsible: Lee')
    expect(html).toContain('Needs: measurement')
    expect(html.match(/Limit:/g)).toHaveLength(1)
    expect(html).toContain('Limit: 48 V peak, 0.25 A')
    expect(html).not.toContain('Finding:')
  })

  it('shows a differing finding as a quiet line, never as the limit', () => {
    const html = actionHtml(action({ action: 'Use a rated connector.', finding: '100 V connector', source: 'finding' }))
    expect(html).toContain('<p class="muted">Finding: 100 V connector</p>')
    expect(html).not.toContain('Limit:')
  })

  it('reads the gate text without its machine prefix or doubled stops', () => {
    expect(actionHtml(action({ action: 'evidence: Measure the rail.. Limit: 3 V' }))).toContain('<p>Measure the rail. Limit: 3 V</p>')
  })

  it('does not present an unassigned decision as an action blocker', () => {
    const html = render({ view: viewOf({ state: 'blocked', actions: [action({ step: 'checks', code: 'decision', action: 'Pick a finish', source_kind: 'decision' })] }) })
    expect(html).not.toContain('Not assigned')
    expect(html).not.toContain('data-action-responsible=""')
  })

  it('does not show measurement decisions as blockers', () => {
    const html = render({ view: viewOf({ state: 'blocked', actions: [action({ step: 'checks', needs: 'measurement', source_kind: 'decision' })] }) })
    expect(html).not.toContain('data-action-needs="measurement"')
    expect(html).not.toContain('data-blocker-group=')
  })
})

describe('failed package run', () => {
  const failedRun = (termination: JobTermination) => {
    const failedProject = { ...project, jobs: [{ id: 'job', revision: 'r', kind: 'manufacturing', status: 'failed', findings: [], files: [], termination }] } as unknown as Project
    return render({ project: failedProject, view: packageView(failedProject) })
  }

  it.each([
    [true, 'advised'],
    [false, 'not-advised'],
    [undefined, 'unknown'],
  ])('says whether a repeat helps after a timeout when retry_advised is %s', (retryAdvised, state) => {
    const html = failedRun({ kind: 'timeout', step: 'parity.json', transient: false, retry_advised: retryAdvised })
    expect(html).toContain(`data-gate-detail="termination" data-retry="${state}"`)
    expect(html).toContain('parity.json')
    expect(html).toContain('No release checks counted.')
  })
})

describe('manufacturing target at rest', () => {
  it('reads the saved target, and says Default when none is saved', () => {
    const html = render({ view: idle })
    expect(html).toMatch(/<section id="package-target"[^>]*data-target-state="rest"[^>]*data-target-profile="generic" data-target-scope="assembly"/)
    expect(html).toContain('<h4 id="package-target-title" class="package-panel-title">Manufacturing target</h4>')
    expect(html).toContain('id="package-target-summary"')
    expect(html).toContain('Default')
    const change = html.match(/<button[^>]*id="package-target-change"[^>]*>/)?.[0] ?? ''
    expect(change).not.toContain('aria-controls')
    expect(change).not.toContain('aria-expanded')
    expect(change).toContain('aria-label="Change manufacturing target, Generic, Fabrication and assembly"')
  })

  it('omits the change control for a viewer and for an older revision', () => {
    expect(render({ readOnly: true })).not.toContain('id="package-target-change"')
    expect(render({ requestedRevision: 'older' })).not.toContain('id="package-target-change"')
  })

  it('keeps the change control disabled, and says why, while a build or another job runs', () => {
    const starting = render({ disabled: true })
    const change = starting.match(/<button[^>]*id="package-target-change"[^>]*>/)?.[0] ?? ''
    expect(change).toContain('aria-disabled="true"')
    expect(change).toContain('aria-describedby="package-target-busy"')
    expect(starting).toContain('<p id="package-target-busy" class="muted">Wait for the running job to finish before changing the target.</p>')
    expect(render({ view: viewOf({ state: 'running' }) })).toContain('<p id="package-target-busy" class="muted">Wait for the package build to finish before changing the target.</p>')
  })

  it('shows the named-profile disclaimer, and the excluded parts only for assembly', () => {
    const named = (profile: 'jlcpcb' | 'pcbway' | 'oshpark', scope: 'assembly' | 'bare_board') =>
      ({ ...project, design: { ...project.design, fabrication: { profile, scope, vendor: null } } }) as unknown as Project
    const eligible = viewOf({ state: 'eligible', submissionFiles: ['manufacturing-submission.zip'], excluded: ['H1'] })
    for (const [profile, label, scope] of [['jlcpcb', 'JLCPCB', 'assembly'], ['pcbway', 'PCBWay', 'assembly'], ['oshpark', 'OSH Park', 'bare_board']] as const) {
      const html = render({ project: named(profile, scope), view: eligible })
      expect(html).toContain(`profile, not confirmed by ${label}.`)
      expect(html.includes('id="package-excluded"')).toBe(scope === 'assembly')
    }
  })

  it('shows only undecided PCBWay choices at rest', () => {
    const target = (profile: 'pcbway' | 'generic', pcbway?: { process: 'standard'; outer_copper_oz: 1 }) =>
      ({ ...project, design: { ...project.design, fabrication: { profile, scope: 'assembly', pcbway } } }) as unknown as Project
    expect(render({ project: target('pcbway') })).toContain('Not decided: process, outer copper weight, solder mask color.')
    expect(render({ project: target('pcbway', { process: 'standard', outer_copper_oz: 1 }) })).toContain('Not decided: solder mask color.')
    expect(render({ project: target('generic') })).not.toContain('package-target-undecided')
  })

  it('omits the excluded parts and the disclaimer on a generic bare board', () => {
    const bare = { ...project, design: { ...project.design, fabrication: { profile: 'generic', scope: 'bare_board', vendor: null } } } as unknown as Project
    const html = render({ project: bare, view: viewOf({ state: 'eligible', submissionFiles: ['manufacturing-submission.zip'], excluded: ['H1'] }) })
    expect(html).not.toContain('id="package-excluded"')
    expect(html).not.toContain('not confirmed by')
  })
})

describe('manufacturing target editor', () => {
  // The fake page has no <select> options. React reads select.options to set the value, and an empty list is enough here.
  beforeAll(() => { Object.defineProperty(FakeNode.prototype, 'options', { value: [], configurable: true }) })
  afterAll(() => { delete (FakeNode.prototype as unknown as Record<string, unknown>).options })

  type Holder = { session?: PackageTargetSession }
  type Api = { updateFabrication: ReturnType<typeof vi.fn>; project: ReturnType<typeof vi.fn>; firstArticle: ReturnType<typeof vi.fn> }
  const notRequired = { revision: 'r', fingerprint: 'f', can_approve: true, approved_by: null, approved_at: null, requires_first_article: false, deferred: [] }
  const latest = { ...project, revision: 'r2', history: ['r2', 'r'] } as unknown as Project
  let page: ReturnType<typeof createTestPage>
  let root: Root
  let holder: Holder
  let api: Api
  let focused: FakeNode[]
  let focusSpy: ReturnType<typeof vi.spyOn>

  const field = (id: string) => page.place.all().find(node => (node.handlers as unknown as Record<string, unknown> | undefined)?.id === id)
  const has = (id: string) => field(id) !== undefined
  const props = (id: string) => (field(id)!.handlers as unknown as Record<string, unknown>)
  const act = async (action: () => void) => { action(); await page.someTasks() }
  const press = (label: string) => act(() => page.press(label))
  const pick = (id: string, value: string) => act(() => (props(id).onChange as (event: unknown) => void)({ target: { value } }))
  const choose = (id: string) => act(() => (props(id).onChange as () => void)())
  const escape = () => act(() => { holder.session!.handleEscape() })
  const primaryCount = () => page.place.all().filter(node => (node.handlers as unknown as Record<string, unknown> | undefined)?.['data-variant'] === 'primary').length
  const focusedId = () => (focused[focused.length - 1]?.handlers as unknown as Record<string, unknown> | undefined)?.id

  // The page keeps the session and its live region above Checks, so the status outlives the remount of a revision.
  type HarnessProps = Omit<Props, 'project'> & { project: Project | null; holder: Holder; onProjectUpdated: (saved: Project) => void; isHistorical?: boolean }
  function Harness({ holder: sessionHolder, onProjectUpdated, isHistorical = false, project: current, ...rest }: HarnessProps) {
    const session = usePackageTargetSession(current, rest.api, isHistorical, onProjectUpdated, rest.requestedRevision)
    sessionHolder.session = session
    if (!current) return null
    return <>
      <Package {...rest} project={current} targetSession={session} />
      <span id="package-target-status" className="sr-only" aria-live="polite">{session.statusMessage}</span>
    </>
  }

  const mount = async (overrides: Partial<Props> = {}, options: { isHistorical?: boolean; onProjectUpdated?: (saved: Project) => void } = {}) => {
    root.render(<Harness holder={holder} onProjectUpdated={options.onProjectUpdated ?? vi.fn()} isHistorical={options.isHistorical}
      project={project} api={api as unknown as ReturnType<typeof createApi>} firmware={firmwareOf([row])} view={idle} requestedRevision="r" busy={false}
      onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} onOpenStage={() => undefined} onOpenLab={() => undefined} {...overrides} />)
    await page.someTasks()
  }
  const openEditor = async (overrides: Partial<Props> = {}, options: Parameters<typeof mount>[1] = {}) => {
    await mount(overrides, options)
    await press('Change…')
  }

  beforeEach(() => {
    page = installTestPage()
    root = createRoot(page.place as unknown as Element)
    holder = {}
    focused = []
    focusSpy = vi.spyOn(FakeNode.prototype, 'focus').mockImplementation(function (this: FakeNode) { focused.push(this) })
    api = { updateFabrication: vi.fn(), project: vi.fn(), firstArticle: vi.fn().mockResolvedValue(notRequired) }
  })
  afterEach(async () => { root.unmount(); await page.someTasks(); focusSpy.mockRestore(); vi.unstubAllGlobals() })

  it('opens on the profile, holds the build while editing, and keeps the download', async () => {
    const onRun = vi.fn()
    await mount({ onRun, view: viewOf({ state: 'eligible', submissionFiles: ['manufacturing-submission.zip'] }) })
    await press('Change…')
    expect(focusedId()).toBe('package-target-profile')
    expect(has('package-target-form')).toBe(true)
    expect(has('package-target-vendor')).toBe(true)
    expect(has('package-target-scope-bare-board')).toBe(true)
    expect(page.place.text).toContain('Save or cancel the target change first.')
    expect(props('package-run')['aria-disabled']).toBe(true)
    expect(props('package-run')['aria-describedby']).toContain('package-target-pending')
    await press('Rebuild')
    expect(onRun).not.toHaveBeenCalled()
    const download = page.place.all().find(node => node.nodeName === 'BUTTON' && node.text === 'Download manufacturing-submission.zip')!
    expect((download.handlers as Record<string, unknown>)['aria-disabled']).toBeUndefined()
  })

  it('locks bare board for OSH Park, and restores the previous scope when it leaves', async () => {
    await openEditor()
    await pick('package-target-profile', 'oshpark')
    expect(props('package-target-scope-assembly').disabled).toBe(true)
    expect(props('package-target-scope-bare-board').checked).toBe(true)
    expect(props('package-target-scope-assembly')['aria-describedby']).toBe('package-target-scope-hint')
    expect(page.place.text).toContain('OSH Park makes bare boards only.')
    expect(has('package-target-vendor')).toBe(false)
    await pick('package-target-profile', 'generic')
    expect(props('package-target-scope-assembly').checked).toBe(true)
    expect(props('package-target-scope-assembly').disabled).toBe(false)
    expect(has('package-target-scope-hint')).toBe(false)
  })

  it('keeps a typed generic vendor across profile switches, and sends none for a named profile', async () => {
    api.updateFabrication.mockResolvedValue(latest)
    await openEditor()
    await pick('package-target-vendor', 'Acme Boards')
    await pick('package-target-profile', 'jlcpcb')
    expect(has('package-target-vendor')).toBe(false)
    await pick('package-target-profile', 'generic')
    expect(props('package-target-vendor').value).toBe('Acme Boards')
    await pick('package-target-profile', 'jlcpcb')
    await press('Save as new revision')
    expect(api.updateFabrication).toHaveBeenCalledWith('board', { profile: 'jlcpcb', scope: 'assembly', vendor: null, expected: 'r' }, expect.any(AbortSignal))
  })

  it('keeps PCBWay choices across profile switches and sends all three on save', async () => {
    api.updateFabrication.mockResolvedValue(latest)
    await openEditor()
    expect(has('package-target-process')).toBe(false)
    await pick('package-target-profile', 'pcbway')
    await pick('package-target-process', 'standard')
    await pick('package-target-copper-weight', '1')
    await pick('package-target-mask-color', 'black')
    await pick('package-target-profile', 'generic')
    expect(has('package-target-process')).toBe(false)
    expect(holder.session!.dirty).toBe(false)
    await pick('package-target-profile', 'pcbway')
    expect(props('package-target-process').value).toBe('standard')
    await press('Save as new revision')
    expect(api.updateFabrication).toHaveBeenCalledWith('board', expect.objectContaining({
      pcbway: { process: 'standard', outer_copper_oz: 1, solder_mask_color: 'black' },
    }), expect.any(AbortSignal))
  })

  it('blocks Save for a manufacturer name typed as a generic vendor', async () => {
    await openEditor()
    await pick('package-target-vendor', 'OSH Park')
    expect(page.place.text).toContain('Choose the matching manufacturer profile instead of naming it as a generic vendor.')
    expect(props('package-target-error').role).toBe('alert')
    expect(props('package-target-save')['aria-disabled']).toBe(true)
    await press('Save as new revision')
    expect(api.updateFabrication).not.toHaveBeenCalled()
  })

  it('says what a dirty save does, and adds the bare-board note only when moving to bare board', async () => {
    await openEditor()
    expect(has('package-target-consequence')).toBe(false)
    await pick('package-target-vendor', 'Acme')
    const consequence = () => field('package-target-consequence')!.text
    expect(consequence()).toContain('Saving creates a new revision. Its package has to be built again, and review items about fabrication and assembly reopen.')
    expect(consequence()).not.toContain('Assembly review items no longer apply.')
    await choose('package-target-scope-bare-board')
    expect(consequence()).toContain('Assembly review items no longer apply.')
  })

  it('keeps one primary action at rest and while editing', async () => {
    await mount()
    expect(primaryCount()).toBe(1)
    await press('Change…')
    expect(primaryCount()).toBe(1)
  })

  it('saves a new revision, hands it to the page, announces it, and returns focus to Change', async () => {
    const saved = { ...project, revision: 'abcdef1234567890', history: ['abcdef1234567890', 'r'] } as unknown as Project
    api.updateFabrication.mockResolvedValue(saved)
    const onProjectUpdated = vi.fn()
    await openEditor({}, { onProjectUpdated })
    await pick('package-target-profile', 'jlcpcb')
    await press('Save as new revision')
    expect(onProjectUpdated).toHaveBeenCalledWith(saved)
    expect(has('package-target-form')).toBe(false)
    expect(field('package-target-status')!.text).toBe('Target saved as Rev. 2.')
    expect(focusedId()).toBe('package-target-change')
  })

  it('retries once quietly when a conflicting save changed no target', async () => {
    const saved = { ...latest, revision: 'r3' } as unknown as Project
    api.updateFabrication.mockRejectedValueOnce(new ApiError(409, 'conflict')).mockResolvedValueOnce(saved)
    api.project.mockResolvedValue(latest)
    const onProjectUpdated = vi.fn()
    await openEditor({}, { onProjectUpdated })
    await pick('package-target-profile', 'jlcpcb')
    await press('Save as new revision')
    expect(api.project).toHaveBeenCalledWith('board')
    expect(api.updateFabrication).toHaveBeenLastCalledWith('board', { profile: 'jlcpcb', scope: 'assembly', vendor: null, expected: 'r2' }, expect.any(AbortSignal))
    expect(has('package-target-conflict')).toBe(false)
    expect(onProjectUpdated).toHaveBeenCalledWith(saved)
  })

  it('retries the same PCBWay choices after an unrelated revision', async () => {
    api.updateFabrication.mockRejectedValueOnce(new ApiError(409, 'conflict')).mockResolvedValueOnce(latest)
    api.project.mockResolvedValue(latest)
    await openEditor()
    await pick('package-target-profile', 'pcbway')
    await pick('package-target-process', 'standard')
    await pick('package-target-copper-weight', '1')
    await pick('package-target-mask-color', 'black')
    await press('Save as new revision')
    const choices = { process: 'standard', outer_copper_oz: 1, solder_mask_color: 'black' }
    expect(api.updateFabrication).toHaveBeenCalledTimes(2)
    expect(api.updateFabrication).toHaveBeenNthCalledWith(1, 'board', expect.objectContaining({ expected: 'r', pcbway: choices }), expect.any(AbortSignal))
    expect(api.updateFabrication).toHaveBeenNthCalledWith(2, 'board', expect.objectContaining({ expected: 'r2', pcbway: choices }), expect.any(AbortSignal))
  })

  it('names newer PCBWay choices in a target conflict', async () => {
    const newer = { ...project, revision: 'r2', design: { components: [], fabrication: {
      profile: 'pcbway', scope: 'assembly', pcbway: { process: 'standard', outer_copper_oz: 1, solder_mask_color: 'black' },
    } } } as unknown as Project
    api.updateFabrication.mockRejectedValue(new ApiError(409, 'conflict'))
    api.project.mockResolvedValue(newer)
    await openEditor()
    await pick('package-target-profile', 'pcbway')
    await pick('package-target-mask-color', 'green')
    await press('Save as new revision')
    expect(field('package-target-conflict')!.text).toContain('PCBWay, Standard PCB, 1 oz, Black mask')
    expect(props('package-target-mask-color').value).toBe('green')
  })

  it('keeps the choice and shows the conflict when the newer revision changed the target', async () => {
    const newer = { ...project, revision: 'r2', history: ['r2', 'r'], design: { components: [], fabrication: { profile: 'jlcpcb', scope: 'assembly' } } } as unknown as Project
    api.updateFabrication.mockRejectedValue(new ApiError(409, 'conflict'))
    api.project.mockResolvedValue(newer)
    const onProjectUpdated = vi.fn()
    await openEditor({}, { onProjectUpdated })
    await pick('package-target-profile', 'pcbway')
    await press('Save as new revision')
    expect(onProjectUpdated).toHaveBeenCalledWith(newer)
    expect(api.updateFabrication).toHaveBeenCalledTimes(1)
    expect(field('package-target-conflict')!.text).toContain('The target changed to JLCPCB, Fabrication and assembly in a newer revision. Your choice is kept; check it and save again.')
    expect(props('package-target-conflict').role).toBe('alert')
    expect(has('package-target-form')).toBe(true)
    expect(props('package-target-profile').value).toBe('pcbway')
  })

  it('keeps the draft and shows the error for another failed save', async () => {
    api.updateFabrication.mockRejectedValue(new Error('The server is busy.'))
    await openEditor()
    await pick('package-target-profile', 'pcbway')
    await press('Save as new revision')
    expect(field('package-target-error')!.text).toContain('The server is busy.')
    expect(has('package-target-form')).toBe(true)
    expect(props('package-target-profile').value).toBe('pcbway')
  })

  it('closes a clean editor on Escape, and asks before discarding a dirty one', async () => {
    await openEditor()
    await escape()
    expect(has('package-target-form')).toBe(false)
    expect(has('package-target-change')).toBe(true)
    await press('Change…')
    await pick('package-target-vendor', 'Acme')
    await escape()
    expect(has('package-target-discard')).toBe(true)
    expect(has('package-target-form')).toBe(true)
    await escape()
    expect(has('package-target-discard')).toBe(false)
    await escape()
    await press('Discard change')
    expect(has('package-target-form')).toBe(false)
    expect(api.updateFabrication).not.toHaveBeenCalled()
  })

  it('keeps the draft through a background poll, and closes it on a historical revision', async () => {
    await openEditor()
    await pick('package-target-profile', 'jlcpcb')
    await mount({ project: latest, requestedRevision: 'r2' })
    expect(has('package-target-form')).toBe(true)
    expect(props('package-target-profile').value).toBe('jlcpcb')
    await mount({ project: latest, requestedRevision: 'r' }, { isHistorical: true })
    expect(has('package-target-form')).toBe(false)
    expect(has('package-target-change')).toBe(false)
  })

  it('drops the draft when the project changes, even through none', async () => {
    await openEditor()
    await pick('package-target-vendor', 'Acme')
    await mount({ project: null as unknown as Project })
    await mount({ project: { ...project, name: 'other' } as unknown as Project })
    expect(has('package-target-form')).toBe(false)
    expect(has('package-target-change')).toBe(true)
  })

  it('clears the saved status when the project changes, even through none', async () => {
    api.updateFabrication.mockResolvedValue({ ...project, revision: 'abcdef1234567890' } as unknown as Project)
    await openEditor()
    await pick('package-target-profile', 'jlcpcb')
    await press('Save as new revision')
    expect(field('package-target-status')!.text).toBe('Target saved as Unlisted revision.')
    await mount({ project: null as unknown as Project })
    await mount({ project: { ...project, name: 'other' } as unknown as Project })
    expect(field('package-target-status')!.text).toBe('')
  })

  it('does not save while the discard confirmation is open, even by Enter', async () => {
    await openEditor()
    await pick('package-target-vendor', 'Acme')
    await escape()
    expect(has('package-target-discard')).toBe(true)
    await press('Save as new revision')
    expect(api.updateFabrication).not.toHaveBeenCalled()
    expect(has('package-target-discard')).toBe(true)
  })

  it('says the target is unchanged when a second conflict repeats it', async () => {
    api.updateFabrication.mockRejectedValue(new ApiError(409, 'conflict'))
    api.project.mockResolvedValue(latest)
    await openEditor()
    await pick('package-target-profile', 'jlcpcb')
    await press('Save as new revision')
    expect(api.updateFabrication).toHaveBeenCalledTimes(2)
    expect(field('package-target-error')!.text).toBe('Another revision was saved while updating. Check the current revision and try again.')
    expect(has('package-target-conflict')).toBe(false)
    expect(has('package-target-form')).toBe(true)
  })
})
