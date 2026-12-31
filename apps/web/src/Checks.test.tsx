import type { ComponentProps } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { createApi } from './api'
import { Checks, summarizeRules } from './Checks'
import { Inspector } from './EditorShell'
import type { ProjectReview, ReviewItem } from './engineeringReview'
import { createTestPage, installTestPage } from './reactTestPage'
import { formatMm } from './routedPathUi'
import type { Finding, Project, RoutedPathResult } from './types'
import type { PackageView } from './package'
import type { EngineeringReviewState } from './useEngineeringReview'

const group = (code: string, severity: Finding['severity'], count = 1, message = code) => ({
  finding: { code, severity, message },
  count,
})

const noReview: EngineeringReviewState = { status: 'loading', review: null, retry: () => {} }
const idlePackage: PackageView = { state: 'idle', summary: 'Not run', jobId: '', steps: [], blockers: [], submissionFiles: [], reviewFiles: [] }
const handlers = { busy: false, running: false, onRun: () => {}, onSelect: () => {}, onShowRoute: () => {} }
const spacing = { status: 'depends', pairs: [{ pads: ['1', '2'], side: 'top', gap_mm: 0.21, exact: true, status: 'depends' }],
  choices: { process: null, outer_copper_oz: null, solder_mask_color: null }, minimum_mm: null, limits: [],
  compatible_colors: [], unmeasured_pads: [], source: 'https://example.com', verified_on: '2026-12-31' }
const spacingFinding: Finding = { code: 'pcbway_pad_spacing', severity: 'error', ref: 'IC1', message: 'Pads are 0.21 mm apart. Remaining detail.', pad_spacing: spacing }
const project = { name: 'board', revision: 'abc', history: ['abc'], jobs: [], findings: [], design: { components: [] } } as unknown as Project
const packageProps = {
  project, revision: 'abc', requestedRevision: 'abc', pkg: idlePackage,
  api: { firstArticle: () => new Promise(() => {}) } as unknown as ReturnType<typeof createApi>,
  firmware: { qualification: null, error: '', reload: () => {} },
}
const reviewItem = (id: string, overrides: Partial<ReviewItem> = {}): ReviewItem => ({
  id, label: id, state: 'open', why: 'not_resolved', refusal: null, resolution: null, history_complete: true, accepts: null,
  limits: null, reopens: false, required: false, disposition: null, findings: [], record: null, ...overrides,
})
const loadedReview = (items: ReviewItem[], state: ProjectReview['kicad']['state'] = 'clean'): EngineeringReviewState => ({
  ...noReview, status: 'ready', review: {
    revision: 'abc', items, handoff: '# Handoff',
    kicad: { state, erc: 0, drc: 0, parity: 0, problems: [], job_id: null, finished_at: null },
    package: { state: 'not_run', output: null, firmware: null, steps: [], blockers: [], job_id: null, finished_at: null },
  },
})
const selectedStage = (html: string) => html.match(/id="checks-stage-(\w+)" aria-selected="true"/)?.[1]
const geometry = { segments: [{ from_mm: [0, 0] as [number, number], to_mm: [5, 0] as [number, number], layer: 'F.Cu', width_mm: 0.2 }], vias: [], pads: [] }
const routed = (changes: Partial<RoutedPathResult> = {}): RoutedPathResult => ({
  rule_id: 'decouple', from_pad: 'U17.3', to_pad: 'C33.1', net: 'VDD', status: 'fail', reason: null,
  length_mm: 14.2, via_count: 3, layer_changes: 2, layers: ['F.Cu'], limits: { max_length_mm: 10, max_vias: 1 },
  geometry, return_path: { status: 'not_requested' }, revision: 'abcdef123456789', ...changes,
})
const routedGroup = (route: RoutedPathResult, message = 'Routed path too long') => ({
  finding: { severity: 'error' as const, code: 'routed_path', message, ref: 'U17', rule_id: route.rule_id, routed_path: route },
  count: 1,
})
const renderRoutes = (groups: ReturnType<typeof routedGroup>[], revision = 'abcdef123456789') => renderToStaticMarkup(
  <Checks {...handlers} groups={groups} revision={revision} pkg={null} review={noReview} initialRouteRule="decouple" />)

