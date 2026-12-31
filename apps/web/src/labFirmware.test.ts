import { describe, expect, it } from 'vitest'
import { gateBadge, gateReproducibilityLine, guestStateSentence, mockPassReason, physicalBadge, recordHeadingLead, scenarioBadge } from './labFirmware'
import { gate, record, scenario } from './labFirmware.fixtures.test-utils'

describe('record heading', () => {
  it('gives the words before the target, which the page sets as a name after them', () => {
    expect(recordHeadingLead(record({ method: 'emulated-system', subject: { ...record().subject, kind: 'profile-image', target: 'mini' } })))
      .toBe('Emulated system: Derived-profile image, build profile ')
  })
})

describe('gate badges', () => {
  it('meets in emulation only when the gate passed with no blockers', () => {
    expect(gateBadge(gate({ passed: true, blockers: [] }), 'emulated-peripheral')).toEqual({ status: 'info', word: 'Met in emulation' })
    expect(gateBadge(gate({ passed: true, blockers: ['Scenario A3 did not pass.'] }), 'emulated-peripheral')).toEqual({ status: 'warning', word: 'Blocked' })
  })

  it('says met by calculation for the host capture only', () => {
    expect(gateBadge(gate(), 'calculation')).toEqual({ status: 'info', word: 'Met by calculation' })
  })

  it('never lets a mock pass a gate', () => {
    expect(gateBadge(gate({ passed: true }), 'mock')).toEqual({ status: 'warning', word: 'Blocked' })
    expect(mockPassReason(gate({ passed: true }), 'mock')).toBe('A mock result cannot meet a firmware gate.')
    expect(mockPassReason(gate({ passed: false, blockers: ['Method mock is not allowed.'] }), 'mock')).toBeNull()
  })

  it('keeps the faults gate to observations, never a met or failed verdict', () => {
    expect(gateBadge(gate({ gate: 'firmware-faults', passed: true }), 'emulated-peripheral')).toEqual({ status: 'neutral', word: 'Recorded' })
    expect(gateBadge(gate({ gate: 'firmware-faults', passed: false }), 'emulated-peripheral')).toEqual({ status: 'warning', word: 'Incomplete' })
  })
})

describe('physical design items', () => {
  it('uses the success tone only for resolved measurements', () => {
    expect(physicalBadge({ id: 'supply', summary: '', status: 'resolved', category: 'measurement' })).toEqual({ status: 'pass', word: 'Measured' })
    expect(physicalBadge({ id: 'contacts', summary: '', status: 'resolved', category: 'inspection' })).toEqual({ status: 'warning', word: 'Resolved without a measurement' })
    expect(physicalBadge({ id: 'startup', summary: '', status: 'open', category: 'measurement' })).toEqual({ status: 'neutral', word: 'Open' })
  })

  it('does not treat an unknown status as resolved or measured', () => {
    expect(physicalBadge({ id: 'supply', summary: '', status: 'closed' as never, category: 'measurement' })).toEqual({ status: 'neutral', word: 'Unknown status' })
  })
})

describe('scenario badges', () => {
  it('does not read a scenario with no checks as a pass in its badge', () => {
    expect(scenarioBadge(scenario({ passed: true, checks: [] }))).toEqual({ status: 'warning', word: 'Not verified' })
  })

  it('reads a passed scenario with passing checks as a pass, and a failed check as a fail', () => {
    expect(scenarioBadge(scenario())).toEqual({ status: 'info', word: 'Pass' })
    expect(scenarioBadge(scenario({ checks: [{ name: 'x', status: 'fail', detail: '' }] }))).toEqual({ status: 'fail', word: 'Fail' })
    expect(scenarioBadge(scenario({ passed: false }))).toEqual({ status: 'fail', word: 'Fail' })
    expect(scenarioBadge(scenario({ checks: [{ name: 'x', status: 'unknown', detail: '' }] }))).toEqual({ status: 'warning', word: 'Not verified' })
  })
})

it('does not report an empty confirmation as independent confirmation', () => {
  expect(guestStateSentence({ id: 'write', kind: 'guest-state', description: '', count: 1, image_sha256: null, confirmed_by: '' }))
    .toBe('Written once, image not recorded. No independent confirmation recorded.')
})

describe('repeatability line', () => {
  it('is shown for a gate that passed with no blockers, from the run count the server names', () => {
    const passed = gate({ passed: true, blockers: [], reproducibility: 'shape', runs: 3 })
    expect(gateReproducibilityLine(passed, 'emulated-peripheral')).toBe(
      'Same pin-trace shape and peripheral-timed widths over 3 runs. CPU-timed edges can differ between runs, and 3 runs do not cover every timing.')
  })

  it('uses singular wording for one run', () => {
    expect(gateReproducibilityLine(gate({ passed: true, blockers: [], reproducibility: 'shape', runs: 1 }), 'emulated-peripheral'))
      .toBe('Same pin-trace shape and peripheral-timed widths over 1 run. CPU-timed edges can differ between runs, and one run does not cover every timing.')
  })

  it('says same outcome for a gate whose requirement is outcome', () => {
    expect(gateReproducibilityLine(gate({ passed: true, reproducibility: 'outcome', runs: 3 }), 'emulated-peripheral'))
      .toBe('Same outcome over 3 runs.')
  })

  it('is shown for a passed fault gate, which records observations and names its runs', () => {
    const faults = gate({ gate: 'firmware-faults', passed: true, reproducibility: 'shape', runs: 3 })
    expect(gateReproducibilityLine(faults, 'emulated-peripheral')).toContain('over 3 runs')
  })

  it('is not shown beside a blocked gate, which names no run count', () => {
    const blocked = gate({ passed: false, blockers: ['Scenario B3 did not pass.'], reproducibility: 'outcome', runs: null })
    expect(gateReproducibilityLine(blocked, 'emulated-peripheral')).toBeNull()
  })

  it('is not shown beside a passed gate with blockers, even when the server names a count', () => {
    expect(gateReproducibilityLine(gate({ passed: true, blockers: ['A scenario has no checks.'], reproducibility: 'shape', runs: 3 }), 'emulated-peripheral')).toBeNull()
  })

  it('is not shown for a mock that the server marked passed', () => {
    expect(gateReproducibilityLine(gate({ passed: true, reproducibility: 'outcome', runs: 3 }), 'mock')).toBeNull()
  })
})
