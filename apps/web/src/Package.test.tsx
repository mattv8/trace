import { expect, it, vi } from 'vitest'
import { groupFirmwareRows, pollFirmware } from './FirmwareCoverage'
import type { FirmwareQualification } from './firmwareLive'
import { renderToStaticMarkup } from 'react-dom/server'
import { Package } from './Package.tsx'
import { packageView } from './package'
import { initialChipsState } from './chips'
import type { useChips } from './useChips'
import type { createApi } from './api'
import type { Project } from './types'

const row: FirmwareQualification['rows'][number] = {
  ref: 'U1', scenario: 'functional', image: 'image', status: 'missing',
  detail: 'Missing coverage',
}
const qualification: FirmwareQualification = {
  status: 'blocked', rows: [row], blockers: [], fingerprint: 'fingerprint',
}

it('renders the ordered path, state, details and package information', () => {
  const project = { name: 'board', revision: 'r', history: ['r'], jobs: [], design: { components: [] } } as unknown as Project
  const view = packageView(project)
  const chips = { state: { ...initialChipsState, announcement: 'Saved', load: 'ready', answer: { revision: 'r', catalog: { label: '', version: null, available: true }, suppliers: [], stated: [], accepted: [], open: [] } }, actions: {} } as unknown as ReturnType<typeof useChips>
  const firmware = { qualification, error: '', reload: () => undefined }
  const render = (state: typeof view) => renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={firmware} chips={chips} view={state} requestedRevision="r" busy={false} canSign onSign={async () => {}} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  const html = render(view)
  expect([...html.matchAll(/data-path-step="([^"]+)" data-path-state="([^"]+)"/g)].map(match => [match[1], match[2]])).toEqual([['chips', 'none'], ['firmware', 'attention'], ['run', 'todo'], ['sign-off', 'todo'], ['files', 'locked']])
  expect(html).toMatch(/data-path-step="chips" data-path-state="none"><details>/)
  expect(html).toMatch(/class="package-path-node" aria-hidden="true">–<\/span>[\s\S]*?data-status="neutral">None<\/span>/)
  expect(html).toMatch(/data-path-step="firmware" data-path-state="attention"><details open=""/)
  expect(html).toMatch(/id="package-chips-title" tabindex="-1"/)
  expect(html).toContain('<span id="package-chips-status" class="sr-only" aria-live="polite">Saved</span>')
  expect(html.indexOf('id="package-chips-status"')).toBeLessThan(html.indexOf('<details'))
  expect(html).toMatch(/id="package-about"[^>]*>[\s\S]*id="package-idle-note"[\s\S]*id="package-revision"/)
  expect(html).toMatch(/id="package-firmware-about"[^>]*>[\s\S]*Failed and missing tests go on the sign-off list/)
  const steps = [...html.matchAll(/<li data-path-step="([^"]+)"[\s\S]*?<\/details>(?:<div id="package-(?:chips|firmware)-about"[\s\S]*?<\/div>)?<\/li>/g)]
  expect(steps).toHaveLength(5)
  for (const [, id, markup] of steps.map(match => [match[0], match[1], match[0]])) {
    const summary = markup.match(/<summary[\s\S]*?<\/summary>/)?.[0] ?? ''
    expect((summary.match(/data-info-tip-button/g) ?? []).length).toBe(id === 'firmware' ? 1 : 0)
    expect(markup).not.toMatch(/class="package-path-body">[\s\S]*<details/)
    if (id === 'firmware') expect(markup).toMatch(/<\/details><div id="package-firmware-about"/)
  }
  const blocked = render({ ...view, state: 'blocked', points: [{ kind: 'broken', code: 'x', message: 'Blocked', names: [], ref: null, count: 1, signable: false }] })
  expect(blocked).toContain('id="package-broken"')
  expect(blocked).not.toContain('id="package-blockers"')
  expect(html).not.toContain('id="package-chips-about"')
  expect(html).toMatch(/id="package-summary" class="sr-only" aria-live="polite"/)
  expect(render({ ...view, state: 'running' })).toMatch(/id="package-summary" class="muted" aria-live="polite"/)
  const older = { ...project, history: ['new', 'r'] }
  const olderHtml = renderToStaticMarkup(<Package project={older} api={{} as ReturnType<typeof createApi>} firmware={firmware} chips={chips} view={{ ...view, summary: 'Viewing an older revision. Current is new' }} requestedRevision="r" busy={false} canSign onSign={async () => {}} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  expect(olderHtml).toContain('id="package-summary" class="muted" aria-live="polite">Viewing an older revision.')
  const accepted = { ref: 'U1', mpn: '', catalog: '', version: null, category: '', entry: '', description: null, source: '' }
  const completedChips = { ...chips, state: { ...chips.state, answer: { ...chips.state.answer!, accepted: [accepted] } } }
  const doneHtml = renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={firmware} chips={completedChips} view={view} requestedRevision="r" busy={false} canSign onSign={async () => {}} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  expect(doneHtml).toMatch(/data-path-step="chips" data-path-state="done"><details>/)
  expect(doneHtml).toContain('>1 accepted</span>')
  const openChip = { ref: 'U2', mpn: 'X', value: 'X', can_declare: false, found: null, statement: null, note: null }
  const openChips = { ...chips, state: { ...chips.state, answer: { ...chips.state.answer!, open: [openChip] } } }
  const tipHtml = renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={firmware} chips={openChips} view={view} requestedRevision="r" busy={false} canSign onSign={async () => {}} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
  expect(tipHtml).toMatch(/id="package-chips-title"[^>]*>[^<]*<\/h4><button[^>]*data-info-tip-button/)
  expect(tipHtml).toMatch(/<\/details><div id="package-chips-about"[^>]*>[\s\S]*id="package-chips-mcu-note"/)
  for (const state of [{ ...firmware, qualification: null }, { ...firmware, error: 'Error' }]) {
    const noTip = renderToStaticMarkup(<Package project={project} api={{} as ReturnType<typeof createApi>} firmware={state} chips={chips} view={view} requestedRevision="r" busy={false} canSign onSign={async () => {}} onRun={() => undefined} onDownload={() => undefined} onSelectRef={() => undefined} />)
    expect(noTip).not.toContain('id="package-firmware-about"')
  }
  for (const state of ['idle', 'running', 'blocked', 'needs-sign-off', 'signed-off', 'stale'] as const) {
    const panel = render({ ...view, state, submissionFiles: state === 'signed-off' ? ['pcbway-submission.zip'] : [] })
    expect(panel).toContain(`data-package-state="${state}"`)
    expect(panel).toContain('id="package-signoff-title"')
    expect(panel.includes('id="package-submission-files"')).toBe(state === 'signed-off')
    expect(panel.includes('id="package-disclaimer"')).toBe(state === 'signed-off')
    if (state === 'signed-off') {
      expect(panel).toContain('id="package-run"')
      expect(panel).not.toContain('id="package-run-confirm"')
    }
  }
  const failedJob = { id: 'failed', revision: 'r', kind: 'manufacturing', status: 'failed', files: [], findings: [{ severity: 'error', code: 'drc', message: 'Board failed', ref: 'U1' }] }
  const withoutGate = { ...project, jobs: [failedJob] } as Project
  const failed = render(packageView(withoutGate))
  expect(failed).toContain('id="package-blockers"')
  expect(failed).toContain('Board failed')
  expect(failed).toContain('aria-label="Show U1 on PCB"')
  expect(failed).not.toContain('id="package-path-run-empty"')
  const oldGate = { revision: 'r', job_id: 'failed', status: 'blocked', steps: [], blockers: [{ code: 'old', message: 'Old gate detail', step: 'checks' }], submission_files: [], review_files: [] }
  const old = render(packageView({ ...project, jobs: [{ ...failedJob, gate: oldGate }] } as Project))
  expect(old).toContain('id="package-blocker-list"')
  expect(old).toContain('Old gate detail')
  expect(old).not.toContain('id="package-path-run-empty"')
})

it('groups identical historical rows without duplicate keys', () => {
  const failed = { ...row, status: 'fail' }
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
