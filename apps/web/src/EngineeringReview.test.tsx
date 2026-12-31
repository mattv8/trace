import { renderToStaticMarkup } from 'react-dom/server'
import type { ComponentProps } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { EngineeringNotes, ReviewSummary, RunChecksButton } from './EngineeringReview.tsx'
import type { PackageView } from './package'
import type { ProjectReview, ReviewItem } from './engineeringReview'
import { createTestPage, installTestPage } from './reactTestPage'
import type { EngineeringReviewState } from './useEngineeringReview'

function item(overrides: Partial<ReviewItem> & Pick<ReviewItem, 'id'>): ReviewItem {
  return {
    label: overrides.id, state: 'open', why: 'not_resolved', refusal: null, resolution: null, history_complete: true,
    accepts: null, limits: null, reopens: true, required: false, disposition: null, findings: [], record: null,
    ...overrides,
  }
}

function review(items: ReviewItem[]): ProjectReview {
  return {
    revision: 'abc123def456789', items, handoff: '# Handoff',
    kicad: { state: 'clean', erc: 0, drc: 0, parity: 0, problems: [], job_id: 'job-1', finished_at: null },
    package: { state: 'not_run', output: null, firmware: null, steps: [], blockers: [], job_id: null, finished_at: null },
  }
}

const ready = (data: ProjectReview): EngineeringReviewState => ({ status: 'ready', review: data, retry: () => {} })
const summaryHtml = (props: Partial<ComponentProps<typeof ReviewSummary>>) =>
  renderToStaticMarkup(<ReviewSummary review={ready(review([]))} pkg={null} running={false} stage="kicad" onSelectStage={() => {}} findingCount={0} errorFindingCount={0} packageProgress={{ blockerCount: 0 }} {...props} />)

it('renders pad spacing under its engineering label and falls back for malformed data', () => {
  const finding = { code: 'pcbway_pad_spacing', severity: 'warning' as const, ref: 'IC1', accepted: false, message: 'First sentence. Remaining detail.' }
  const entry = item({ id: 'pad-spacing-ic1', label: 'Pad spacing for a solder mask bridge',
    findings: [{ ...finding, pad_spacing: { status: 'below' } }] })
  const fallback = renderToStaticMarkup(<EngineeringNotes review={ready(review([entry]))} />)
  expect(fallback).toContain('Pad spacing for a solder mask bridge')
  expect(fallback).toContain('First sentence. Remaining detail.')
  expect(fallback).not.toContain('data-pad-spacing=')
  entry.findings[0].pad_spacing = {
    status: 'unverified', pairs: [], unmeasured_pads: ['1'],
    choices: { process: null, outer_copper_oz: null, solder_mask_color: null },
    minimum_mm: null, limits: [], compatible_colors: [], source: 'https://example.com', verified_on: '2026-12-31',
  }
  const structured = renderToStaticMarkup(<EngineeringNotes review={ready(review([entry]))} />)
  expect(structured).toContain('Pad spacing for a solder mask bridge')
  expect(structured).toContain('data-pad-spacing="IC1"')
  expect(structured).toContain('First sentence.')
  expect(structured).not.toContain('Remaining detail.')
})

it('shows advisory history as plain text without action controls', () => {
  const data = review([
    item({ id: 'a', label: 'Pins', record: { category: 'decision', text: '<b>Evidence</b>', source: 'javascript:bad' } }),
    item({ id: 'b', label: 'Power', state: 'resolved' }),
    item({ id: 'finding:error', label: 'Direct error' }),
  ])
  const html = renderToStaticMarkup(<EngineeringNotes review={ready(data)} />)
  expect(html).toContain('<details id="engineering-notes"')
  expect(html).not.toContain(' open=')
  expect(html).toContain('Pins')
  expect(html).toContain('Power')
  expect(html).not.toContain('Direct error')
  expect(html).toContain('Open')
  expect(html).toContain('Resolved')
  expect(html).toContain('&lt;b&gt;Evidence&lt;/b&gt;')
  expect(html).toContain('javascript:bad')
  expect(html).not.toContain('href=')
  expect(html).not.toContain('<button')
  expect(html.match(/data-note-evidence/g)).toHaveLength(1)
})

it('hides notes for an empty or unavailable review', () => {
  expect(renderToStaticMarkup(<EngineeringNotes review={ready(review([]))} />)).toBe('')
  expect(renderToStaticMarkup(<EngineeringNotes review={ready(review([item({ id: 'finding:error' })]))} />)).toBe('')
  expect(renderToStaticMarkup(<EngineeringNotes review={{ ...ready(review([])), status: 'error', review: null }} />)).toBe('')
})

