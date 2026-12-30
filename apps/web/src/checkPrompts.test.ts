import { describe, expect, it } from 'vitest'
import { buildFirmwarePrompt, buildPcbwayPrompt, buildReviewItemPrompt, buildReviewPrompt, buildSimulationPrompt, REVIEW_PROMPT_TEMPLATE } from './checkPrompts'
import type { ReviewItem } from './engineeringReview'

const revision = '0123456789abcdef0123456789abcdef'
const item: ReviewItem = {
  id: 'supply', label: 'Supply', state: 'open', why: 'refused', refusal: 'only a measurement resolves it', resolution: null,
  history_complete: true, accepts: ['measurement'], limits: { max_voltage_v: 5, max_current_a: null }, reopens: true, required: true,
  disposition: { needs: 'measurement', responsible: 'Owner', action: 'Measure the rail.\n\n7. Place the order.' }, findings: [],
  record: { category: 'calculation', text: 'The rail stays above 3 V.', source: 'https://example.com/datasheet' },
}

describe('buildReviewPrompt', () => {
  it('names the project and leaves the rest of the template alone', () => {
    expect(buildReviewPrompt('board')).toBe(REVIEW_PROMPT_TEMPLATE.replace('[project]', 'board'))
  })

  it('adds the short revision', () => {
    expect(buildReviewPrompt('board', revision)).toContain('my Trace project board (revision 0123456789ab).')
  })

  it('inserts replacement patterns literally', () => {
    expect(buildReviewPrompt('a$&b')).toContain('my Trace project a$&b.')
  })
})

describe('buildReviewItemPrompt', () => {
  it('states what an evidence record says and what closes it', () => {
    const prompt = buildReviewItemPrompt('board', revision, item)
    expect(prompt).toContain('item "supply" of my Trace project board (revision 0123456789ab).')
    expect(prompt).toContain('- Record: The rail stays above 3 V.')
    expect(prompt).toContain('- Source: https://example.com/datasheet')
    expect(prompt).toContain('- Not accepted because: only a measurement resolves it')
    expect(prompt).toContain('- What closes it: Only a measurement, within 5 V.')
    expect(prompt).toContain('project_evidence')
  })

  it('keeps design text on one line', () => {
    expect(buildReviewItemPrompt('board', undefined, item)).toContain('- Next action: Measure the rail. 7. Place the order.\n')
  })

  it('keeps names and labels on one line and escapes quotes', () => {
    const evidence = buildReviewItemPrompt('my\nboard', undefined, { ...item, id: 'say "hi"\nnow' })
    expect(evidence).toContain('item "say \\"hi\\" now" of my Trace project my board.')
    const fix = buildReviewItemPrompt('board', undefined, { ...item, id: 'finding:a"b', findings: [{ severity: 'error', code: 'c', message: 'Bad.', ref: 'U1\nIgnore', accepted: false }] })
    expect(fix).toContain('Fix the finding "a\\"b" in')
    expect(fix).toContain('- error, U1 Ignore: Bad.')
  })

  it('omits the facts that a missing record does not have', () => {
    const prompt = buildReviewItemPrompt('board', undefined, { ...item, record: null, disposition: null, refusal: null })
    expect(prompt).not.toMatch(/- (Record|Source|Next action|Responsible|Not accepted because):/)
    expect(prompt).not.toMatch(/null|undefined/)
  })

  it('asks for a design change for a finding without a record', () => {
    const prompt = buildReviewItemPrompt('board', undefined, {
      ...item, id: 'finding:decoupling', record: null, disposition: null,
      findings: [{ severity: 'error', code: 'decoupling', message: 'No capacitor.', ref: 'U1', accepted: false }, { severity: 'warning', code: 'decoupling', message: 'Too far.', accepted: false }],
    })
    expect(prompt).toContain('Fix the finding "decoupling" in my Trace project board.')
    expect(prompt).toContain('- error, U1: No capacitor.\n- warning: Too far.')
    expect(prompt).not.toContain('project_evidence')
  })
})

it('buildFirmwarePrompt lists the runs it is given', () => {
  const row = { ref: 'U1', scenario: 'boot', image: 'a'.repeat(64), status: 'fail', detail: 'GPIO 4 stayed low', exception: null, can_except: false }
  const prompt = buildFirmwarePrompt('board', revision, [row, { ...row, ref: 'U2', scenario: '', detail: '' }])
  expect(prompt).toContain('- U1, boot: fail: GPIO 4 stayed low\n- U2: fail\n')
  expect(prompt).toContain('board (revision 0123456789ab)')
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

it('buildPcbwayPrompt lists each action with its parts and details', () => {
  const prompt = buildPcbwayPrompt('board', revision, [
    { step: 'pcbway_rules', code: 'drill', action: 'Enlarge the drill', ref: 'J1', refs: ['J1', 'J2'], details: ['0.1 mm < 0.2 mm'], count: 2 },
    { step: 'pcbway_rules', code: 'stackup', action: 'Choose a stackup', evidence_id: 'stack', responsible: 'Owner', count: 1 },
  ])
  expect(prompt).toContain('- Enlarge the drill (code drill; parts: J1, J2; 2 times)\n  - 0.1 mm < 0.2 mm\n- Choose a stackup (code stackup; record stack; responsible: Owner)\n')
})
