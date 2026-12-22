import { describe, expect, it } from 'vitest'
import { UnexpectedResponse, classifyStimulus, parseFirmwareEvidence, parsePinTrace } from './labFirmwareGuard'
import { DIGEST_RECORD, DIGEST_TRACE, pinTrace, record, view } from './labFirmware.fixtures.test-utils'

describe('firmware evidence boundary (V7, R2-S3)', () => {
  it('accepts null for a project without firmware evidence', () => {
    expect(parseFirmwareEvidence(null)).toBeNull()
  })

  it('throws for a response that is not the expected top-level shape', () => {
    expect(() => parseFirmwareEvidence('unavailable')).toThrow('Unexpected firmware evidence response.')
    expect(() => parseFirmwareEvidence({ ...view(), records: 'many' })).toThrow('Unexpected firmware evidence response.')
    expect(() => parseFirmwareEvidence({ ...view(), current_firmware: 'abc' })).toThrow('Unexpected firmware evidence response.')
  })

  it('keeps a readable record and lists a record with an unknown method as not recognized, never rendering it', () => {
    const unknownMethod = { ...record(), method: 'emulated-future' }
    const parsed = parseFirmwareEvidence(view({ records: [record(), unknownMethod as never] }))
    expect(parsed?.records.map(item => item.sha256)).toEqual([DIGEST_RECORD])
    expect(parsed?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
    expect(parsed?.unreadable).toEqual([])
  })

  it('keeps unrecognized records apart from the files the server could not read', () => {
    const parsed = parseFirmwareEvidence(view({
      records: [{ ...record(), method: 'emulated-future' } as never],
      unreadable: [{ file: 'bad.json', reason: 'invalid record' }],
    }))
    expect(parsed?.unreadable).toEqual([{ file: 'bad.json', reason: 'invalid record' }])
    expect(parsed?.unrecognized).toHaveLength(1)
  })

  it('treats each unknown enum value in a record as not recognized', () => {
    const cases: Array<Record<string, unknown>> = [
      { subject: { ...record().subject, kind: 'bench-board' } },
      { subject: { ...record().subject, target: 'esp32-future' } },
      { gates: [{ ...record().gates[0], gate: 'firmware-future' }] },
      { interventions: [{ ...record().interventions[0], kind: 'magic' }] },
      { scenarios: [{ ...record().scenarios[0], reproducibility: 'bit' }] },
    ]
    for (const change of cases) {
      const parsed = parseFirmwareEvidence(view({ records: [{ ...record(), ...change } as never] }))
      expect(parsed?.records).toEqual([])
      expect(parsed?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
    }
  })

  it('does not let a record with a missing list through to rendering', () => {
    const broken = { ...record(), scenarios: undefined }
    const parsed = parseFirmwareEvidence(view({ records: [broken as never] }))
    expect(parsed?.records).toEqual([])
    expect(parsed?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
  })

  it('gives no digest for a record whose digest is not 64 lowercase hex characters', () => {
    const noDigest = parseFirmwareEvidence(view({ records: [{ ...record(), sha256: undefined, method: 'emulated-future' } as never] }))
    expect(noDigest?.unrecognized).toEqual([{ sha256: null }])
    const badDigest = parseFirmwareEvidence(view({ records: [{ ...record(), sha256: 'NOT-HEX/../x', method: 'emulated-future' } as never] }))
    expect(badDigest?.unrecognized).toEqual([{ sha256: null }])
  })

  it('keeps the server reasons for the server-side unreadable files unchanged', () => {
    const parsed = parseFirmwareEvidence(view({ unreadable: [{ file: 'bad.json', reason: 'invalid record' }] }))
    expect(parsed?.unreadable).toEqual([{ file: 'bad.json', reason: 'invalid record' }])
    expect(parsed?.unrecognized).toEqual([])
  })
})

describe('pin trace boundary (V7, R2-O3)', () => {
  it('accepts a well-formed trace', () => {
    expect(parsePinTrace(pinTrace()).sha256).toBe(DIGEST_TRACE)
  })

  it('accepts each reset scope and refuses an unknown or missing one', () => {
    for (const scope of ['power-on', 'digital', 'pro-cpu', 'app-cpu', 'cpus', 'mask-a0'] as const) {
      const trace = pinTrace({ resets: [{ t_ns: 1, cause: 'SW_CPU', scope, injected_by: 'firmware' }] })
      expect(parsePinTrace(trace).resets[0].scope).toBe(scope)
    }
    for (const scope of ['app', 'mask-', 'mask-G', 'Power-on', '']) {
      const trace = pinTrace({ resets: [{ t_ns: 1, cause: 'SW_CPU', scope: scope as never, injected_by: 'firmware' }] })
      expect(() => parsePinTrace(trace)).toThrow(UnexpectedResponse)
    }
    const missing = pinTrace({ resets: [{ t_ns: 1, cause: 'SW_CPU', injected_by: 'firmware' } as never] })
    expect(() => parsePinTrace(missing)).toThrow(UnexpectedResponse)
  })

  it('throws an UnexpectedResponse for an unknown drive or pull value', () => {
    const badDrive = pinTrace({ events: [{ ...pinTrace().events[0], drive: 'open-drain' as never }] })
    expect(() => parsePinTrace(badDrive)).toThrow(UnexpectedResponse)
    expect(() => parsePinTrace(badDrive)).toThrow('Unexpected pin trace response.')
    const badPull = pinTrace({ initial: { '25': { drive: 'hiz', pull: 'sideways' as never } } })
    expect(() => parsePinTrace(badPull)).toThrow(UnexpectedResponse)
  })

  it('accepts an unknown pull on a pad and in an event', () => {
    const trace = pinTrace({
      initial: { '25': { drive: 'hiz', pull: 'unknown' } },
      events: [{ ...pinTrace().events[0], pull: 'unknown' }],
    })
    expect(parsePinTrace(trace).initial['25'].pull).toBe('unknown')
    expect(parsePinTrace(trace).events[0].pull).toBe('unknown')
  })

  it('throws an UnexpectedResponse when the top-level shape is wrong', () => {
    expect(() => parsePinTrace({ sha256: DIGEST_TRACE })).toThrow(UnexpectedResponse)
  })
})

describe('stimulus classification (V1, V2)', () => {
  // The real refused shape: lab._analyze sends the digest and no method, and the run is unavailable.
  const refusedWithDigest = { kind: 'pin-trace', sha256: DIGEST_TRACE }

  it('treats a refused trace that carries a digest as refused, not as the stimulus', () => {
    expect(classifyStimulus(refusedWithDigest, 'unavailable')).toEqual({ kind: 'refused', sha256: DIGEST_TRACE })
  })

  it('treats a trace with no method as refused even if the run reports a status', () => {
    expect(classifyStimulus(refusedWithDigest, 'simulated')).toEqual({ kind: 'refused', sha256: DIGEST_TRACE })
  })

  it('treats a refused trace whose digest could not be computed as refused', () => {
    expect(classifyStimulus({ kind: 'pin-trace', sha256: null }, 'unavailable')).toEqual({ kind: 'refused', sha256: null })
  })

  it('treats an accepted trace as the stimulus, with its method', () => {
    const accepted = { kind: 'pin-trace', method: 'emulated-peripheral', sha256: DIGEST_TRACE, steered: false, label: 'x' }
    expect(classifyStimulus(accepted, 'simulated')).toEqual({ kind: 'pin-trace', sha256: DIGEST_TRACE, method: 'emulated-peripheral', steered: false })
  })

  it('reads a capture as the calculation stimulus', () => {
    expect(classifyStimulus({ kind: 'capture', method: 'calculation', sha256: 'f'.repeat(64) }, 'simulated'))
      .toEqual({ kind: 'calculation', sha256: 'f'.repeat(64) })
  })

  it('does not guess at an unknown stimulus kind or method', () => {
    expect(classifyStimulus({ kind: 'magic' }, 'simulated')).toEqual({ kind: 'unknown' })
    expect(classifyStimulus({ kind: 'pin-trace', method: 'emulated-future', sha256: DIGEST_TRACE, steered: false }, 'simulated')).toEqual({ kind: 'unknown' })
  })

  it('shows nothing when a run has no stimulus', () => {
    expect(classifyStimulus(undefined, 'simulated')).toBeNull()
  })
})
