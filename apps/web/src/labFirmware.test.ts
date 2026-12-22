import { describe, expect, it } from 'vitest'
import { gateBadge, gateReproducibilityLine, gateRuns, mockPassReason, physicalBadge, scenarioBadge } from './labFirmware'
import { gate, record, scenario } from './labFirmware.fixtures.test-utils'

describe('gate badges', () => {
  it('meets in emulation only when the gate passed with no blockers (V8)', () => {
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
  it('uses the success tone only for resolved measurements (V6)', () => {
    expect(physicalBadge({ id: 'supply', summary: '', status: 'resolved', category: 'measurement' })).toEqual({ status: 'pass', word: 'Measured' })
    expect(physicalBadge({ id: 'contacts', summary: '', status: 'resolved', category: 'inspection' })).toEqual({ status: 'warning', word: 'Resolved without a measurement' })
    expect(physicalBadge({ id: 'startup', summary: '', status: 'open', category: 'measurement' })).toEqual({ status: 'neutral', word: 'Open' })
  })

  it('does not treat an unknown status as resolved or measured (V6)', () => {
    expect(physicalBadge({ id: 'supply', summary: '', status: 'closed' as never, category: 'measurement' })).toEqual({ status: 'neutral', word: 'Unknown status' })
  })
})

describe('scenario badges', () => {
  it('does not read a scenario with no checks as a pass (V4)', () => {
    expect(scenarioBadge(scenario({ passed: true, checks: [] }))).toEqual({ status: 'warning', word: 'Not verified' })
  })

  it('reads a passed scenario with passing checks as a pass, and a failed check as a fail', () => {
    expect(scenarioBadge(scenario())).toEqual({ status: 'info', word: 'Pass' })
    expect(scenarioBadge(scenario({ checks: [{ name: 'x', status: 'fail', detail: '' }] }))).toEqual({ status: 'fail', word: 'Fail' })
  })
})

describe('repeatability line (V3)', () => {
  it('is shown for a gate that passed with no blockers', () => {
    const passed = gate({ passed: true, blockers: [], reproducibility: 'shape' })
    expect(gateReproducibilityLine(passed, 'emulated-peripheral', 3)).toBe(
      'Same pin-trace shape and peripheral-timed widths over 3 runs. CPU-timed edges can differ between runs, and 3 runs do not cover every timing.')
  })

  it('is not shown beside a blocked gate, even one whose requirement is outcome', () => {
    const blocked = gate({ passed: false, blockers: ['Scenario B3 did not pass.'], reproducibility: 'outcome' })
    expect(gateReproducibilityLine(blocked, 'emulated-peripheral', 3)).toBeNull()
  })

  it('is not shown for a mock that the server marked passed', () => {
    expect(gateReproducibilityLine(gate({ passed: true, reproducibility: 'outcome' }), 'mock', 3)).toBeNull()
  })

  it('is not shown for a gate id this client does not know', () => {
    expect(gateRuns(record(), 'firmware-future')).toBeNull()
    const unknown = gate({ gate: 'firmware-future' as never, passed: true })
    expect(gateReproducibilityLine(unknown, 'emulated-peripheral', gateRuns(record(), 'firmware-future'))).toBeNull()
  })

  it('counts the runs of the scenarios that back the gate, not of other scenarios', () => {
    const mixed = record({ scenarios: [scenario({ id: 'A2', runs: 3 }), scenario({ id: 'B1', runs: 1 })] })
    expect(gateRuns(mixed, 'firmware-pulses')).toBe(3)
  })
})