it('formats millimetres to two decimal places without trailing zeroes', () => {
  expect([12.3456789, 37.300000000000004, 10].map(formatMm)).toEqual(['12.35', '37.3', '10'])
})

it('shows the complete message when a pad-spacing payload is malformed', () => {
  const finding: Finding = { code: 'pcbway_pad_spacing', severity: 'error', message: 'First sentence. Remaining detail.', ref: 'IC1', pad_spacing: { status: 'below' } }
  const html = renderToStaticMarkup(<Checks {...handlers} groups={[{ finding, count: 1 }]} pkg={idlePackage} review={noReview} />)
  expect(html).toContain('First sentence. Remaining detail.')
  expect(html).not.toContain('data-pad-spacing=')
})

it('shortens a valid pad-spacing finding after its first sentence', () => {
  const html = renderToStaticMarkup(<Checks {...handlers} groups={[{ finding: spacingFinding, count: 1 }]} pkg={idlePackage} review={noReview} />)
  expect(html).toContain('Pads are 0.21 mm apart.')
  expect(html).not.toContain('Remaining detail.')
  expect(html).toContain('data-pad-spacing="IC1"')
})

it('shows distinct values for a route just over its length limit', () => {
  const html = renderRoutes([routedGroup(routed({ length_mm: 1.5004, limits: { max_length_mm: 1.5, max_vias: 1 } }))])
  expect(html).toContain('1.5004 mm routed, limit 1.5 mm')
  expect(html).toContain('data-route-summary="decouple"')
  expect(renderRoutes([routedGroup(routed({ length_mm: null }))])).not.toContain('null mm routed')
})

describe('summarizeRules', () => {
  it('orders by worst severity, unique count and code', () => {
    expect(summarizeRules([
      group('info', 'info', 9), group('warning', 'warning', 2),
      group('z-error', 'error', 3), group('a-error', 'error', 4),
      group('warning', 'warning', 5, 'another'), group('mixed', 'info'),
      group('mixed', 'error', 2, 'another'),
    ])).toEqual([
      { code: 'mixed', severity: 'error', uniqueCount: 2 },
      { code: 'a-error', severity: 'error', uniqueCount: 1 },
      { code: 'z-error', severity: 'error', uniqueCount: 1 },
      { code: 'warning', severity: 'warning', uniqueCount: 2 },
      { code: 'info', severity: 'info', uniqueCount: 1 },
    ])
  })
})

