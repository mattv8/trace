import { describe, expect, it } from 'vitest'
import { canDisclosePackageBuild, packageBlockers, packageExceptionCount, passedChecks, releaseBlockerCount, type PackageView } from './package'
import type { ProjectReview } from './engineeringReview'
import type { FirmwareQualification } from './firmwareLive'
import type { ReleaseDecisionsView } from './types'

const view: PackageView = { state: 'idle', summary: '', jobId: '', steps: [], blockers: [], submissionFiles: [], reviewFiles: [] }
const review = { kicad: { state: 'clean' }, items: Array.from({ length: 20 }, (_, i) => ({ id: `item-${i}`, state: 'open', required: true })) } as unknown as ProjectReview
const checks = { view, review, firmware: null, groupedFindings: [] }
const decisions: ReleaseDecisionsView = {
  revision: 'r', fingerprint: 'f', history: [],
  items: [{ id: 'firmware:boot', kind: 'firmware', title: 'Boot', detail: 'Failed', decision: null }],
}

describe('automatic release blockers', () => {
  it('does not count historical engineering items', () => {
    expect(canDisclosePackageBuild(checks)).toBe(true)
    expect(releaseBlockerCount(checks)).toBe(0)
  })

  it('counts unresolved decisions and permits a new build once decided', () => {
    const pending = { ...checks, decisions }
    expect(canDisclosePackageBuild(pending)).toBe(false)
    expect(packageBlockers(pending).groups).toEqual(['firmware'])
    expect(releaseBlockerCount(pending)).toBe(1)
    const decided: ReleaseDecisionsView = { ...decisions, items: [{ ...decisions.items[0], decision: { id: 'd', item_id: 'firmware:boot', kind: 'override', reason: 'Tested', author: { kind: 'person' }, created: '2026-01-01T00:00:00Z', revision: 'r' } }] }
    expect(canDisclosePackageBuild({ ...checks, decisions: decided })).toBe(true)
    expect(releaseBlockerCount({ ...checks, decisions: decided })).toBe(0)
  })

  it('keeps an actual KiCad error as a blocker', () => {
    const failed = { ...checks, groupedFindings: [{ finding: { severity: 'error' as const, code: 'bad', message: 'bad' }, count: 1 }] }
    expect(canDisclosePackageBuild(failed)).toBe(false)
    expect(releaseBlockerCount(failed)).toBe(1)
  })

  it('does not clear an uncovered firmware failure', () => {
    const firmware: FirmwareQualification = { status: 'blocked', rows: [{ ref: 'U1', scenario: 'boot', image: 'i', status: 'fail', detail: 'fail', exception: null, can_except: false }], blockers: [], fingerprint: 'f', can_review: false }
    expect(canDisclosePackageBuild({ ...checks, firmware, decisions: { ...decisions, items: [] } })).toBe(false)
    expect(packageBlockers({ ...checks, firmware, decisions: { ...decisions, items: [] } }).groups).toContain('firmware')
  })

  it('only clears the firmware row matching an override', () => {
    const first = { ref: 'U1', scenario: 'boot', image: 'a', status: 'fail', detail: 'Timeout', exception: null, can_except: false }
    const second = { ...first, image: 'b' }
    const firmware: FirmwareQualification = { status: 'blocked', rows: [first, second], blockers: [], fingerprint: 'f', can_review: false }
    const decision = { id: 'd', item_id: 'firmware:a', kind: 'override' as const, reason: 'Known', author: { kind: 'person' as const }, created: '2026-01-01T00:00:00Z', revision: 'r' }
    const accepted: ReleaseDecisionsView = { ...decisions, items: [{ id: 'firmware:a', kind: 'firmware', title: 'Changed label', detail: 'Changed description', ref: 'U1', scenario: 'boot', image: 'a', decision }] }
    expect(canDisclosePackageBuild({ ...checks, firmware, decisions: accepted })).toBe(false)
    expect(canDisclosePackageBuild({ ...checks, firmware: { ...firmware, rows: [first] }, decisions: accepted })).toBe(true)
    for (const row of [{ ...first, ref: 'U2' }, { ...first, scenario: 'reset' }, { ...first, image: 'b' }]) {
      expect(canDisclosePackageBuild({ ...checks, firmware: { ...firmware, rows: [row] }, decisions: accepted })).toBe(false)
    }
    expect(canDisclosePackageBuild({ ...checks, firmware: { ...firmware, rows: [first] }, decisions: { ...accepted, items: [{ ...accepted.items[0], decision: { ...decision, withdrawn: true } }] } })).toBe(false)
  })

  it('keeps the ready package count clear when its bypass was consumed', () => {
    const snapshot: ReleaseDecisionsView = { ...decisions, items: [{ id: 'simulation:x', kind: 'simulation', title: 'Warning', detail: '', decision: { id: 'd', item_id: 'simulation:x', kind: 'bypass', reason: 'Known', author: { kind: 'person' }, created: '', revision: 'r', job_id: 'job' } }] }
    const eligible = { ...view, state: 'eligible' as const, jobId: 'job', gateDecisions: snapshot, submissionFiles: ['manufacturing-submission.zip'] }
    const live = { ...snapshot, items: snapshot.items.map(item => ({ ...item, decision: null })) }
    expect(releaseBlockerCount({ ...checks, view: eligible, decisions: live })).toBe(0)
    expect(packageExceptionCount(eligible)).toBe(1)
    expect(canDisclosePackageBuild({ ...checks, view: eligible, decisions: live })).toBe(false)
  })

  it('describes simulation passes with recorded warning decisions', () => {
    const decision = { id: 'd', item_id: 'simulation:x', kind: 'risk' as const, reason: 'Known', author: { kind: 'person' as const }, created: '', revision: 'r' }
    const snapshot: ReleaseDecisionsView = { ...decisions, items: [{ id: 'simulation:x', kind: 'simulation', title: 'warning', detail: '', decision }] }
    const eligible = { ...view, state: 'eligible' as const, gateDecisions: snapshot, steps: [{ id: 'simulation' as const, label: 'Simulation', status: 'pass' as const, detail: '' }] }
    expect(passedChecks({ ...checks, view: eligible })).toContain('Simulation passed with accepted warnings')
  })

  it('never describes an overridden firmware failure as passed', () => {
    const gateDecisions = { ...decisions, items: [{ ...decisions.items[0], ref: 'U1', scenario: 'boot', image: 'a' }] }
    const eligible = { ...view, state: 'eligible' as const, gateDecisions, steps: [{ id: 'firmware' as const, label: 'Firmware', status: 'pass' as const, detail: '' }] }
    expect(passedChecks({ ...checks, view: eligible, firmware: null })).not.toContain('Firmware runs passed, emulated')
  })

  it('does not treat legacy approval-only skipped simulation as a current failure', () => {
    const legacy = { ...view, state: 'blocked' as const, automaticGate: false, steps: [{ id: 'simulation' as const, label: 'Simulation', status: 'skipped' as const, detail: 'Approval missing', skipped: [{ cause: 'Approval missing', cases: ['x'] }] }], blockers: [{ code: 'simulation', message: 'simulation: Approval missing', step: 'simulation' }] }
    expect(packageBlockers({ ...checks, view: legacy }).groups).toEqual([])
    expect(releaseBlockerCount({ ...checks, view: legacy })).toBe(0)
    const withHardFailure = { ...legacy, steps: [{ ...legacy.steps[0], failedCases: { failed: 1, total: 1, cases: ['x'] } }] }
    expect(packageBlockers({ ...checks, view: withHardFailure }).groups).toContain('simulation')
  })

  it('does not count legacy engineering or characterization prerequisites and their skipped-case summaries twice', () => {
    const causes = [
      'Packaged models without an independent characterization: D11 smaj33a, U6 tlv803ea29.',
      'The engineering review is missing or names no source. Record it as the evidence engineering-review.',
      'No operator approval file is configured, so no simulation counts for manufacturing yet.',
    ]
    const legacy: PackageView = {
      ...view, state: 'blocked', automaticGate: false,
      steps: [{ id: 'simulation', label: 'Simulation', status: 'skipped', detail: '', skipped: causes.map(cause => ({ cause, cases: ['handoff/nominal'] })) }],
      blockers: [
        { code: 'release_coverage', message: 'Release coverage changed: handoff.', step: 'simulation' },
        ...[...causes, 'qualification did not run', 'not passed or original blockers present', 'open or skipped cases present']
          .map(message => ({ code: 'simulation', step: 'simulation', message: `simulation: ${message}` })),
      ],
    }
    expect(releaseBlockerCount({ ...checks, view: legacy })).toBe(0)
    legacy.blockers.push({ code: 'simulation', step: 'simulation', message: 'simulation: invalid binding' })
    expect(releaseBlockerCount({ ...checks, view: legacy })).toBe(1)
  })

  it('counts each undecided item once rather than each kind', () => {
    const pending: ReleaseDecisionsView = { ...decisions, items: [
      { id: 's1', kind: 'simulation', title: 'one', detail: '', decision: null },
      { id: 's2', kind: 'simulation', title: 'two', detail: '', decision: null },
      { id: 'f1', kind: 'firmware', title: 'three', detail: '', decision: null },
    ] }
    expect(releaseBlockerCount({ ...checks, decisions: pending })).toBe(3)
    expect(releaseBlockerCount({ ...checks, decisions: pending, groupedFindings: [{ finding: { severity: 'error', code: 'x', message: 'x' }, count: 1 }] })).toBe(4)
  })

  it('retains an invalid firmware qualification alongside a decision', () => {
    const failed = { ...view, state: 'blocked' as const, blockers: [{ code: 'firmware', step: 'firmware', message: 'firmware: trusted current qualification required' }] }
    const result = packageBlockers({ ...checks, view: failed, decisions })
    expect(result.groups).toContain('run')
    expect(result.otherActions[0].action).toContain('trusted current qualification required')
  })

  it('does not keep a stale warning blocker after a decision', () => {
    const warning: ReleaseDecisionsView = { ...decisions, items: [{ id: 'simulation:x', kind: 'simulation', title: 'Model correction', detail: '', decision: null }] }
    const accepted: ReleaseDecisionsView = { ...warning, items: [{ ...warning.items[0], decision: { id: 'd', item_id: 'simulation:x', kind: 'risk', reason: 'Known', author: { kind: 'person' }, created: '2026-01-01T00:00:00Z', revision: 'r' } }] }
    const oldRun: PackageView = { ...view, state: 'blocked', automaticGate: true, gateDecisions: warning, steps: [{ id: 'simulation', label: 'Simulation', status: 'fail', detail: '' }], blockers: [{ code: 'simulation', message: 'simulation: Model correction', step: 'simulation' }] }
    expect(packageBlockers({ ...checks, view: oldRun, decisions: accepted }).groups).toEqual([])
    expect(releaseBlockerCount({ ...checks, view: oldRun, decisions: accepted })).toBe(0)
  })
})
