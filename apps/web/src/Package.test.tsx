import { describe, expect, it, vi } from 'vitest'
import { canExceptFirmware, groupFirmwareRows, isExceptionReviewCurrent, pollFirmware } from './FirmwareExceptions'
import type { FirmwareQualification } from './firmwareLive'
import { renderToStaticMarkup } from 'react-dom/server'
import { Package } from './Package.tsx'
import { packageView } from './package'
import { initialChipsState } from './chips'
import type { useChips } from './useChips'
import type { createApi } from './api'
import type { Project } from './types'
import { createRoot } from 'react-dom/client'
import { createTestPage } from './reactTestPage'

const row: FirmwareQualification['rows'][number] = {
  ref: 'U1', scenario: 'functional', image: 'image', status: 'missing',
  detail: 'Missing coverage', exception: null, can_except: true,
}
const qualification: FirmwareQualification = {
  status: 'blocked', rows: [row], blockers: [], fingerprint: 'fingerprint', can_review: true,
}

describe('package steps display', () => {
  const renderView = (overrides: Partial<ReturnType<typeof packageView>>) => {
    const project = { name: 'board', revision: 'r', history: ['r'], jobs: [], design: { components: [] } } as unknown as Project
    const view = { ...packageView(project), state: 'blocked' as const, ...overrides }
    const chips = { state: initialChipsState, actions: {} } as unknown as ReturnType<typeof useChips>
    return renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={{ qualification, error: '', reload: () => undefined }} chips={chips} view={view} requestedRevision="r" busy={false} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  }

  it('renders skipped simulation causes as a wrapped list without duplicate keys or redundant detail', () => {
    const longCause = 'Corners that change a BOM value: references/low, references/high. They cannot count for manufacturing; keep such cases in another project.'
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const html = renderView({
        steps: [
          {
            id: 'simulation',
            label: 'Simulation',
            status: 'skipped',
            detail: `simulation: ${longCause}`,
            skipped: [
              { cause: longCause, cases: ['bench/single'] },
              { cause: longCause, cases: [] },
              { cause: 'No operator approval file is configured.', cases: ['a/1', 'a/2', 'a/3'] },
            ],
          },
          { id: 'submission_package', label: 'Submission package', status: 'skipped', detail: 'Withheld until blocking gates pass.' },
        ],
      })
      expect(html).toContain('<ul class="package-step-skipped" data-gate-detail="skipped" role="list">')
      expect(html).not.toMatch(/<dl[^>]*data-gate-detail="skipped"/)
      expect(html).toContain('1 release case not run: <span class="mono">bench/single</span>')
      expect(html).toContain('3 release cases not run: <span class="mono">a/1</span>, <span class="mono">a/2</span> and 1 more')
      expect(html).not.toContain('0 release cases not run')
      expect(html).not.toContain(`simulation: ${longCause}`)
      expect(html).toContain('Withheld until blocking gates pass.')
      expect(spy.mock.calls.filter(args => String(args[0]).includes('same key'))).toHaveLength(0)

      const distinct = renderView({
        steps: [{
          id: 'simulation',
          label: 'Simulation',
          status: 'skipped',
          detail: 'simulation: Additional coverage finding',
          skipped: [{ cause: 'Approval missing', cases: [] }],
        }],
      })
      expect(distinct).toContain('simulation: Additional coverage finding')
    } finally {
      spy.mockRestore()
    }
  })

  it.each([
    { state: 'clean' as const, erc: 0, drc: 0, parity: 0, tone: 'pass', word: 'Clean', decisionsTone: 'pass', decisionsWord: 'None' },
    { state: 'findings' as const, erc: 1, drc: 2, parity: 0, tone: 'warning', word: 'Findings', decisionsTone: 'pass', decisionsWord: 'None' },
    { state: 'unknown' as const, erc: null, drc: null, parity: null, tone: 'warning', word: 'Unknown', decisionsTone: 'neutral', decisionsWord: 'Not checked' },
  ])('separates KiCad badge and MetaRow counts for $state native checks', ({ state, erc, drc, parity, tone, word, decisionsTone, decisionsWord }) => {
    const html = renderView({
      steps: [{ id: 'checks', label: 'Checks gate', status: 'fail', detail: 'Check blocked' }],
      nativeChecks: { state, erc, drc, parity },
    })
    expect(html).toContain('<dl class="kv package-gate-checks" data-gate-detail="checks">')
    expect(html).toContain(`<dd class="package-gate-value"><span class="badge" data-status="${tone}">${word}</span><span class="package-gate-counts"><span class="meta-row"><span>ERC ${erc ?? 'unknown'}</span>`)
    expect(html).toContain(`DRC ${drc ?? 'unknown'}`)
    expect(html).toContain(`Parity ${parity ?? 'unknown'}`)
    expect(html).toContain(`<dt data-gate-part="decisions">Engineering decisions</dt><dd class="package-gate-value"><span class="badge" data-status="${decisionsTone}">${decisionsWord}</span></dd>`)
  })

  it('handles singular, plural, empty-case and zero failedCases rows', () => {
    const one = renderView({ steps: [{ id: 'simulation', label: 'Simulation', status: 'fail', detail: '', failedCases: { failed: 1, total: 1, cases: ['power/hot'] } }] })
    expect(one).toContain('data-gate-detail="failed">1 of 1 release case failed an assertion: <span class="mono">power/hot</span>')
    const many = renderView({ steps: [{ id: 'simulation', label: 'Simulation', status: 'fail', detail: '', failedCases: { failed: 2, total: 3, cases: ['a/1', 'a/2'] } }] })
    expect(many).toContain('data-gate-detail="failed">2 of 3 release cases failed an assertion: <span class="mono">a/1</span>, <span class="mono">a/2</span>')
    const noNames = renderView({ steps: [{ id: 'simulation', label: 'Simulation', status: 'fail', detail: '', failedCases: { failed: 1, total: 2, cases: [] } }] })
    expect(noNames).toContain('data-gate-detail="failed">1 of 2 release cases failed an assertion.</p>')
    const zero = renderView({ steps: [{ id: 'simulation', label: 'Simulation', status: 'fail', detail: '', failedCases: { failed: 0, total: 2, cases: [] } }] })
    expect(zero).not.toContain('data-gate-detail="failed"')
  })
})

