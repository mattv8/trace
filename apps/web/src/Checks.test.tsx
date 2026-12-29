import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { Checks, summarizeRules } from './Checks'
import { Inspector } from './EditorShell'
import { formatMm } from './routedPathUi'
import type { Finding, RoutedPathResult } from './types'
import type { PackageView } from './package'
import type { EngineeringReviewState } from './useEngineeringReview'

const group = (code: string, severity: Finding['severity'], count = 1, message = code) => ({
  finding: { code, severity, message },
  count,
})

const noReview: EngineeringReviewState = { status: 'loading', review: null, retry: () => {}, chosen: null, choose: () => {} }
const idlePackage: PackageView = { state: 'idle', summary: 'Not run', jobId: '', steps: [], blockers: [], submissionFiles: [], reviewFiles: [] }
const handlers = { busy: false, running: false, onRun: () => {}, onPackage: () => {}, onSelect: () => {}, onShowRoute: () => {} }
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
  <Checks {...handlers} groups={groups} revision={revision} pkg={null} review={noReview} initialMode="findings" />)

it('formats millimetres to two decimal places without trailing zeroes', () => {
  expect([12.3456789, 37.300000000000004, 10].map(formatMm)).toEqual(['12.35', '37.3', '10'])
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
  it('keeps the findings hooks, the toolbar and the notes in Findings mode', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[group('open_decision', 'warning', 2)]} notes={['A note']} pkg={idlePackage} review={noReview} initialMode="findings" />)
    for (const id of ['checks-panel', 'checks-toolbar', 'checks-filters', 'checks-count', 'checks-findings-panel', 'checks-rules', 'finding-table', 'finding-list']) {
      expect(html).toContain(`id="${id}"`)
    }
    expect(html).toContain('id="checks-title" class="page-title sr-only"')
    expect(html).toContain('tabindex="-1">Checks</h2>')
    expect(html).toContain('id="checks-master-detail"')
    expect(html).toContain('>Reports</th>')
    expect(html).toContain('Design and job findings for this revision. Identical findings share a row.')
    expect(html).toContain('class="finding" data-finding-code="open_decision" data-severity="warning"')
    expect(html).toContain('<details id="design-notes" class="details-panel">')
    expect(html).toContain('<summary>Board notes <span')
    expect(html).not.toContain('Design notes')
  })

  it('opens on the review and keeps the findings table out of that mode', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[group('open_decision', 'warning', 2)]} pkg={idlePackage} review={noReview} />)
    expect(html).toContain('id="checks-summary"')
    expect(html).toContain('data-checks-mode="review" aria-pressed="true"')
    expect(html).toContain('data-checks-mode="findings" aria-pressed="false"')
    expect(html).toContain('id="checks-review-loading"')
    expect(html).not.toContain('id="finding-table"')
    expect(html).not.toContain('id="checks-filters"')
    expect(html).not.toContain('id="checks-handoff"')
  })

  it('shows the findings count on the Findings switch and keeps the package link', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[group('a', 'info'), group('b', 'error')]} pkg={idlePackage} review={noReview} />)
    expect(html).toContain('data-checks-mode="findings" aria-pressed="false">Findings <span>2</span>')
    expect(html).toContain('id="checks-package-status"')
    expect(html).toContain('>View package<')
  })

  it('explains where the board notes were saved', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} notes={['A note']} revision="53985e49847babcdef" pkg={null} review={noReview} initialMode="findings" />)
    expect(html).toContain('<p class="muted design-notes-intro">Facts about the board, saved with revision <span class="mono">53985e49847b</span>. They change only when the design changes.</p>')
    expect(html.indexOf('Facts about the board')).toBeLessThan(html.indexOf('<ul class="design-notes-list">'))
  })

  it('explains board notes without a revision', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} notes={['A note']} pkg={null} review={noReview} />)
    expect(html).toContain('<p class="muted design-notes-intro">Facts about the board, saved with each revision. They change only when the design changes.</p>')
    expect(html).not.toContain('saved with revision')
  })

  it('omits the reports column when no findings repeat', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[group('one', 'info')]} pkg={null} review={noReview} initialMode="findings" />)
    expect(html).not.toContain('>Reports</th>')
    expect(html).not.toContain('finding-reports')
  })

  it('keeps actions available without findings', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} pkg={null} review={noReview} initialMode="findings" />)
    expect(html).toContain('id="checks-toolbar"')
    expect(html).toContain('Run checks')
    expect(html).toContain('No findings to show')
  })

  it('offers the handoff copy and the folded handoff once the review is loaded', () => {
    const review: EngineeringReviewState = { status: 'ready', review: { revision: 'abc', kicad: { state: 'clean', erc: 0, drc: 0, parity: 0, problems: [], job_id: null, finished_at: null }, items: [], package: { state: 'not_run', output: null, firmware: null, steps: [], blockers: [], job_id: null, finished_at: null }, handoff: '# Handoff' }, retry: () => {}, chosen: null, choose: () => {} }
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} pkg={null} review={review} />)
    expect(html).toContain('data-copy="handoff"')
    expect(html).toContain('Copy handoff')
    expect(html).toContain('<span class="sr-only"> for this revision</span>')
    expect(html).toContain('aria-label="Checks view"')
    expect(html).toContain('<summary>Review handoff</summary>')
    expect(html).toContain('id="checks-handoff-text"')
  })
})

describe('Checks routed paths', () => {
  it('shows a route row immediately when initialized in Findings mode', () => {
    const html = renderRoutes([routedGroup(routed())])
    expect(html).toContain('data-checks-mode="findings" aria-pressed="true"')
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
    expect(html).toContain('abcdef123456')
    expect(html).toContain('Switch to it to show the route.')
    expect(html).not.toContain('data-route-action')
  })
  it('offers a revision switch and omits an unavailable revision', () => {
    const render = (route: RoutedPathResult) => renderToStaticMarkup(<Checks {...handlers} groups={[routedGroup(route)]} revision="other" pkg={null} review={noReview} initialMode="findings" onChooseRevision={() => {}} />)
    expect(render(routed())).toContain('Switch to abcdef123456')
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
