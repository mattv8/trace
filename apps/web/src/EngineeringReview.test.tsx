import { renderToStaticMarkup } from 'react-dom/server'
import type { ComponentProps } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ReviewPanel, ReviewSummary } from './EngineeringReview.tsx'
import type { PackageView } from './package'
import type { ProjectReview, ReviewItem } from './engineeringReview'
import { createTestPage } from './reactTestPage'
import type { EngineeringReviewState } from './useEngineeringReview'

const noChanges = { added: [], removed: [], changed: [], other: [], generated: false }

function item(overrides: Partial<ReviewItem> & Pick<ReviewItem, 'id'>): ReviewItem {
  return {
    label: overrides.id, state: 'open', why: 'not_resolved', refusal: null, resolution: null, history_complete: true,
    accepts: null, limits: null, reopens: true, required: false, disposition: null, findings: [], record: null,
    ...overrides,
  }
}

function review(items: ReviewItem[], handoff = '# Handoff'): ProjectReview {
  return {
    revision: 'abc123def456789', items, handoff,
    kicad: { state: 'clean', erc: 0, drc: 0, parity: 0, problems: [], job_id: 'job-1', finished_at: null },
    package: { state: 'not_run', output: null, firmware: null, steps: [], blockers: [], job_id: null, finished_at: null },
  }
}

const ready = (data: ProjectReview): EngineeringReviewState => ({ status: 'ready', review: data, retry: () => {}, chosen: null, choose: () => {} })
const panelHtml = (state: EngineeringReviewState, props: Partial<ComponentProps<typeof ReviewPanel>> = {}) =>
  renderToStaticMarkup(<ReviewPanel review={state} onOpenRef={() => {}} onShowFindings={() => {}} {...props} />)
const summaryHtml = (props: Partial<ComponentProps<typeof ReviewSummary>>) =>
  renderToStaticMarkup(<ReviewSummary review={ready(review([]))} pkg={null} running={false} stage="kicad" onSelectStage={() => {}} findingCount={0} errorFindingCount={0} packageProgress={{ blockerCount: 0 }} {...props} />)
const detailOf = (html: string) => html.slice(html.indexOf('id="checks-review-detail"'))

it('shows requirement origins and accepted evidence without changing the package blocker tag', () => {
  const entry = item({ id: 'rule', required: true, project_required: true, profile_required: null, accepts: ['decision'], accepts_sources: ['project_rule', 'profile'] })
  const html = detailOf(panelHtml(ready(review([entry])), { releaseBlockingIds: new Set(['rule']) }))
  expect(html).toContain('Blocks package')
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
    expect(detailOf(panelHtml(ready(review([entry]))))).not.toContain('data-review-section="requirement"')
  }
})

it('shows category sources even when evidence is not required', () => {
  const entry = item({ id: 'rule', accepts: ['measurement'], accepts_sources: ['built_in'] })
  const html = detailOf(panelHtml(ready(review([entry]))))
  expect(html).toContain('data-review-section="requirement"')
  expect(html).toContain('Built-in rule')
  expect(html).not.toContain('<dt>Required by</dt>')
})

it('offers retry only for transient non-timeout termination to writable users', () => {
  const data = review([])
  data.kicad = { ...data.kicad, state: 'unknown', termination: { kind: 'memory', step: 'drc.json', transient: true } }
  const renderSummary = (readOnly = false) => summaryHtml({ review: ready(data), readOnly, onRetryKicad: () => {} })
  expect(renderSummary()).toMatch(/data-summary-part="kicad">.*?<\/button><button id="checks-kicad-retry"/)
  const running = summaryHtml({ review: ready(data), running: true, onRetryKicad: () => {} })
  expect(running).toMatch(/id="checks-kicad-retry"[^>]*disabled=""/)
  expect(renderSummary(true)).not.toContain('id="checks-kicad-retry"')
  data.kicad.termination = { kind: 'timeout', step: 'drc.json', transient: true }
  expect(renderSummary()).not.toContain('id="checks-kicad-retry"')
})