it('renders an action title once when stored details repeat it', () => {
  const project = { name: 'board', revision: 'r', history: ['r'], jobs: [], design: { components: [] } } as unknown as Project
  const view = { ...packageView(project), state: 'blocked' as const,
    actions: [{ code: 'custom', step: 'checks', action: 'Run again.', details: ['Run again.', 'Run again. Follow-up', 'Extra detail', 'Extra detail'], count: 1 }],
    blockers: [] }
  const chips = { state: initialChipsState, actions: {} } as unknown as ReturnType<typeof useChips>
  const html = renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={{ qualification, error: '', reload: () => undefined }} chips={chips} view={view} requestedRevision="r" busy={false} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  const actions = html.slice(html.indexOf('id="package-actions"'))
  expect(actions.match(/Run again\./g)).toHaveLength(1)
  expect(actions.match(/Follow-up/g)).toHaveLength(1)
  expect(actions.match(/Extra detail/g)).toHaveLength(1)
})

it('distinguishes missing submission and open action rows', () => {
  const project = { name: 'board', revision: 'r', history: ['r'], jobs: [], design: { components: [] } } as unknown as Project
  const view = { ...packageView(project), state: 'blocked' as const, missingSubmission: true,
    blockers: [{ code: 'submission_missing', step: 'submission_package', message: 'Missing' }],
    actions: [{ code: 'submission_missing', step: 'submission_package', action: 'Run again', count: 1 }],
    consequences: [{ code: 'submission_withheld', message: 'Review only' }] }
  const chips = { state: initialChipsState, actions: {} } as unknown as ReturnType<typeof useChips>
  const html = renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={{ qualification, error: '', reload: () => undefined }} chips={chips} view={view} requestedRevision="r" busy={false} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  expect(html).toContain('id="package-submission-missing"')
  expect(html.match(/data-blocker-code="submission_missing"/g)).toHaveLength(1)
  expect(html).toContain('id="package-consequences"')
  expect(html).toMatch(/data-action-step="submission_package"><span class="badge" data-status="warning">Open<\/span>/)
  expect(html).not.toContain('data-gate-detail="checks"')
})

