// Shared test data with the field names that _record_view and firmware_view return in tracecad/lab_evidence.py. Only tests import this module.
import type { EvidenceScenario, FirmwareEvidenceRecordView, FirmwareEvidenceView, FirmwareGateView, PhysicalDesignItem, PinTraceView } from './labFirmware'

export const DIGEST_TRACE = 'b'.repeat(64)
export const DIGEST_RECORD = 'c'.repeat(64)

export const NOT_EVIDENCE = ['startup', 'stuck-contact', 'contacts', 'supply', 'slow-power-down', 'RF, range and antenna']

export const PHYSICAL: PhysicalDesignItem[] = [
  { id: 'startup', summary: 'Startup timing on the board.', status: 'open', category: 'measurement' },
  { id: 'contacts', summary: 'Contact resistance was checked.', status: 'resolved', category: 'inspection' },
  { id: 'supply', summary: 'Supply measured on the bench.', status: 'resolved', category: 'measurement' },
]

export function scenario(overrides: Partial<EvidenceScenario> = {}): EvidenceScenario {
  return {
    id: 'A2',
    title: 'GPIO25 pulse from RMT channel 0',
    passed: true,
    checks: [{ name: 'Pulse width', status: 'pass', detail: '250 ms' }],
    runs: 3,
    reproducibility: 'shape',
    pin_trace_sha256: DIGEST_TRACE,
    pin_trace_available: true,
    observations_sha256: null,
    ...overrides,
  }
}

export function gate(overrides: Partial<FirmwareGateView> = {}): FirmwareGateView {
  return {
    gate: 'firmware-pulses',
    claim: 'The controller source programs the modelled RMT and GPIO matrix.',
    passed: true,
    blockers: [],
    steered: false,
    reproducibility: 'shape',
    runs: 3,
    ...overrides,
  }
}

export function record(overrides: Partial<FirmwareEvidenceRecordView> = {}): FirmwareEvidenceRecordView {
  return {
    sha256: DIGEST_RECORD,
    method: 'emulated-peripheral',
    subject: {
      kind: 'fixture',
      target: 'tinypico',
      firmware_sha256: 'd'.repeat(64),
      source_commit: '25a9146abcdef0123456789',
      source_commit_verified: true,
      controller_sources_sha256: { 'relay_controller.cpp': 'e'.repeat(64) },
      toolchain: { platform: 'espressif32@6.12.0', framework: 'arduino 2.0.17', idf: '4.4.7' },
    },
    emulator: { base_commit: 'fe9e6cc460eef0358d409614ceeebf67bf96846c', patch_series_sha256: 'f'.repeat(64), seed: 1 },
    models: [{ name: 'trace-rmt-tx', version: '1', validation: 'self-authored', rules: [
      { id: 'gpio-on-cpu-reset', basis: 'documented' },
      { id: 'rmt-tick', basis: 'assumed' },
    ] }],
    scenarios: [scenario()],
    interventions: [{ id: 'env-seed', kind: 'environment', description: 'Seed 1 fixed.', image_sha256: null, count: null, confirmed_by: null }],
    not_evidence_for: NOT_EVIDENCE,
    created_at: '2026-12-21T00:00:00+00:00',
    gates: [gate()],
    faults: [],
    ...overrides,
  }
}

export function view(overrides: Partial<FirmwareEvidenceView> = {}): FirmwareEvidenceView {
  return {
    revision: 'r1',
    current_firmware: null,
    record_command: 'tracecad esp32 accept --project garage-controller',
    physical_items: PHYSICAL,
    records: [],
    unreadable: [],
    unrecognized: [],
    ...overrides,
  }
}

// A pin trace with one pulse on GPIO25 and a reset, shaped like trace.pin-trace/1.
export function pinTrace(overrides: Partial<PinTraceView> = {}): PinTraceView {
  return {
    sha256: DIGEST_TRACE,
    schema: 'trace.pin-trace/1',
    time_base: 'virtual_ns',
    duration_ns: 6_000_000_000,
    pins: [25, 26],
    initial: { '25': { drive: 'hiz', pull: 'none' }, '26': { drive: 'hiz', pull: 'none' } },
    events: [
      { t_ns: 4_100_000_000, gpio: 25, drive: 'high', pull: 'none', source: 'rmt_ch0', timed_by: 'peripheral' },
      { t_ns: 4_350_000_000, gpio: 25, drive: 'low', pull: 'none', source: 'rmt_ch0', timed_by: 'peripheral' },
    ],
    resets: [{ t_ns: 4_200_000_000, cause: 'EXT_EN', scope: 'power-on', injected_by: 'circuit' }],
    audits: { '25': { register_writes: 2 }, '26': { register_writes: 0 } },
    limitations: [],
    ...overrides,
  }
}