it('shows routed-path and release-coverage finding details', () => {
  const page = panelHtml(ready(review([item({
    id: 'finding:routed_path',
    findings: [
      { severity: 'error', code: 'routed_path', message: 'Too long', accepted: false, rule_id: 'supply',
        routed_path: { rule_id: 'supply', from_pad: 'U1.1', to_pad: 'C1.1', net: 'VDD', status: 'fail', reason: null,
          length_mm: 12, via_count: 0, layer_changes: 0, layers: ['F.Cu'], limits: { max_length_mm: 10, max_vias: 0 },
          geometry: null, return_path: { status: 'not_requested' }, revision: 'abc' } },
      { severity: 'warning', code: 'release_coverage', message: 'Missing coverage', accepted: false, benches: ['startup', 'load'] },
    ],
  })])))
  expect(page).toContain('Rule: <span class="mono">supply</span>')
  expect(page).toContain('U1.1')
  expect(page).toContain('C1.1')
  expect(page).toContain(': Fail')
  expect(page).toContain('Benches: startup, load')
})

const pinReview = item({
  id: 'pin-review', label: 'Pin types and package mappings', why: 'reopened', reopens: true, accepts: null,
  disposition: { needs: 'review', responsible: 'Agent, then Matt', action: 'Add U7 to the pin table and check J3 pad order.' },
  resolution: { revision: 'e47c09b5a935ffff', same_text: true, changes: { added: ['U7', 'C30'], removed: ['R9'], changed: ['J1'], other: ['routing'], generated: false } },
  findings: [{ severity: 'warning', code: 'unlisted_pads', message: 'U7 has pads without a pin type', ref: 'U7', accepted: false }],
  record: { category: 'decision', text: 'The pin table was checked against the datasheet.', source: 'https://example.com/datasheet' },
})

it('shows built-board limits, drawing sources and failed results in the selected detail', () => {
  const html = panelHtml(ready(review([item({
    id: 'footprint-sensor', footprint_source: 'Drawing 123',
    disposition: { needs: 'built-board', responsible: 'Lee', action: 'Measure ripple', limit: 'under 50 mV' },
    record: { category: 'measurement', text: 'Measured', source: 'Scope', result: 'fail' },
  })])))
  expect(html).toContain('Needs the built board')
  expect(html).toContain('under 50 mV')
  expect(html).toContain('Drawing 123')
  expect(html).toContain('>fail<')
  expect(html).toContain('Closes with a physical measurement')
})

describe('ReviewSummary', () => {
  const pkg: PackageView = { state: 'blocked', summary: 'Blocked', jobId: '', steps: [{ id: 'checks', label: 'Checks', status: 'fail', detail: '' }], blockers: [], submissionFiles: ['pcbway-submission.zip'], reviewFiles: [] }

  it('shows the three results as tabs without controls inside them', () => {
    const html = summaryHtml({ review: ready(review([pinReview])), pkg, stage: 'review', findingCount: 4, packageProgress: { blockerCount: 2 } })
    expect(html).toContain('role="tablist" aria-label="Checks stages"')
    for (const part of ['kicad', 'review', 'package']) expect(html).toContain(`<div role="presentation" class="checks-summary-part" data-summary-part="${part}"><button type="button" role="tab" id="checks-stage-${part}"`)
    expect(html).toContain('id="checks-stage-review" aria-selected="true" aria-controls="checks-findings-panel" tabindex="0"')
    expect(html).toContain('id="checks-stage-kicad" aria-selected="false" aria-controls="checks-findings-panel" tabindex="-1"')
    expect(html.match(/<button/g)).toHaveLength(3)
    expect(html).toContain('ERC 0')
    expect(html).toContain('4 design findings')
    expect(html).toContain('id="checks-stage-package" aria-selected="false" aria-controls="package-panel"')
    expect(html).toContain('>2 blockers<')
    expect(html).not.toContain('review only')
    expect(html).toContain('1 open')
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
    expect(summaryHtml({ review: { status: 'error', review: null, retry: () => {}, chosen: null, choose: () => {} } })).toContain('>Unknown<')
  })
})

describe('ReviewSummary stage choice', () => {
  let page: ReturnType<typeof createTestPage>
  let root: Root
  beforeEach(() => {
    page = createTestPage()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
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
    expect(getElementById).toHaveBeenCalledWith('checks-stage-review')
    expect(focus).toHaveBeenCalledTimes(1)
    expect(preventDefault).toHaveBeenCalledTimes(1)
    expect(onSelectStage).toHaveBeenLastCalledWith('review')
    expect(onSelectStage).toHaveBeenCalledTimes(2)
  })
})

