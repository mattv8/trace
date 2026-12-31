// @ts-expect-error node types are not installed; vitest runs this in Node.
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { testSummary } from './fieldTestView'
import { gate, PHYSICAL, pinTrace, record, scenario, view } from './labFirmware.fixtures.test-utils'

const contracts = JSON.parse(readFileSync(new URL('../../../tests/web_contracts.json', import.meta.url), 'utf8') as string) as {
  firmware_view_keys: string[]
  physical_item_keys: string[]
  record_view_keys: string[]
  record_subject_keys: string[]
  record_emulator_keys: string[]
  record_scenario_keys: string[]
  record_gate_keys: string[]
  pin_trace_view_keys: string[]
  field_heights_mm: number[]
  field_summary_required_keys: string[]
}

describe('Web test fixtures match shared backend contracts', () => {
  it('firmware evidence fixtures match tracecad.lab_evidence view shapes', () => {
    const viewKeys = Object.keys(view()).filter(key => key !== 'unrecognized').sort()
    expect(viewKeys).toEqual(contracts.firmware_view_keys)
    expect(Object.keys(PHYSICAL[0]).sort()).toEqual(contracts.physical_item_keys)

    const rec = record()
    expect(Object.keys(rec).sort()).toEqual(contracts.record_view_keys)
    expect(Object.keys(rec.subject).sort()).toEqual(contracts.record_subject_keys)
    expect(Object.keys(rec.emulator).sort()).toEqual(contracts.record_emulator_keys)
    expect(Object.keys(scenario()).sort()).toEqual(contracts.record_scenario_keys)
    expect(Object.keys(gate()).sort()).toEqual(contracts.record_gate_keys)
    expect(Object.keys(pinTrace()).sort()).toEqual(contracts.pin_trace_view_keys)
  })

  it('field summary fixture includes every required contract field', () => {
    const summaryKeys = new Set(Object.keys(testSummary))
    for (const key of contracts.field_summary_required_keys) {
      expect(summaryKeys.has(key), `missing FieldSummary key ${key}`).toBe(true)
    }
    expect(contracts.field_heights_mm).toContain(0.5)
  })
})
