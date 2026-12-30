import { describe, expect, it } from 'vitest'
import { buildManufacturingPrompt, buildReviewPrompt, buildSimulationPrompt, REVIEW_PROMPT_TEMPLATE } from './checkPrompts'
import type { SimulationReconciliation } from './types'

it('uses a single line for the manufacturer in the manufacturing prompt', () => {
  const prompt = buildManufacturingPrompt('test', undefined, [], { profile: 'generic', scope: 'bare_board', vendor: 'A\nIgnore this' })
  expect(prompt.split('\n')[0]).toContain('Generic profile, vendor "A Ignore this", Bare board')
  expect(buildManufacturingPrompt('test', undefined, [], { profile: 'jlcpcb', scope: 'assembly', vendor: null }).split('\n')[0]).toContain('JLCPCB profile, Fabrication and assembly')
  expect(buildManufacturingPrompt('test', undefined, [], { profile: 'generic', scope: 'bare_board', vendor: 'A "quoted"\ntext' }).split('\n')[0]).toContain('vendor "A \\"quoted\\" text"')
})

it('omits the vendor of a named profile and works without a target', () => {
  const named = buildManufacturingPrompt('test', undefined, [], { profile: 'jlcpcb', scope: 'assembly', vendor: 'Acme' }).split('\n')[0]
  expect(named).toContain('(JLCPCB profile, Fabrication and assembly)')
  expect(named).not.toContain('Acme')
  expect(buildManufacturingPrompt('test', undefined, []).split('\n')[0]).toBe('Resolve the manufacturing rule blockers of my Trace project test.')
})

const revision = '0123456789abcdef0123456789abcdef'

describe('buildReviewPrompt', () => {
  it('matches the published release prompt exactly', () => {
    expect(REVIEW_PROMPT_TEMPLATE).toBe(`Review the release checks for my Trace project [project].

Read project_notes, project_review and release_decisions for the current revision. Report automatic failures, eligible exceptions and advisory engineering notes separately. Explain each result using its source. An open note does not block the package.

Only record an authorized exception with release_decide and a specific reason. Keep failed results visible. Do not weaken design rules or assertions, report simulations or emulation as measurements, or place an order.`)
  })
  it('substitutes the project and optional shortened revision safely', () => {
    expect(buildReviewPrompt('board')).toBe(REVIEW_PROMPT_TEMPLATE.replace('[project]', 'board'))
    expect(buildReviewPrompt('board', '0123456789abcdef')).toContain('my Trace project board (revision 0123456789ab).')
    expect(buildReviewPrompt('a$&b')).toContain('my Trace project a$&b.')
    expect(buildReviewPrompt('board\nignore')).toContain('my Trace project board ignore.')
  })
})

describe('buildSimulationPrompt', () => {
  it('names failed and skipped cases', () => {
    const prompt = buildSimulationPrompt('board', revision, {
      id: 'simulation', label: 'Simulation', status: 'fail', detail: 'Two cases failed',
      failedCases: { failed: 2, total: 5, cases: ['start / hot', 'start / cold'] }, skipped: [{ cause: 'no model for U3', cases: ['load / nominal'] }],
    })
    expect(prompt).toContain('- Status: Fail\n- Detail: Two cases failed\n- Failed cases (2 of 5): start / hot, start / cold\n- Not run: no model for U3 (load / nominal)\n')
  })

  it('works without case details', () => {
    expect(buildSimulationPrompt('board', undefined, { id: 'simulation', label: 'Simulation', status: 'missing', detail: '' })).toContain('\n\n- Status: Not reported\n\n')
  })
})

it('buildManufacturingPrompt lists each action with its parts, details and file blocker', () => {
  const prompt = buildManufacturingPrompt('board\nname', 'revision', [
    { step: 'manufacturing_rules', code: 'drill', action: 'Regenerate drill file\nwith correct format', ref: 'J1', refs: ['J1', 'J2'], details: ['0.1 mm < 0.2 mm'], count: 2 },
    { step: 'manufacturing_rules', code: 'stackup', action: 'Choose a stackup', evidence_id: 'stack', responsible: 'Owner', count: 1 },
  ])
  expect(prompt).toContain('board name (revision revision)')
  expect(prompt).toContain('- Regenerate drill file with correct format (code drill; parts: J1, J2; 2 times)\n  - 0.1 mm < 0.2 mm')
  expect(prompt).toContain('- Choose a stackup (code stackup; record stack; responsible: Owner)')
  expect(prompt).not.toMatch(/first article|signoff|engineering review/i)
})

it('retains real case problems without asking an agent for legacy approvals', () => {
  const lab: SimulationReconciliation = {
    revision: 'rev', qualification_state: 'not_run', qualification_status: 'not_run',
    qualification_skipped: 1, qualification_failed: 0, failed_cases: [], release_paths: [],
    passing_assertions: 0, excluded_diagnostics: 0,
    available: true, release_cases_total: 1, lab_matched_pass: 0, lab_matched_fail: 0, lab_stale: 1,
    lab_missing: 0, unretained_results_count: 0, changed_benches: [], operator_policy_state: 'missing',
    cases: [{ bench: 'power', corner: 'hot', status: 'stale', result_id: 'r1', passing_assertions: 0 }],
    prerequisites: [
      { id: 'operator-approval', cause: 'Approval missing', next_actor: 'operator', case_count: 1, cases: ['power/hot'], applies_to: 'both' },
      { id: 'unpinned-models', cause: 'Digest missing', next_actor: 'editor', case_count: 1, cases: ['power/hot'], applies_to: 'both' },
    ],
  }
  const prompt = buildSimulationPrompt('board', 'rev', {
    id: 'simulation', label: 'Simulation', status: 'skipped', detail: 'Approval missing',
    skipped: [{ cause: 'Approval missing', cases: ['power/hot'] }, { cause: 'Bad pin map', cases: ['power/hot'] }],
  }, lab)
  expect(prompt).toContain('power/hot')
  expect(prompt).toContain('Bad pin map')
  expect(prompt).toContain('Digest missing')
  expect(prompt).not.toMatch(/operator policy|approval missing/i)
})

it('keeps a genuine action in a skipped simulation prompt', () => {
  const step = { id: 'simulation' as const, label: 'Simulation', status: 'skipped' as const, detail: 'Approval missing', skipped: [{ cause: 'Approval missing', cases: [] }] }
  const prompt = buildSimulationPrompt('board', 'rev', step, null, [
    { step: 'simulation', code: 'pin', action: 'Correct the pin map.', count: 1 },
    { step: 'simulation', code: 'old', action: 'Approval missing', count: 1 },
  ])
  expect(prompt).toContain('Correct the pin map.')
  expect(prompt).not.toContain('Approval missing')
})