describe('ReviewPanel header', () => {
  it('counts the open items and makes the review prompt the one primary button', () => {
    const html = panelHtml(ready(review([pinReview])), { onRun: () => {} })
    expect(html).toContain('Open items <span class="badge" data-status="warning" data-variant="count">1</span>')
    expect(html).toContain('data-variant="primary" type="button" data-copy="review-prompt">Copy review prompt')
    expect(html.match(/data-variant="primary"/g)).toHaveLength(1)
    expect(html).toContain('data-copy="handoff">Copy Markdown')
    expect(html).toContain('>Run checks<')
    expect(html).not.toContain('id="checks-read-only"')
  })

  it('has no primary button when nothing is open and no Run checks without a handler', () => {
    const html = panelHtml(ready(review([])))
    expect(html).not.toContain('data-variant="primary"')
    expect(html).not.toContain('Run checks')
  })

  it('disables Run checks while busy or running and explains it to viewers', () => {
    const run = { onRun: () => {} }
    expect(panelHtml(ready(review([])), { ...run, busy: true })).toMatch(/disabled="">Run checks</)
    expect(panelHtml(ready(review([])), { ...run, running: true })).toMatch(/disabled="">Running…</)
    const viewer = panelHtml(ready(review([])), { ...run, readOnly: true })
    expect(viewer).toMatch(/disabled="" aria-describedby="checks-read-only">Run checks</)
    expect(viewer).toContain('Viewers cannot run checks.')
  })
})

