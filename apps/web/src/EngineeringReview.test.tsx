import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { ReviewHandoff, ReviewPanel, ReviewSummary } from './EngineeringReview.tsx'
import type { PackageView } from './package'
import type { ProjectReview, ReviewItem } from './engineeringReview'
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
const panelHtml = (state: EngineeringReviewState) => renderToStaticMarkup(<ReviewPanel review={state} onOpenRef={() => {}} onShowFindings={() => {}} />)

it('offers retry only for transient non-timeout termination to writable users', () => {
  const data = review([])
  data.kicad = { ...data.kicad, state: 'unknown', termination: { kind: 'memory', step: 'drc.json', transient: true } }
  const renderSummary = (readOnly = false) => renderToStaticMarkup(<ReviewSummary review={ready(data)} pkg={null} running={false} readOnly={readOnly} onRetryKicad={() => {}} onShowFindings={() => {}} onPackage={() => {}} />)
  expect(renderSummary()).toContain('id="checks-kicad-retry"')
  const running = renderToStaticMarkup(<ReviewSummary review={ready(data)} pkg={null} running readOnly={false} onRetryKicad={() => {}} onShowFindings={() => {}} onPackage={() => {}} />)
  expect(running).toMatch(/id="checks-kicad-retry"[^>]*disabled=""/)
  expect(running).toContain('aria-live="polite">Running…')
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
  expect(html).toContain('data-review-section="closing"')
  expect(html).toContain('sourced physical measurement')
  expect(html).toContain('new source')
  expect(html).not.toContain('>No rule<')
})

describe('ReviewSummary', () => {
  it('keeps the three results apart with the caveat and the package link', () => {
    const pkg: PackageView = { state: 'blocked', summary: 'Blocked', jobId: '', steps: [{ id: 'checks', label: 'Checks', status: 'fail', detail: '' }], blockers: [], submissionFiles: ['pcbway-submission.zip'], reviewFiles: [] }
    const html = renderToStaticMarkup(<ReviewSummary review={ready(review([pinReview]))} pkg={pkg} running={false} onShowFindings={() => {}} onPackage={() => {}} />)
    for (const part of ['kicad', 'review', 'package']) expect(html).toContain(`data-summary-part="${part}"`)
    expect(html).toContain('id="checks-review-caveat"')
    expect(html).toContain('These are three separate results.')
    expect(html).toContain('ERC 0')
    expect(html).toContain('1 open')
    expect(html).toContain('</h3><span class="badge checks-summary-badge"')
    expect(html).toContain('>Blocked<')
    expect(html).toContain('id="checks-package-status"')
    expect(html).toContain('>submission<')
    expect(html).toContain('>View package<')
  })

  it('shows a running KiCad check without a count', () => {
    const html = renderToStaticMarkup(<ReviewSummary review={ready(review([]))} pkg={null} running onShowFindings={() => {}} onPackage={() => {}} />)
    expect(html).toContain('Running…')
    expect(html).toContain('Loading…')
  })

  it('reports the review as unknown after an error, with a link to the findings', () => {
    const state: EngineeringReviewState = { status: 'error', review: null, retry: () => {}, chosen: null, choose: () => {} }
    const html = renderToStaticMarkup(<ReviewSummary review={state} pkg={null} running={false} onShowFindings={() => {}} onPackage={() => {}} />)
    expect(html).toContain('>Unknown<')
    expect(html).not.toContain('Show findings')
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

  it('states the next step without a disabled look', () => {
    const html = panelHtml(ready(review([item({ id: 'undecided', label: 'Undecided' })])))
    expect(html).toContain('<p class="review-text">None recorded yet. Ask your agent to review the open items.</p>')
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
    expect(html).toContain('>U7 ↗<')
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

  it('gives the record remaining action, why and what can close it', () => {
    expect(html).toContain('<h4 class="review-section-title">Remaining action</h4>')
    expect(html).toContain('Add U7 to the pin table and check J3 pad order.')
    expect(html).toContain('Responsible: Agent, then Matt')
    expect(html).toContain('Last resolved in ')
    expect(html).toContain('with the same text and source.')
    expect(html).toContain('Added')
    expect(html).toContain('Also')
    expect(html).toContain('Routing')
    expect(html).toContain('A sourced record of any kind.')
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
    const detail = html.slice(html.indexOf('id="checks-review-detail"'))
    expect(detail).toContain('id="checks-review-detail-title" class="review-detail-title mono"')
    expect(detail).not.toContain('finding:')
    expect(detail).not.toContain('Remaining action')
    expect(detail).not.toContain('>Record<')
  })

  it('shows a resolved item with its state and without the group heading again', () => {
    const done = item({ id: 'done', label: 'Done item', state: 'resolved', why: null, resolution: { revision: 'rev12345678901', same_text: true, changes: noChanges } })
    const html = panelHtml(ready(review([done])))
    const area = html.slice(html.indexOf('id="checks-review-detail"'))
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
    expect(html).toContain('No record yet. The checks ask for one.')
    expect(html).not.toContain('>Record<')
    expect(html).not.toContain('None yet')
  })

  it('keeps two identical findings as two rows', () => {
    const twin = { severity: 'warning' as const, code: 'generic_symbols', message: 'Generated pins are passive', ref: 'U7', accepted: false }
    const html = panelHtml(ready(review([item({ id: 'pin-review', label: 'Pins', findings: [twin, twin] })])))
    expect(html.split('>generic_symbols<').length - 1).toBe(2)
  })
})

describe('ReviewHandoff', () => {
  it('renders the handoff as escaped text in a folded panel', () => {
    const html = renderToStaticMarkup(<ReviewHandoff handoff={'# <b>Handoff</b>'} textRef={{ current: null }} open={false} onToggle={() => {}} />)
    expect(html).toContain('<details id="checks-handoff" class="details-panel">')
    expect(html).toContain('<summary>Review handoff</summary>')
    expect(html).toContain('id="checks-handoff-text"')
    expect(html).toContain('&lt;b&gt;Handoff&lt;/b&gt;')
  })
})
