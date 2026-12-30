import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { createRoot, type Root } from 'react-dom/client'
import type { ComponentProps } from 'react'
import { groupFirmwareRows, pollFirmware } from './FirmwareExceptions'
import { Package } from './Package.tsx'
import { packageView } from './package'
import { createTestPage } from './reactTestPage'
import type { createApi } from './api'
import type { ProjectReview, ReviewItem } from './engineeringReview'
import type { FirmwareQualification } from './firmwareLive'
import type { PackageView } from './package'
import type { FirstArticle, Project } from './types'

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
const skippedSimulation = { id: 'simulation' as const, label: 'Simulation', status: 'skipped' as const, detail: '', skipped: [{ cause: 'Approval missing', cases: ['a/1'] }] }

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
    ['busy with a finished package', { busy: true, view: viewOf({ state: 'eligible', submissionFiles: ['pcbway-submission.zip'] }) }],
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
    const html = render({ view: viewOf({ state: 'eligible', submissionFiles: ['pcbway-submission.zip'], reviewFiles: ['pcbway-review.zip'], excluded: ['H1'], steps: [
      { id: 'simulation', label: 'Simulation', status: 'pass', detail: '' }, { id: 'firmware', label: 'Firmware', status: 'skipped', detail: 'Optional' },
    ] }) })
    expect(html).toContain('data-status="pass" data-variant="tag">Ready</span>')
    expect(primaryButtons(html)).toEqual(['Download pcbway-submission.zip'])
    expect(html).toMatch(/id="package-run"[^>]*data-variant="secondary"[^>]*>Rebuild</)
    expect(html).toContain('Trace places no order.')
    expect(html).toMatch(/id="package-excluded">Excluded from assembly: <span class="mono">H1/)
    expect(html).toMatch(/id="package-passed"[^>]*>.*Simulation passed.*Firmware not run \(optional\)/)
    expect(html).not.toContain('Prototype only')
    expect(html).not.toContain('pcbway-review.zip')
    expect(html).not.toContain('id="package-release"')
  })

  it('keeps the download while another job starts, and only withholds the rebuild', () => {
    const html = render({ disabled: true, view: viewOf({ state: 'eligible', submissionFiles: ['pcbway-submission.zip'] }) })
    expect(primaryButtons(html)).toEqual(['Download pcbway-submission.zip'])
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
    expect(html).toContain('<span class="mono">pcbway-first-article.zip</span>')
    expect(html).toMatch(/id="package-run".*id="package-passed"[^>]*>(?:(?!<\/p>).)*<\/p><\/section>$/)
  })

  it('warns that a first-article package is a prototype', () => {
    expect(render({ view: viewOf({ state: 'eligible', release: 'first_article', submissionFiles: ['pcbway-first-article.zip'] }) })).toContain('Prototype only — not for production.')
  })

  it.each([
    ['KiCad findings', { review: reviewOf([openItem('power')], { state: 'findings', erc: 2 }) }, ['kicad'], ['View KiCad checks →']],
    ['an error finding', { groupedFindings: [errorFinding] }, ['kicad'], ['View KiCad checks →']],
    ['a failed firmware run', { firmware: firmwareOf([row, failedRow]) }, ['firmware'], []],
  ])('locks the build on %s', (_name, overrides, groups, primary) => {
    const html = render({ ...overrides, view: viewOf({ state: 'blocked', reviewFiles: ['pcbway-review.zip'] }) })
    expect(html).toContain('<h3>Resolve remaining blockers to unlock PCBWay package</h3>')
    expect(html).toContain('id="package-about"')
    expect(groupsIn(html)).toEqual(groups)
    expect(primaryButtons(html)).toEqual(primary)
    expect(html).not.toContain('Package build unlocks')
    expect(html).toContain('<p id="package-summary" class="sr-only"')
    expect(html).toContain('>Recheck package<')
    expect(html).not.toContain('pcbway-review.zip')
  })

  it('names only the failed firmware rows', () => {
    const html = render({ firmware: firmwareOf([row, failedRow]) })
    expect(html).toContain('Boot timed out')
    expect(html).not.toContain('Missing coverage')
    expect(html).toContain('Open Firmware Lab →')
    expect(html).not.toContain('data-agent-prompt="firmware"')
  })

  it('offers a recheck when only the last gate blocks', () => {
    const html = render({ review: reviewOf([]), view: viewOf({ state: 'blocked', summary: 'Blocked', steps: [skippedSimulation], reviewFiles: ['pcbway-review.zip'] }) })
    expect(groupsIn(html)).toEqual(['simulation'])
    expect(html).toContain('data-gate-detail="skipped"')
    expect(html).toContain('Open Lab →')
    expect(html).not.toContain('data-agent-prompt="simulation"')
    expect(html).toMatch(/id="package-run"[^>]*data-variant="secondary"[^>]*>Recheck package</)
    expect(html).toContain('1 blocker remaining')
    expect(primaryButtons(html)).toEqual([])
    expect(html).not.toContain('pcbway-review.zip')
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
    const failed = render({ decisions: { ...base, error: 'Offline', loading: false }, view: viewOf({ state: 'eligible', decisionStatus: 'error', submissionFiles: ['pcbway-submission.zip'] }) })
    expect(failed).toContain('Offline')
    expect(failed).toContain('Retry')
    expect(failed).not.toContain('Download pcbway-submission.zip')
    expect(failed).not.toContain('id="package-run"')
  })

  it('allows rechecking a legacy approval-only simulation skip', () => {
    const legacy = viewOf({ state: 'blocked', automaticGate: false, steps: [skippedSimulation],
      blockers: [{ code: 'simulation', step: 'simulation', message: 'simulation: Approval missing' }] })
    const html = render({ review: reviewOf([openItem('old')]), view: legacy })
    expect(html).toContain('>Recheck package<')
    expect(primaryButtons(html)).toContain('Recheck package')
    expect(html).not.toContain('Resolve remaining blockers')
    expect(html).not.toContain('data-blocker-group="simulation"')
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
    expect(html).toContain('<h3>PCBWay package</h3>')
    expect(primaryButtons(html)).toEqual(['Build PCBWay package'])
    expect(groupsIn(html)).toEqual([])
  })

  it.each(['idle', 'blocked'] as const)('says why a viewer or an older revision cannot build when %s', state => {
    const view = viewOf({ state })
    const viewer = render({ view, readOnly: true })
    expect(viewer).toMatch(/id="package-run"[^>]*aria-disabled="true"/)
    expect(viewer).toContain('Viewers cannot build packages.')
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
      const html = simulation({ detail: `simulation: ${cause}`, skipped: [{ cause, cases: ['bench/single'] }, { cause, cases: [] }, { cause: 'No approval.', cases: ['a/1', 'a/2', 'a/3'] }] })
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
    expect(html).not.toContain('data-gate-detail="failed"')
  })

  it('links the parts of a PCBWay rule and repeats no text', () => {
    const html = render({ view: viewOf({ state: 'blocked', steps: [{ id: 'pcbway_rules', label: 'PCBWay files', status: 'fail', detail: 'Run again.' }],
      actions: [{ code: 'custom', step: 'pcbway_rules', action: 'Run again.', ref: 'U1', refs: ['U1', 'U2'], details: ['Run again.', 'Run again. Follow-up', 'Extra detail', 'Extra detail'], count: 1 }] }) })
    expect(html.match(/Run again\./g)).toHaveLength(1)
    expect(html.match(/Follow-up/g)).toHaveLength(1)
    expect(html.match(/Extra detail/g)).toHaveLength(1)
    expect(html.match(/Show U1 on PCB/g)).toHaveLength(1)
    expect(html).toContain('Show U2 on PCB')
    expect(html).not.toContain('data-agent-prompt="pcbway"')
  })

  it('names a missing record once, without its machine prefix', () => {
    const steps = [{ id: 'pcbway_rules' as const, label: 'PCBWay files', status: 'fail' as const, detail: '' }]
    const actions = [
      { code: 'evidence', step: 'pcbway_rules', evidence_id: 'pcbway-stackup', action: 'evidence: pcbway-stackup must be resolved with a source', details: ['evidence: pcbway-stackup must be resolved with a source'], count: 1 },
      { code: 'evidence', step: 'pcbway_rules', evidence_id: 'finish', action: 'Choose a surface', count: 1 },
    ]
    const html = render({ view: viewOf({ state: 'blocked', steps, actions }) })
    expect(html).toContain('<p>pcbway-stackup must be resolved with a source</p></li>')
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
    page = createTestPage()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    root = createRoot(page.place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await page.someTasks(); vi.unstubAllGlobals() })

  it('builds for production without waiting for a bench approval', async () => {
    const onRun = vi.fn()
    const firstArticle = vi.fn()
    await show({ onRun, api: apiOf(firstArticle) })
    page.press('Build PCBWay package')
    expect(page.place.text).not.toContain('Post-build bench checks')
    expect(onRun).toHaveBeenCalledExactlyOnceWith('production')
    expect(firstArticle).not.toHaveBeenCalled()
  })

  it.each([
    ['nothing has run', idle, 'Build PCBWay package'],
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
    page.press('Build PCBWay package')
    expect(onRun).not.toHaveBeenCalled()
    await show({ onRun, api })
    page.press('Build PCBWay package')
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
    page.press('Build PCBWay package')
    expect(onRun).toHaveBeenCalledExactlyOnceWith('production')
  })

  it('does not ask for approval after a refused build', async () => {
    const firstArticle = vi.fn().mockResolvedValueOnce(approvedRecord).mockResolvedValue(record)
    const onRun = vi.fn().mockResolvedValue(false)
    await show({ onRun, api: apiOf(firstArticle) })
    page.press('Build PCBWay package')
    await page.someTasks()
    expect(onRun).toHaveBeenCalledExactlyOnceWith('production')
    expect(firstArticle).not.toHaveBeenCalled()
    expect(page.place.text).toContain('Build PCBWay package')
  })

  it('offers a production build on a new current revision without approval', async () => {
    const api = apiOf(vi.fn().mockImplementation((_name, revision) => Promise.resolve(revision === 'r' ? approvedRecord : { ...record, revision })))
    await show({ api })
    expect(page.place.text).toContain('Build PCBWay package')
    await show({ api, project: { ...project, revision: 'r2', history: ['r2', 'r'] }, requestedRevision: 'r2' })
    expect(page.place.text).toContain('Build PCBWay package')
  })

  it.each([
    ['production' as const, 'pcbway-submission.zip'],
    ['first_article' as const, 'pcbway-first-article.zip'],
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