it('shows requirement origins and accepted evidence as advisory notes', () => {
  const entry = item({ id: 'rule', required: true, project_required: true, profile_required: null, accepts: ['decision'], accepts_sources: ['project_rule', 'profile'] })
  const html = renderToStaticMarkup(<EngineeringNotes review={ready(review([entry]))} />)
  expect(html).not.toContain('Blocks package')
  expect(html).not.toContain('<button')
  expect(html).toContain('data-review-section="requirement"')
  expect(html).toContain('<dt>Required by</dt><dd>Project rule</dd>')
  expect(html).toContain('<dt>Package profile</dt><dd>Not evaluated until the first export</dd>')
  expect(html).toContain('<dt>Accepts</dt><dd>A decision</dd>')
  expect(html).toMatch(/<dt>Rule from<\/dt><dd><[^>]*class="meta-row"[^>]*>.*Project rule.*Package profile/)
})

it('omits requirement details for resolved items and items without requirements or sources', () => {
  for (const entry of [
    item({ id: 'resolved', state: 'resolved', required: true, accepts_sources: ['project_rule'] }),
    item({ id: 'open' }),
  ]) {
    expect(renderToStaticMarkup(<EngineeringNotes review={ready(review([entry]))} />)).not.toContain('data-review-section="requirement"')
  }
})

it('shows category sources even when evidence is not required', () => {
  const entry = item({ id: 'rule', accepts: ['measurement'], accepts_sources: ['built_in'] })
  const html = renderToStaticMarkup(<EngineeringNotes review={ready(review([entry]))} />)
  expect(html).toContain('data-review-section="requirement"')
  expect(html).toContain('Built-in rule')
  expect(html).not.toContain('<dt>Required by</dt>')
})

it('keeps requirement metadata on finding items without repeating KiCad findings', () => {
  const entry = item({ id: 'finding:pin', project_required: true, profile_required: null, accepts: [], findings: [{ code: 'PIN', message: 'KiCad finding', severity: 'error', accepted: false }] })
  const html = renderToStaticMarkup(<EngineeringNotes review={ready(review([entry]))} />)
  expect(html).toContain('Project rule')
  expect(html).toContain('Not evaluated until the first export')
  expect(html).toContain('No categories')
  expect(html).not.toContain('KiCad finding')
})

it('offers retry only for transient non-timeout termination to writable users', () => {
  const data = review([])
  data.kicad = { ...data.kicad, state: 'unknown', termination: { kind: 'memory', step: 'drc.json', transient: true } }
  const renderSummary = (readOnly = false) => summaryHtml({ review: ready(data), readOnly, onRetryKicad: () => {} })
  expect(renderSummary()).toMatch(/data-summary-part="kicad">.*?<\/button><button id="checks-kicad-retry"/)
  expect(summaryHtml({ review: ready(data), running: true, onRetryKicad: () => {} })).toMatch(/id="checks-kicad-retry"[^>]*disabled=""/)
  expect(renderSummary(true)).not.toContain('id="checks-kicad-retry"')
  data.kicad.termination = { kind: 'timeout', step: 'drc.json', transient: true }
  expect(renderSummary()).not.toContain('id="checks-kicad-retry"')
})

describe('ReviewSummary', () => {
  const pkg: PackageView = { state: 'blocked', summary: 'Blocked', jobId: '', steps: [{ id: 'checks', label: 'Checks', status: 'fail', detail: '' }], blockers: [], submissionFiles: ['manufacturing-submission.zip'], reviewFiles: [] }

  it('shows two tabs without controls inside them', () => {
    const html = summaryHtml({ review: ready(review([item({ id: 'pin-review' })])), pkg, stage: 'package', findingCount: 4, packageProgress: { blockerCount: 2 } })
    expect(html).toContain('role="tablist" aria-label="Checks stages"')
    for (const part of ['kicad', 'package']) expect(html).toContain(`<div role="presentation" class="checks-summary-part" data-summary-part="${part}"><button type="button" role="tab" id="checks-stage-${part}"`)
    expect(html).not.toContain('checks-stage-review')
    expect(html).toContain('id="checks-stage-kicad" aria-selected="false" aria-controls="checks-findings-panel" tabindex="-1"')
    expect(html.match(/<button/g)).toHaveLength(2)
    expect(html).toContain('ERC 0')
    expect(html).toContain('4 design findings')
    expect(html).toContain('id="checks-stage-package" aria-selected="true" aria-controls="package-panel"')
    expect(html).toContain('>2 blockers<')
    expect(html).not.toContain('review only')
    expect(html).not.toContain('1 open')
    expect(html).toContain('id="checks-package-status" class="badge checks-summary-badge" data-status="fail"')
    expect(html).toContain('>submission<')
    expect(html).not.toContain('checks-review-caveat')
  })

  it('announces the KiCad state once, outside the tabs', () => {
    const html = summaryHtml({ running: true })
    expect(html.match(/aria-live/g)).toHaveLength(1)
    expect(html).toMatch(/<\/div><span class="sr-only" aria-live="polite">KiCad checks: Running…<\/span><\/section>$/)
  })

  it('reports the review as unknown after an error', () => {
    expect(summaryHtml({ review: { status: 'error', review: null, retry: () => {} } })).toContain('>Unknown<')
  })
})