it('labels the actual first-article files and reports excluded references', () => {
  const project = { name: 'board', revision: 'r', history: ['r'], jobs: [], design: { components: [] } } as unknown as Project
  const view = { ...packageView(project), state: 'eligible' as const, release: 'first_article' as const, excluded: ['H1'], submissionFiles: ['pcbway-first-article.zip'] }
  const chips = { state: initialChipsState, actions: {} } as unknown as ReturnType<typeof useChips>
  const html = renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={{ qualification, error: '', reload: () => undefined }} chips={chips} view={view} requestedRevision="r" busy={false} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  expect(html).toContain('First article')
  expect(html).toContain('H1')
  expect(html).toContain('Latest run: First article')
  expect(html).toContain('Prototype only. Not for production.')
  expect(html).not.toContain('Submission files</h5>')
})

it('blocks a first-article run until approval and resets the choice on revision changes', async () => {
  const page = createTestPage()
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  const root = createRoot(page.place as unknown as Element)
  const onRun = vi.fn()
  const record = { revision: 'r', fingerprint: 'f', can_approve: false, approved_by: null, approved_at: null, deferred: [] }
  const api = { firstArticle: vi.fn().mockResolvedValue(record) } as unknown as ReturnType<typeof createApi>
  const chips = { state: initialChipsState, actions: {} } as unknown as ReturnType<typeof useChips>
  const show = (revision: string) => {
    const project = { name: 'board', revision, history: [revision], jobs: [], design: { components: [] } } as unknown as Project
    root.render(<Package project={project} api={api} firmware={{ qualification, error: '', reload: () => undefined }} chips={chips} view={packageView(project)} requestedRevision={revision} busy={false} onRun={onRun} onDownload={() => undefined} onSelectRef={() => undefined} />)
  }
  try {
    show('r')
    await page.someTasks()
    page.press('Run checks and build package')
    expect(onRun).toHaveBeenLastCalledWith('production')
    page.press('First article')
    await page.someTasks()
    page.press('Build first-article package')
    expect(onRun).toHaveBeenCalledTimes(1)
    show('r2')
    await page.someTasks()
    show('r')
    await page.someTasks()
    page.press('Run checks and build package')
    expect(onRun).toHaveBeenLastCalledWith('production')
    expect(onRun).toHaveBeenCalledTimes(2)
  } finally {
    root.unmount()
    await page.someTasks()
    vi.unstubAllGlobals()
  }
})

it('refreshes approval when a first-article submission is refused', async () => {
  const page = createTestPage()
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  const root = createRoot(page.place as unknown as Element)
  const record = { revision: 'r', fingerprint: 'f', can_approve: true, approved_by: 'Lee', approved_at: 'now', deferred: [] }
  const firstArticle = vi.fn().mockResolvedValueOnce(record).mockResolvedValue({ ...record, approved_by: null, approved_at: null })
  const api = { firstArticle } as unknown as ReturnType<typeof createApi>
  const project = { name: 'board', revision: 'r', history: ['r'], jobs: [], design: { components: [] } } as unknown as Project
  const chips = { state: initialChipsState, actions: {} } as unknown as ReturnType<typeof useChips>
  const onRun = vi.fn().mockResolvedValue(false)
  try {
    root.render(<Package project={project} api={api} firmware={{ qualification, error: '', reload: () => undefined }} chips={chips} view={packageView(project)} requestedRevision="r" busy={false} onRun={onRun} onDownload={() => undefined} onSelectRef={() => undefined} />)
    await page.someTasks()
    page.press('First article')
    await page.someTasks()
    page.press('Build first-article package')
    await page.someTasks()
    expect(onRun).toHaveBeenCalledWith('first_article')
    expect(firstArticle).toHaveBeenCalledTimes(2)
    page.press('Build first-article package')
    expect(onRun).toHaveBeenCalledTimes(1)
  } finally {
    root.unmount()
    await page.someTasks()
    vi.unstubAllGlobals()
  }
})