describe('ReviewPanel states', () => {
  it('shows the loading state', () => {
    expect(panelHtml({ status: 'loading', review: null, retry: () => {}, chosen: null, choose: () => {} })).toContain('id="checks-review-loading"')
  })

  it('shows the error state with retry and a link to the findings', () => {
    const html = panelHtml({ status: 'error', review: null, retry: () => {}, chosen: null, choose: () => {} })
    expect(html).toContain('id="checks-review-error"')
    expect(html).toContain("Couldn&#x27;t load the review")
    expect(html).toContain('The findings are still available.')
    expect(html).toContain('>Retry<')
    expect(html).toContain('>Show findings<')
  })

  it('shows the empty state when the revision has no items', () => {
    expect(panelHtml(ready(review([])))).toContain('id="checks-review-empty"')
  })

  it('says nothing is open when every item is resolved', () => {
    const html = panelHtml(ready(review([item({ id: 'done', label: 'Done item', state: 'resolved', why: null, resolution: { revision: 'rev12345678901', same_text: true, changes: noChanges } })])))
    expect(html).toContain('Nothing open. Independent engineering review is still required.')
    expect(html).toContain('data-review-state="resolved"')
    expect(html).toContain('data-review-group="resolved"')
  })

  it('drops the list after a failed reload and offers Retry', () => {
    const html = panelHtml({ status: 'error', review: null, retry: () => {}, chosen: null, choose: () => {} })
    expect(html).toContain('id="checks-review-error"')
    expect(html).toContain('>Retry<')
    expect(html).not.toContain('id="checks-review-list"')
  })

  it('shows the chosen item, and the first open one when nothing is chosen', () => {
    const second = item({ id: 'second-item', label: 'Second item', disposition: { needs: 'review', responsible: 'Matt', action: 'Check the second item.' } })
    const chosen = panelHtml({ status: 'ready', review: review([pinReview, second]), retry: () => {}, chosen: 'second-item', choose: () => {} })
    expect(chosen).toContain('id="checks-review-detail-title" class="review-detail-title">Second item')
    const fallback = panelHtml({ status: 'ready', review: review([pinReview, second]), retry: () => {}, chosen: 'gone', choose: () => {} })
    expect(fallback).toContain('class="review-detail-title">Pin types and package mappings')
  })

  it('offers the item prompt without an empty disposition, reason or record', () => {
    const detail = detailOf(panelHtml(ready(review([item({ id: 'undecided', label: 'Undecided' })]))))
    expect(detail).toContain('Copy item prompt')
    expect(detail.match(/data-review-section="/g)).toHaveLength(1)
    expect(detail).toContain('data-review-section="next-step"')
  })
})

describe('ReviewPanel evidence notes', () => {
  it('shows limits and an incomplete history only when there are any', () => {
    const plain = panelHtml(ready(review([item({ id: 'plain', limits: { max_voltage_v: null, max_current_a: null } })])))
    expect(plain).not.toContain('data-review-limits')
    expect(plain).not.toContain('data-review-history')
    const noted = panelHtml(ready(review([item({ id: 'noted', limits: { max_voltage_v: 48, max_current_a: null }, history_complete: false })])))
    expect(noted).toContain('Evidence must stay within 48 V.')
    expect(noted).toContain('Part of the history could not be read.')
  })
})

describe('ReviewPanel next step', () => {
  const software = item({ id: 'boot', disposition: { needs: 'software', responsible: 'Agent', action: 'Fix the boot code' } })

  it('opens the firmware part of Lab only for software work', () => {
    const onOpenLab = () => {}
    expect(panelHtml(ready(review([software])), { onOpenLab })).toContain('Open Firmware Lab →')
    expect(panelHtml(ready(review([software])))).not.toContain('Open Firmware Lab')
    expect(panelHtml(ready(review([pinReview])), { onOpenLab })).not.toContain('Open Firmware Lab')
  })

  it('marks an open item that blocks the package, and never a resolved one', () => {
    const releaseBlockingIds = new Set(['boot'])
    expect(panelHtml(ready(review([software])), { releaseBlockingIds })).toContain('>Blocks package<')
    expect(panelHtml(ready(review([{ ...software, state: 'resolved' }])), { releaseBlockingIds })).not.toContain('Blocks package')
  })

  it('offers no next step for a resolved item', () => {
    expect(panelHtml(ready(review([{ ...software, state: 'resolved' }])))).not.toContain('data-review-section="next-step"')
  })
})

describe('ReviewPanel hooks', () => {
  const html = panelHtml(ready(review([pinReview])))

  it('renders the list, the groups, the item and the detail', () => {
    expect(html).toContain('id="checks-review-list"')
    expect(html).toContain('data-review-group="review"')
    expect(html).toContain('data-review-item="pin-review" data-review-state="open" data-review-why="reopened"')
    expect(html).toContain('id="checks-review-detail"')
    expect(html).toContain('role="region" tabindex="0"')
    expect(html).toContain('aria-labelledby="checks-review-detail-title"')
    expect(html).toContain('id="checks-review-detail-title"')
    expect(html).toContain('data-review-list-toggle')
    expect(html).toContain('aria-expanded="true"')
    expect(html).toContain('>Items (1)<')
  })

  it('names the reference links and sets the record as a link when https', () => {
    expect(html).toContain('aria-label="Show U7 on PCB"')
    expect(html).toContain('>Show U7 on PCB ↗<')
    expect(html).toContain('href="https://example.com/datasheet" target="_blank" rel="noopener noreferrer"')
  })

  it('gives a removed part no link', () => {
    expect(html).toContain('<span class="mono">R9</span>')
    expect(html).not.toContain('aria-label="Show R9 on PCB"')
  })

  it('gives a finding of a removed part no link either', () => {
    const removedFinding = item({ id: 'gone', label: 'Gone', findings: [{ severity: 'warning', code: 'open_decision', message: 'R9 is open', ref: 'R9', accepted: false }],
      resolution: { revision: 'rev12345678901', same_text: true, changes: { ...noChanges, removed: ['R9'] } } })
    const page = panelHtml(ready(review([removedFinding])))
    expect(page).toContain('<span class="mono">R9</span>')
    expect(page).not.toContain('aria-label="Show R9 on PCB"')
  })

  it('gives the assigned action, why it reopened and what closes it', () => {
    expect(html).toContain('Add U7 to the pin table and check J3 pad order.')
    expect(html).toContain('<dt>Responsible</dt><dd>Agent, then Matt</dd>')
    expect(html).toContain('Last resolved in revision ')
    expect(html).toContain('with the same text and source.')
    expect(html).toContain('Added')
    expect(html).toContain('Also')
    expect(html).toContain('Routing')
    expect(html).toContain('Closes with a sourced record')
  })

  it('shows the tag and the findings of the item', () => {
    expect(html).toContain('data-variant="tag">Reopened</span>')
    expect(html).toContain('unlisted_pads')
    expect(html).toContain('U7 has pads without a pin type')
  })
})

describe('ReviewPanel records', () => {
  it('shows a long record once and does not repeat its finding', () => {
    const text = 'Measure the supply under the motor load. '.repeat(52).trim()
    expect(text.length).toBeGreaterThan(2000)
    const long = item({ id: 'power', label: 'Power', findings: [{ severity: 'warning', code: 'open_decision', message: text, accepted: false }], record: { category: 'measurement', text, source: null } })
    const html = panelHtml(ready(review([long])))
    expect(html.split(text).length - 1).toBe(1)
    expect(html).toContain('The record below is open.')
  })

  it('renders a finding item with its code as the heading and never shows the id prefix', () => {
    const check = item({ id: 'finding:courtyard_overhang', label: 'courtyard_overhang', findings: [{ severity: 'warning', code: 'courtyard_overhang', message: 'C2 overhangs the edge', ref: 'C2', accepted: false }] })
    const html = panelHtml(ready(review([check])))
    const detail = detailOf(html)
    expect(detail).toContain('id="checks-review-detail-title" class="review-detail-title mono"')
    expect(detail).not.toContain('finding:')
    expect(detail).toContain('Closes with a design fix')
    expect(detail).not.toContain('data-review-section="record"')
  })

  it('shows a resolved item with its state and without the group heading again', () => {
    const done = item({ id: 'done', label: 'Done item', state: 'resolved', why: null, resolution: { revision: 'rev12345678901', same_text: true, changes: noChanges } })
    const html = panelHtml(ready(review([done])))
    const area = detailOf(html)
    expect(area).toContain('data-status="pass">Resolved</span>')
    expect(area).not.toContain('<span>Resolved</span>')
  })

  it('shows the open state as a dot badge and the group heading as h3', () => {
    const html = panelHtml(ready(review([pinReview])))
    expect(html).toContain('data-status="warning">Open</span>')
    expect(html).toContain('<h3 id="checks-review-group-review"')
  })

  it('escapes what the server sends', () => {
    const hostile = item({ id: 'html', label: 'Hostile', record: { category: 'decision', text: '<img src=x onerror=alert(1)>', source: 'javascript:alert(1)' } })
    const html = panelHtml(ready(review([hostile])))
    expect(html).toContain('&lt;img src=x onerror=alert(1)&gt;')
    expect(html).not.toContain('<img')
    expect(html).not.toContain('href="javascript')
  })

  it('leaves out the Record section when there is no record', () => {
    const missing = item({ id: 'pcbway-stackup', label: 'Stackup', why: 'missing' })
    const html = panelHtml(ready(review([missing])))
    expect(html).toContain('>No record<')
    expect(html).not.toContain('data-review-section="record"')
    expect(html).not.toContain('None yet')
  })

  it('keeps two identical findings as two rows', () => {
    const twin = { severity: 'warning' as const, code: 'generic_symbols', message: 'Generated pins are passive', ref: 'U7', accepted: false }
    const html = panelHtml(ready(review([item({ id: 'pin-review', label: 'Pins', findings: [twin, twin] })])))
    expect(html.split('>generic_symbols<').length - 1).toBe(2)
  })
})

describe('ReviewPanel parameter ranges', () => {
  const range = { severity: 'warning' as const, code: 'PARAMETER_RANGE', message: 'Q1 Vce 30 V is above the published 20 V', accepted: false, ref: 'Q1' }

  it('shows the out-of-range overrides of the selected item once, in their own section', () => {
    const html = panelHtml(ready(review([item({ id: 'power', findings: [range] })])))
    expect(detailOf(html)).toContain('data-review-section="parameter-ranges"')
    expect(html.split(range.message).length - 1).toBe(1)
  })

  it('leaves an item without out-of-range overrides unchanged', () => {
    const html = panelHtml(ready(review([item({ id: 'power', findings: [{ ...range, code: 'GENERIC' }] })])))
    expect(detailOf(html)).not.toContain('parameter-ranges')
  })
})