describe('ReviewSummary stage choice', () => {
  let page: ReturnType<typeof createTestPage>
  let root: Root
  beforeEach(() => {
    page = installTestPage()
    root = createRoot(page.place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await page.someTasks(); vi.unstubAllGlobals() })
  const tab = (stage: string) => page.place.all().find(node => node.handlers?.id as unknown === `checks-stage-${stage}`)!
  const props = { review: ready(review([])), pkg: null, running: false, findingCount: 0, errorFindingCount: 0, packageProgress: { blockerCount: 0 } }

  it('selects by click and by arrow key, and moves the focus with the key', async () => {
    const onSelectStage = vi.fn()
    const focus = vi.fn()
    const getElementById = vi.fn(() => ({ focus }))
    root.render(<ReviewSummary {...props} stage="kicad" onSelectStage={onSelectStage} />)
    await page.someTasks()
    tab('package').handlers.onClick()
    expect(onSelectStage).toHaveBeenLastCalledWith('package')
    vi.stubGlobal('document', { getElementById })
    const preventDefault = vi.fn()
    tab('kicad').handlers.onKeyDown({ key: 'ArrowRight', preventDefault })
    tab('kicad').handlers.onKeyDown({ key: 'Enter', preventDefault })
    vi.stubGlobal('document', page.globals.document)
    expect(getElementById).toHaveBeenCalledWith('checks-stage-package')
    expect(focus).toHaveBeenCalledTimes(1)
    expect(preventDefault).toHaveBeenCalledTimes(1)
    expect(onSelectStage).toHaveBeenLastCalledWith('package')
    expect(onSelectStage).toHaveBeenCalledTimes(2)
  })
})

it('keeps the run button disabled for viewers and describes why', () => {
  const html = renderToStaticMarkup(<RunChecksButton running={false} busy={false} readOnly onRun={() => {}} />)
  expect(html).toContain('disabled=""')
  expect(html).toContain('aria-describedby="checks-read-only"')
})

describe('EngineeringNotes parameter ranges', () => {
  const range = { severity: 'warning' as const, code: 'PARAMETER_RANGE', message: 'Q1 Vce 30 V is above the published 20 V', accepted: false, ref: 'Q1' }

  it('shows range and saved context on finding items without controls', () => {
    const html = renderToStaticMarkup(<EngineeringNotes review={ready(review([item({
      id: 'finding:power', findings: [range, { ...range, code: 'clearance', message: 'Already shown by KiCad' }], limits: { max_voltage_v: 20, max_current_a: 0 },
      disposition: { needs: 'measurement', action: 'Measure rail', responsible: 'Alex', limit: '20 V', risk: 'Damage' },
      record: { category: 'decision', text: 'Saved evidence', source: 'Bench', result: 'pass' },
    })]))} />)
    expect(html).toContain('data-review-section="parameter-ranges"')
    expect(html.split(range.message).length - 1).toBe(1)
    expect(html).not.toContain('Already shown by KiCad')
    for (const text of ['Measure rail', 'Alex', '20 V', '0 A', 'Damage', 'Saved evidence', 'Bench', 'Result: pass']) expect(html).toContain(text)
    expect(html).not.toContain('<button')
  })

  it('leaves an item without out-of-range overrides unchanged', () => {
    const html = renderToStaticMarkup(<EngineeringNotes review={ready(review([item({ id: 'power', findings: [{ ...range, code: 'GENERIC' }] })]))} />)
    expect(html).not.toContain('parameter-ranges')
  })
})