describe('Checks', () => {
  it('keeps the findings hooks and the notes in the KiCad stage', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[group('open_decision', 'error', 2)]} notes={['A note']} pkg={idlePackage} review={noReview} />)
    expect(selectedStage(html)).toBe('kicad')
    for (const id of ['checks-panel', 'checks-findings-header', 'checks-filters', 'checks-count', 'checks-findings-panel', 'checks-rules', 'finding-table', 'finding-list']) {
      expect(html).toContain(`id="${id}"`)
    }
    expect(html).toContain('id="checks-title" class="page-title sr-only"')
    expect(html).toContain('tabindex="-1">Checks</h2>')
    expect(html).toContain('id="checks-master-detail"')
    expect(html).toContain('>Reports</th>')
    expect(html).toContain('Design and job findings for this revision. Identical findings share a row.')
    expect(html).toContain('class="finding" data-finding-code="open_decision" data-severity="error"')
    expect(html).toContain('<details id="design-notes" class="details-panel">')
    expect(html).toContain('<summary>Board notes <span')
    expect(html).not.toContain('Design notes')
    expect(html).toMatch(/data-variant="secondary" type="button">Run checks</)
  })

  it('does not treat historical open review items as package blockers', () => {
    const review = loadedReview([
      reviewItem('power', { required: true }), reviewItem('optional'),
      reviewItem('scope', { required: true, disposition: { needs: 'built-board', responsible: 'Lee', action: 'Measure' } }),
    ])
    const html = renderToStaticMarkup(<Checks {...handlers} {...packageProps} groups={[group('open_decision', 'warning', 2)]} review={review} />)
    expect(selectedStage(html)).toBe('package')
    expect(html).not.toContain('checks-stage-review')
    expect(html).not.toContain('Blocks package')
    expect(html).toContain('Build manufacturing package')
  })

  it('shows the package beside the summary when nothing else is open', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} {...packageProps} groups={[]} review={loadedReview([])} />)
    expect(selectedStage(html)).toBe('package')
    expect(html).toContain('</section><section id="package-panel" class="panel" role="tabpanel" aria-labelledby="checks-stage-package"')
    expect(html).toContain('id="checks-package-status"')
    expect(html).not.toContain('id="checks-findings-panel"')
  })

  it('does not call KiCad checks clean above an error', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} {...packageProps} groups={[group('routed_path', 'error'), group('a', 'info')]} review={loadedReview([])} />)
    const tab = html.match(/id="checks-stage-kicad".*?<\/button>/)?.[0]
    expect(tab).toContain('data-status="fail">1 error<')
    expect(tab).toContain('2 design findings')
    expect(tab).not.toContain('Clean')
  })

  it('counts one blocker on the package tab for each card', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} {...packageProps} groups={[group('a', 'error'), group('b', 'error')]} review={loadedReview([reviewItem('power', { required: true }), reviewItem('optional')])} />)
    expect(html).toMatch(/id="checks-stage-package".*?>1 blocker</)
  })

  it.each([
    ['kicad', [group('a', 'error')], loadedReview([])],
    ['package', [], loadedReview([reviewItem('power')])],
    ['package', [], loadedReview([])],
  ])('nests no panel and keeps no former control in the %s stage', (stage, groups, review) => {
    const html = renderToStaticMarkup(<Checks {...handlers} {...packageProps} groups={groups} notes={['A note']} review={review} readOnly />)
    expect(selectedStage(html)).toBe(stage)
    for (const id of ['checks-mode', 'checks-toolbar', 'checks-review-caveat', 'checks-handoff']) expect(html).not.toContain(`id="${id}"`)
    expect(html.match(/class="panel[ "]/g)).toHaveLength(2)
    expect(panelDepth(html)).toBe(1)
    expect(html).toContain(`role="tabpanel" aria-labelledby="checks-stage-${stage}"`)
    const controls = html.match(/aria-selected="true" aria-controls="([^"]+)"/)?.[1]
    expect(html).toContain(`id="${controls}" class="panel`)
    expect(html.match(/id="checks-read-only"/g) ?? []).toHaveLength(stage === 'package' ? 0 : 1)
    expect(html).toContain('id="design-notes"')
  })

  it('explains where the board notes were saved', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} notes={['A note']} revision="53985e49847babcdef" pkg={null} review={noReview} />)
    expect(html).toContain('Facts about the board, saved with Unlisted revision.')
    expect(html).not.toContain('53985e49847b')
    expect(html.indexOf('Facts about the board')).toBeLessThan(html.indexOf('<ul class="design-notes-list">'))
  })

  it('explains board notes without a revision', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} notes={['A note']} pkg={null} review={noReview} />)
    expect(html).toContain('<p class="muted design-notes-intro">Facts about the board, saved with each revision. They change only when the design changes.</p>')
    expect(html).not.toContain('saved with revision')
  })

  it('omits the reports column when no findings repeat', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[group('one', 'error')]} pkg={null} review={noReview} />)
    expect(html).not.toContain('>Reports</th>')
    expect(html).not.toContain('finding-reports')
  })

  it('keeps actions available without findings', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} pkg={null} review={loadedReview([], 'unknown')} />)
    expect(html).toContain('id="checks-findings-header"')
    expect(html).not.toContain('id="checks-filters"')
    expect(html).toContain('Run checks')
    expect(html).toContain('No findings to show')
  })
})