it('renders the ordered path, state, details and package information', () => {
  const project = { name: 'board', revision: 'r', history: ['r'], jobs: [], design: { components: [] } } as unknown as Project
  const view = packageView(project)
  const chips = { state: { ...initialChipsState, announcement: 'Saved', load: 'ready', answer: { revision: 'r', catalog: { label: '', version: null, available: true }, suppliers: [], stated: [], accepted: [], open: [] } }, actions: {} } as unknown as ReturnType<typeof useChips>
  const firmware = { qualification, error: '', reload: () => undefined }
  const render = (state: typeof view) => renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={firmware} chips={chips} view={state} requestedRevision="r" busy={false} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  const html = render(view)
  expect([...html.matchAll(/data-path-step="([^"]+)" data-path-state="([^"]+)"/g)].map(match => [match[1], match[2]])).toEqual([['chips', 'none'], ['firmware', 'attention'], ['run', 'todo'], ['files', 'locked']])
  expect(html).toMatch(/data-path-step="chips" data-path-state="none"><details>/)
  expect(html).toMatch(/class="package-path-node" aria-hidden="true">–<\/span>[\s\S]*?data-status="neutral">None<\/span>/)
  expect(html).toMatch(/data-path-step="firmware" data-path-state="attention"><details open=""/)
  expect(html).toMatch(/id="package-chips-title" tabindex="-1"/)
  expect(html).toContain('<span id="package-chips-status" class="sr-only" aria-live="polite">Saved</span>')
  expect(html.indexOf('id="package-chips-status"')).toBeLessThan(html.indexOf('<details'))
  expect(html).toMatch(/id="package-about"[^>]*>[\s\S]*id="package-idle-note"[\s\S]*id="package-revision"/)
  expect(html).toMatch(/id="package-firmware-about"[^>]*>[\s\S]*Only signed-in project owners/)
  const steps = [...html.matchAll(/<li data-path-step="([^"]+)"[\s\S]*?<\/details>(?:<div id="package-(?:chips|firmware)-about"[\s\S]*?<\/div>)?<\/li>/g)]
  expect(steps).toHaveLength(4)
  for (const [, id, markup] of steps.map(match => [match[0], match[1], match[0]])) {
    const summary = markup.match(/<summary[\s\S]*?<\/summary>/)?.[0] ?? ''
    expect((summary.match(/data-info-tip-button/g) ?? []).length).toBe(id === 'firmware' ? 1 : 0)
    expect(markup).not.toMatch(/class="package-path-body">[\s\S]*<details/)
    if (id === 'firmware') expect(markup).toMatch(/<\/details><div id="package-firmware-about"/)
  }
  const blocked = render({ ...view, state: 'blocked', blockers: [{ code: 'x', message: 'Blocked', step: 'checks' }] })
  expect(blocked).toMatch(/<section id="package-blockers"><h5 class="package-panel-title">All gate findings/)
  expect(blocked.match(/<section id="package-blockers">[\s\S]*?<\/section>/)?.[0]).not.toContain('<summary')
  expect(html).not.toContain('id="package-chips-about"')
  expect(html).toMatch(/id="package-summary" class="sr-only" aria-live="polite"/)
  expect(render({ ...view, state: 'running' })).toMatch(/id="package-summary" class="muted" aria-live="polite"/)
  const older = { ...project, history: ['new', 'r'] }
  const olderHtml = renderToStaticMarkup(<Package project={older} api={{} as ReturnType<typeof createApi>} firmware={firmware} chips={chips} view={{ ...view, summary: 'Viewing an older revision. Current is new' }} requestedRevision="r" busy={false} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  expect(olderHtml).toContain('id="package-summary" class="muted" aria-live="polite">Viewing an older revision.')
  const accepted = { ref: 'U1', mpn: '', catalog: '', version: null, category: '', entry: '', description: null, source: '' }
  const completedChips = { ...chips, state: { ...chips.state, answer: { ...chips.state.answer!, accepted: [accepted] } } }
  const doneHtml = renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={firmware} chips={completedChips} view={view} requestedRevision="r" busy={false} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  expect(doneHtml).toMatch(/data-path-step="chips" data-path-state="done"><details>/)
  expect(doneHtml).toContain('>1 accepted</span>')
  const openChip = { ref: 'U2', mpn: 'X', value: 'X', can_declare: false, found: null, statement: null, note: null }
  const openChips = { ...chips, state: { ...chips.state, answer: { ...chips.state.answer!, open: [openChip] } } }
  const tipHtml = renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={firmware} chips={openChips} view={view} requestedRevision="r" busy={false} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  expect(tipHtml).toMatch(/id="package-chips-title"[^>]*>[^<]*<\/h4><button[^>]*data-info-tip-button/)
  expect(tipHtml).toMatch(/<\/details><div id="package-chips-about"[^>]*>[\s\S]*id="package-chips-mcu-note"/)
  for (const state of [{ ...firmware, qualification: null }, { ...firmware, error: 'Error' }]) {
    const noTip = renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={state} chips={chips} view={view} requestedRevision="r" busy={false} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
    expect(noTip).not.toContain('id="package-firmware-about"')
  }
})

describe('firmware exception authorization', () => {
  it('requires reviewer access, the current revision, a fingerprint and an eligible non-failed row', () => {
    expect(canExceptFirmware(qualification, row, true)).toBe(true)
    expect(canExceptFirmware({ ...qualification, can_review: false }, row, true)).toBe(false)
    expect(canExceptFirmware(qualification, row, false)).toBe(false)
    expect(canExceptFirmware({ ...qualification, fingerprint: '' }, row, true)).toBe(false)
    expect(canExceptFirmware(qualification, { ...row, can_except: false }, true)).toBe(false)
    expect(canExceptFirmware(qualification, { ...row, status: 'fail' }, true)).toBe(false)
    expect(canExceptFirmware(qualification, { ...row, status: 'exception' }, true)).toBe(false)
    expect(canExceptFirmware({ ...qualification, rows: [row, { ...row, image: 'old', status: 'fail', can_except: false }] }, row, true)).toBe(false)
  })
})

it('groups identical historical rows without duplicate keys', () => {
  const failed = { ...row, status: 'fail', can_except: false }
  const groups = groupFirmwareRows([failed, failed, { ...failed, detail: 'other failure' }])
  expect(groups.map(group => group.rows.length)).toEqual([3])
  expect(new Set(groups.map(group => group.key)).size).toBe(1)
})

it('requires a fresh review when fingerprint or selected row changes', () => {
  const review = { row, fingerprint: qualification.fingerprint, project: 'project', revision: 'revision' }
  const context = { project: 'project', revision: 'revision', current: true }
  expect(isExceptionReviewCurrent(review, qualification, context)).toBe(true)
  expect(isExceptionReviewCurrent(review, { ...qualification, fingerprint: 'new' }, context)).toBe(false)
  expect(isExceptionReviewCurrent(review, { ...qualification, rows: [{ ...row, image: 'new' }] }, context)).toBe(false)
  expect(isExceptionReviewCurrent(review, qualification, { ...context, current: false })).toBe(false)
  expect(isExceptionReviewCurrent(review, qualification, { ...context, project: 'other' })).toBe(false)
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