/** The most panels that stand inside each other. */
function panelDepth(html: string): number {
  const open: boolean[] = []
  let deepest = 0
  for (const [tag, close, isPanel] of html.matchAll(/<(\/?)(?:div|section|details|nav)\b(?:[^>]*? class="(panel)[ "])?[^>]*>/g)) {
    if (close) open.pop()
    else if (tag) open.push(Boolean(isPanel))
    deepest = Math.max(deepest, open.filter(Boolean).length)
  }
  return deepest
}

describe('Checks stage choice', () => {
  let page: ReturnType<typeof createTestPage>
  let root: Root
  beforeEach(() => {
    page = installTestPage()
    root = createRoot(page.place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await page.someTasks(); vi.unstubAllGlobals() })
  const show = async (props: Partial<ComponentProps<typeof Checks>> = {}, key = 'r1') => {
    root.render(<Checks key={key} {...handlers} {...packageProps} groups={[]} review={noReview} {...props} />)
    await page.someTasks()
  }
  const tabs = () => page.place.all().filter(node => (node.handlers?.role as unknown) === 'tab')
  const stage = () => tabs().find(tab => tab.handlers['aria-selected'] as unknown)?.handlers.id as unknown
  const click = async (name: string) => { tabs().find(tab => (tab.handlers.id as unknown) === `checks-stage-${name}`)!.handlers.onClick(); await page.someTasks() }

  it('follows the loaded review until a tab is chosen', async () => {
    await show()
    expect(stage()).toBe('checks-stage-package')
    await show({ review: loadedReview([reviewItem('power')]) })
    expect(stage()).toBe('checks-stage-package')
    await click('kicad')
    await show({ review: loadedReview([]) })
    expect(stage()).toBe('checks-stage-kicad')
  })

  it('takes each stage request once, also after it mounts again', async () => {
    const review = loadedReview([reviewItem('power')])
    const stageRequest = { stage: 'package' as const }
    await show({ review, stageRequest })
    expect(stage()).toBe('checks-stage-package')
    await click('kicad')
    await show({ review, stageRequest })
    expect(stage()).toBe('checks-stage-kicad')
    await show({ review, stageRequest: { stage: 'package' } })
    expect(stage()).toBe('checks-stage-package')
    await show({ review, stageRequest }, 'r2')
    expect(stage()).toBe('checks-stage-package')
  })

  it('leads from a package blocker to its stage', async () => {
    await show({ groups: [group('bad', 'error')], review: loadedReview([]), stageRequest: { stage: 'package' } })
    page.press('View KiCad checks →')
    await page.someTasks()
    expect(stage()).toBe('checks-stage-kicad')
  })

  it('opens the package stage from a pad-spacing finding and engineering note', async () => {
    const review = loadedReview([reviewItem('pad-spacing-ic1', { findings: [{ ...spacingFinding, accepted: false }] })])
    await show({ groups: [{ finding: spacingFinding, count: 1 }], review })
    await click('kicad')
    const targetButtons = () => page.place.all().filter(node => (node.handlers?.['data-open-stage'] as unknown) === 'package')
    expect(targetButtons()).toHaveLength(2)
    targetButtons()[0].handlers.onClick()
    await page.someTasks()
    expect(stage()).toBe('checks-stage-package')
    await click('kicad')
    targetButtons()[1].handlers.onClick()
    await page.someTasks()
    expect(stage()).toBe('checks-stage-package')
  })
})

describe('Checks routed paths', () => {
  it('shows the row of a requested route at once, whatever the review says', () => {
    const route = routedGroup(routed())
    const html = renderToStaticMarkup(<Checks {...handlers} pkg={null} groups={[{ ...route, finding: { ...route.finding, severity: 'info' } }]} review={loadedReview([reviewItem('power')])} initialRouteRule="decouple" />)
    expect(selectedStage(html)).toBe('kicad')
    expect(html).toMatch(/<tr[^>]*data-finding-code="routed_path"[^>]*data-route-rule="decouple"/)
  })

  it('shows a failing route with its limits, a route action and no separator text', () => {
    const html = renderRoutes([routedGroup(routed())])
    expect(html).toContain('data-finding-code="routed_path"')
    expect(html).toContain('data-route-rule="decouple"')
    expect(html).toContain('14.2 mm routed, limit 10 mm')
    expect(html).toContain('3 vias, limit 1')
    expect(html).toContain('<span class="badge" data-status="fail">Fail</span>')
    expect(html).toContain('<span class="muted">Not in this rule.</span>')
    expect(html).toContain('data-route-action="show" aria-label="Show route U17.3 to C33.1 on Layout"')
    expect(html).toContain('Show route ↗')
    expect(html).toContain('class="meta-separator"')
    expect(html).not.toMatch(/[·•|]/)
  })

  it('reports an unmeasured route as not verified with its reason', () => {
    const html = renderRoutes([routedGroup(routed({ status: 'unknown', reason: 'split_plane', length_mm: null, via_count: null, limits: { max_length_mm: 10, max_vias: 1 }, geometry: null, return_path: { status: 'unknown', target: { plane: { net: 'GND', layer: 'In2.Cu' } }, reason: 'split_plane', message: 'The GND plane is split.' } }))])
    expect(html).toContain('<span class="badge" data-status="warning">Not verified</span> <span>the plane is split between the pads</span>')
    expect(html).toContain('The GND plane is split.')
    expect(html).not.toContain('routed, limit')
  })

  it('says when no routed copper joins the pads, without a route action', () => {
    const html = renderRoutes([routedGroup(routed({ status: 'unknown', reason: 'unrouted', length_mm: null, via_count: null, geometry: null }))])
    expect(html).toContain('No routed copper between these pads.')
    expect(html).not.toContain('data-route-action')
  })

  it('names the revision of a route found in another revision instead of offering it', () => {
    const html = renderRoutes([routedGroup(routed())], 'ffff00001111')
    expect(html).toContain('From Unlisted revision.')
    expect(html).not.toContain('abcdef123456')
    expect(html).toContain('Switch to it to show the route.')
    expect(html).not.toContain('data-route-action')
  })
  it('offers a revision switch and omits an unavailable revision', () => {
    const render = (route: RoutedPathResult) => renderToStaticMarkup(<Checks {...handlers} groups={[routedGroup(route)]} revision="other" pkg={null} review={noReview} onChooseRevision={() => {}} />)
    expect(render(routed())).toContain('Switch to Unlisted revision')
    const missing = render(routed({ revision: null }))
    expect(missing).toContain('Revision unavailable. Cannot show this route.')
    expect(missing).not.toContain('From revision')
  })

  it('keeps two routes with the same message as two rows', () => {
    const html = renderRoutes([routedGroup(routed()), routedGroup(routed({ rule_id: 'filter' }))])
    expect(html.match(/data-route-rule="/g)).toHaveLength(2)
    expect(html).toContain('data-route-rule="filter"')
  })
  it('shows the unknown supply reason in Inspector without an empty revision', () => {
    const route = routed({ status: 'unknown', reason: 'unrouted', revision: null, length_mm: null, via_count: null })
    const html = renderToStaticMarkup(<Inspector project={null} selected="" selectedNet="" nets={new Map()} comparisonRevision="" onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}} onCompare={() => {}} route={{ route, hiddenLayers: [], onShowLayer: () => {}, onClear: () => {}, onBack: () => {} }} />)
    expect(html).toContain('no routed copper joins these pads')
    expect(html).toContain('<span class="muted">Not in this rule.</span>')
    expect(html).not.toContain('<span class="mono"></span>')
  })

  it('names a return path to a plane and its plane span apart from the routed length', () => {
    const html = renderRoutes([routedGroup(routed({ return_path: { status: 'reported', target: { pad: 'U17.4' }, via_plane: { net: 'GND', layer: 'B.Cu' }, from_access_length_mm: 1.5, to_access_length_mm: 0.5, plane_span_mm: 4.6, via_count: 2, layer_changes: 2, layers: ['B.Cu'], geometry } }))])
    expect(html).toContain('Plane span 4.6 mm')
    expect(html).toContain('1.5 mm and 0.5 mm access')
    expect(html).toContain('U17.4')
  })
})
