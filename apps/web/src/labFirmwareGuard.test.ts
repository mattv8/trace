import { describe, expect, it } from 'vitest'
import { SUBJECT_KIND_WORDS, TARGET_NAME, type FirmwareEvidenceRecordView } from './labFirmware'
import { UnexpectedResponse, classifyStimulus, parseFirmwareEvidence, parsePinTrace,
  NETWORK_SCENARIOS_LIMIT, SCENARIO_ID_LIMIT, SCENARIO_TITLE_LIMIT, SCENARIO_CHECKS_LIMIT,
  NETWORK_SUITE_CHECKS_LIMIT, INTERVENTIONS_LIMIT, INTERVENTION_ID_LIMIT } from './labFirmwareGuard'
import { DIGEST_RECORD, DIGEST_TRACE, gate, pinTrace, record, scenario, view } from './labFirmware.fixtures.test-utils'

it('accepts optional diagnostic case IDs and rejects malformed values', () => {
  const parse = (diagnostic_cases: unknown) => parseFirmwareEvidence(view({
    records: [record({ gates: [{ ...gate(), diagnostic_cases } as never] })],
  }))
  expect(parse(['case'])?.records).toHaveLength(1)
  expect(parse(undefined)?.records).toHaveLength(1)
  expect(parse([1])?.unrecognized).toHaveLength(1)
})

describe('acceptance profile identity', () => {
  const profile = { version: 1, sha256: 'a'.repeat(64) }
  const intervention = { id: 'acceptance-profile', kind: 'acceptance-profile', image_sha256: profile.sha256, description: 'Profile', count: null, confirmed_by: null }
  const build = { id: 'build-record', kind: 'environment', image_sha256: 'c'.repeat(64), description: 'Build record', count: null, confirmed_by: null }
  const custom = (id: string) => ({ ...gate(), gate: id })
  const base = { ...record(), subject: { ...record().subject, target: 'fixture-profile-rmt' },
    acceptance_profile: profile, gates: [custom('firmware-profile-pulses')], interventions: [build, intervention] }
  const parse = (item: unknown) => parseFirmwareEvidence(view({ records: [item as never] }))

  it.each(['firmware-profile-pulses', 'firmware-profile-faults'])('recognizes %s with its identity', (id) => {
    expect(parse({ ...base, gates: [custom(id)] })?.records).toHaveLength(1)
  })

  it('accepts legacy records without profile markers', () => {
    expect(parse(record())?.records).toHaveLength(1)
  })

  it.each([
    { acceptance_profile: undefined }, { acceptance_profile: null },
    { acceptance_profile: { version: 2, sha256: profile.sha256 } },
    { acceptance_profile: { version: 1, sha256: 'bad' } },
    { acceptance_profile: { ...profile, extra: true } },
    { subject: record().subject },
    { gates: [custom('firmware-pulses')] },
    { gates: [custom('firmware-profile-pulses'), custom('firmware-faults')] },
    { gates: [custom('firmware-profile-pulses'), custom('firmware-profile-faults')] },
    { gates: [custom('firmware-profile-unknown')] },
    { interventions: [] },
    { interventions: [intervention, intervention] },
    { interventions: [intervention, { ...intervention, kind: 'environment' }] },
    { interventions: [{ ...intervention, id: 'other' }] },
    { interventions: [{ ...intervention, kind: 'environment' }] },
    { interventions: [{ ...intervention, image_sha256: 'b'.repeat(64) }] },
  ])('hides a record with inconsistent or invalid profile markers: %o', (change) => {
    expect(parse({ ...base, ...change })?.records).toHaveLength(0)
  })

  it.each([
    { subject: base.subject },
    { acceptance_profile: profile },
    { gates: base.gates },
    { interventions: [intervention] },
    { interventions: [{ ...intervention, id: 'other' }] },
    { interventions: [{ ...intervention, kind: 'environment' }] },
  ])('rejects a legacy record with a profile marker: %o', (change) => {
    expect(parse({ ...record(), ...change })?.records).toHaveLength(0)
  })
})

describe('firmware evidence boundary', () => {
  it('accepts null for a project without firmware evidence', () => {
    expect(parseFirmwareEvidence(null)).toBeNull()
  })

  it('throws for a response that is not the expected top-level shape', () => {
    expect(() => parseFirmwareEvidence('unavailable')).toThrow('Unexpected firmware evidence response.')
    expect(() => parseFirmwareEvidence({ ...view(), records: 'many' })).toThrow('Unexpected firmware evidence response.')
    expect(() => parseFirmwareEvidence({ ...view(), current_firmware: 'abc' })).toThrow('Unexpected firmware evidence response.')
  })

  it('accepts a null record command and keeps the rest of the view', () => {
    const parsed = parseFirmwareEvidence({ ...view(), record_command: null })
    expect(parsed?.record_command).toBeNull()
    expect(() => parseFirmwareEvidence({ ...view(), record_command: 7 })).toThrow('Unexpected firmware evidence response.')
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
      { subject: { ...record().subject, target: 'Esp32 Future' } },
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

  it('accepts a gate that names a whole run count of at least one, or null', () => {
    for (const runs of [3, 1, null]) {
      const parsed = parseFirmwareEvidence(view({ records: [{ ...record(), gates: [{ ...record().gates[0], runs }] } as never] }))
      expect(parsed?.records).toHaveLength(1)
    }
  })

  it('treats a gate whose run count is not a whole number of at least one, or null, as not recognized', () => {
    for (const runs of [0, -1, 1.5, '3', undefined]) {
      const parsed = parseFirmwareEvidence(view({ records: [{ ...record(), gates: [{ ...record().gates[0], runs }] } as never] }))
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

  it('refuses a run count that is not a safe whole number, in a scenario or a gate', () => {
    for (const runs of [1e30, 2.5]) {
      const inScenario = parseFirmwareEvidence(view({ records: [{ ...record(), scenarios: [scenario({ runs })] } as never] }))
      expect(inScenario?.records).toEqual([])
      const inGate = parseFirmwareEvidence(view({ records: [{ ...record(), gates: [{ ...record().gates[0], runs }] } as never] }))
      expect(inGate?.records).toEqual([])
      expect(inGate?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
    }
  })

  it('accepts zero runs in a scenario and refuses zero runs in a gate', () => {
    const inScenario = parseFirmwareEvidence(view({ records: [{ ...record(), scenarios: [scenario({ runs: 0 })] } as never] }))
    expect(inScenario?.records).toHaveLength(1)
    const inGate = parseFirmwareEvidence(view({ records: [{ ...record(), gates: [{ ...record().gates[0], runs: 0 }] } as never] }))
    expect(inGate?.records).toEqual([])
  })
})

describe('observation digests on a scenario', () => {
  const digest = 'c'.repeat(64)
  const network_suite = {
    id: 'sensor-suite', title: 'Sensor suite', sha256: digest, driver_sha256: digest,
    scenarios: [{ id: 'connect', title: 'Connect sensor', checks: ['connected'] }],
  }

  // A record the version cannot read in full is hidden whole, so the scenario decides whether the record is shown.
  const shown = (item: unknown, method: FirmwareEvidenceRecordView['method'] = 'emulated-system') =>
    parseFirmwareEvidence(view({ records: [record({ method, scenarios: [item as never],
      ...(method === 'emulated-system' ? { network_suite } : {}) })] }))
  const hidden = (item: unknown, method?: FirmwareEvidenceRecordView['method']) => {
    const parsed = shown(item, method)
    return parsed !== null && parsed.records.length === 0 && parsed.unrecognized.length === 1
  }

  it('shows a record of a non-system method whose scenario has no observation key', () => {
    const missing = { ...scenario() } as Record<string, unknown>
    delete missing.observations_sha256
    expect(shown(missing, 'emulated-peripheral')?.records).toHaveLength(1)
    expect(shown(scenario({ observations_sha256: null }), 'calculation')?.records).toHaveLength(1)
  })

  it('hides an emulated-system record whose scenario has no observation key', () => {
    const missing = { ...scenario() } as Record<string, unknown>
    delete missing.observations_sha256
    expect(hidden(missing, 'emulated-system')).toBe(true)
  })

  it('shows an emulated-system record whose scenario lists one to sixteen lowercase digests', () => {
    for (const list of [[digest], [digest, digest, digest], Array(16).fill(digest)]) {
      const parsed = shown(scenario({ observations_sha256: list }))
      expect(parsed?.records).toHaveLength(1)
    }
    expect(hidden(scenario({ observations_sha256: null }))).toBe(true)
  })

  it('rejects absent or malformed network suites', () => {
    const badSuites = [
      undefined, { ...network_suite, id: 'Bad' }, { ...network_suite, id: 'hello\n' }, { ...network_suite, title: '' },
      { ...network_suite, title: 'x'.repeat(129) }, { ...network_suite, sha256: 'z'.repeat(64) },
      { ...network_suite, scenarios: [] }, { ...network_suite, scenarios: Array(33).fill(network_suite.scenarios[0]) },
      { ...network_suite, scenarios: [network_suite.scenarios[0], network_suite.scenarios[0]] },
      { ...network_suite, scenarios: [{ ...network_suite.scenarios[0], checks: ['same', 'same'] }] },
      { ...network_suite, scenarios: [{ ...network_suite.scenarios[0], checks: ['runs'] }] },
      { ...network_suite, scenarios: Array.from({ length: 17 }, (_, index) => ({ ...network_suite.scenarios[0], id: `case-${index}` })) },
    ]
    for (const suite of badSuites) {
      const input = record({ method: 'emulated-system', network_suite: suite as never,
        scenarios: [scenario({ observations_sha256: [digest] })] })
      expect(parseFirmwareEvidence(view({ records: [input] }))?.unrecognized).toHaveLength(1)
    }
  })

  it('enforces network suite ID and title boundaries', () => {
    const parseSuite = (id: string, title: string) => parseFirmwareEvidence(view({ records: [record({
      method: 'emulated-system', network_suite: { ...network_suite, id, title },
      scenarios: [scenario({ observations_sha256: [digest] })],
    })] }))
    for (const id of ['a', 'a'.repeat(64), 'a-9']) {
      expect(parseSuite(id, 'Valid title')?.records).toHaveLength(1)
    }
    for (const id of ['', 'a'.repeat(65), '-bad', 'UPPER', 'a_b']) {
      expect(parseSuite(id, 'Valid title')?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
    }
    for (const title of ['', 'a'.repeat(129), 'bad\nname', 'bad\tname', 'bad\u00a0name']) {
      expect(parseSuite('valid', title)?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
    }
    expect(parseSuite('valid', 'a'.repeat(128))?.records).toHaveLength(1)
  })

  it('enforces network projection bounds', () => {
    const validScenario = scenario({ id: 'silent-time-server', observations_sha256: [digest] })
    expect(shown(validScenario)?.records).toHaveLength(1)
    expect(hidden({ ...validScenario, id: 'x'.repeat(65) })).toBe(true)
    expect(hidden({ ...validScenario, checks: Array(65).fill({ name: 'x', status: 'pass', detail: 'ok' }) })).toBe(true)
    const base = record({ method: 'emulated-system', network_suite, scenarios: [validScenario] })
    expect(parseFirmwareEvidence(view({ records: [{ ...base, not_evidence_for: Array(65).fill('x') }] }))?.records).toHaveLength(1)
    const oversized = [
      { ...base, interventions: Array(161).fill({ id: 'x', kind: 'environment', description: 'x', image_sha256: null, count: null, confirmed_by: null }) },
      { ...base, interventions: [{ id: 'x'.repeat(101), kind: 'environment', description: 'x', image_sha256: null, count: null, confirmed_by: null }] },
      { ...base, not_evidence_for: Array(66).fill('x') },
    ]
    for (const entry of oversized) {
      expect(parseFirmwareEvidence(view({ records: [entry as never] }))?.unrecognized).toHaveLength(1)
    }
  })

  it('refuses digests on a record whose method keeps no observation file', () => {
    for (const method of ['emulated-peripheral', 'calculation', 'mock'] as const) {
      expect(hidden(scenario({ observations_sha256: ['c'.repeat(64)] }), method)).toBe(true)
    }
  })

  it('hides a record whose scenario lists an empty list, more than sixteen, uppercase, short or non-hex digests', () => {
    const refused: unknown[] = [[], Array(17).fill(digest), ['C'.repeat(64)], ['c'.repeat(63)], ['g'.repeat(64)]]
    for (const list of refused) {
      expect(hidden(scenario({ observations_sha256: list as never }))).toBe(true)
    }
  })

})

describe('pin trace boundary', () => {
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

describe('stimulus classification', () => {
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

describe('subject kind and target are names, not a closed board list', () => {
  const withSubject = (change: Record<string, unknown>) => ({ ...record(), subject: { ...record().subject, ...change } }) as never
  const parse = (change: Record<string, unknown>) => parseFirmwareEvidence(view({ records: [withSubject(change)] }))

  it('understands a profile image whose target is a profile name', () => {
    const parsed = parse({ kind: 'profile-image', target: 'mini' })
    expect(parsed?.records.map(item => item.subject.target)).toEqual(['mini'])
  })

  it('understands a target no earlier version has seen, and keeps it as given', () => {
    const parsed = parse({ target: 'some-new-board.v2' })
    expect(parsed?.records.map(item => item.subject.target)).toEqual(['some-new-board.v2'])
  })

  it('refuses the old kind name mini-profile-image as not recognized', () => {
    const parsed = parse({ kind: 'mini-profile-image', target: 'tinypico' })
    expect(parsed?.records).toEqual([])
    expect(parsed?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
  })

  it('refuses a target that is empty, upper-case, too long, has a space or slash, or is not a string', () => {
    const refused: unknown[] = ['', 'TinyPICO', 'a'.repeat(65), 'a b', 'a/b', 42]
    for (const target of refused) {
      const parsed = parse({ target })
      expect(parsed?.records).toEqual([])
      expect(parsed?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
    }
  })
})

describe('target pattern edges', () => {
  const parse = (target: unknown) => parseFirmwareEvidence(view({ records: [{ ...record(), subject: { ...record().subject, target } } as never] }))

  it('accepts a target of sixty-four characters', () => {
    expect(parse('a'.repeat(64))?.records).toHaveLength(1)
  })

  it('refuses a target that starts with a dot, dash or underscore, ends in a newline, or has a non-ASCII letter', () => {
    for (const target of ['.a', '-a', '_a', 'abc\n', 'a\u00e9']) {
      expect(parse(target)?.records).toEqual([])
    }
  })
})

const PYTHON_SOURCES = import.meta.glob(
  ['../../../tracecad/evidence.py', '../../../tracecad/pintrace.py', '../../../tracecad/lab_evidence.py'],
  { query: '?raw', import: 'default', eager: true },
) as Record<string, string>

// The page keeps copies of the server's bounds and kinds. Every such read goes through here, so a line that moved fails with one message.
function serverLine(file: string, what: string, pattern: RegExp): RegExpExecArray {
  const source = Object.entries(PYTHON_SOURCES).find(([path]) => path.endsWith(`/tracecad/${file}`))?.[1]
  const match = source === undefined ? null : pattern.exec(source)
  if (!match) throw new Error(`tracecad/${file}: no ${what} found. Update labFirmwareGuard.ts and tracecad/${file} together.`)
  return match
}

function serverNumber(file: string, name: string): number {
  const line = serverLine(file, `${name} line`, new RegExp(`^${name} = ([0-9_]+)\\s*$`, 'm'))
  return Number(line[1].replace(/_/g, ''))
}

describe('server copy of the target pattern and the subject kinds', () => {
  it('reads the target pattern and the subject kinds from tracecad/evidence.py', () => {
    expect(serverLine('evidence.py', 'TARGET_PATTERN line', /^TARGET_PATTERN = r"([^"]*)"$/m)[1]).toBe(TARGET_NAME.source)
    const words = [...serverLine('evidence.py', 'SubjectKind line', /^SubjectKind = Literal\[(.*)\]$/m)[1].matchAll(/"([^"]*)"/g)].map((match) => match[1])
    expect(new Set(words)).toEqual(new Set(Object.keys(SUBJECT_KIND_WORDS)))
  })
})

describe('record list limits', () => {
  const withRecord = (change: Record<string, unknown>) => parseFirmwareEvidence(view({ records: [{ ...record(), ...change } as never] }))
  const entries = (count: number, prefix: string) => Object.fromEntries(Array.from({ length: count }, (_, index) => [`${prefix}${index}`, 'v']))
  const lines = (count: number) => Array.from({ length: count }, (_, index) => `line ${index}`)

  it('accepts a record with exactly 64 not-evidence-for entries', () => {
    expect(withRecord({ not_evidence_for: lines(64) })?.records).toHaveLength(1)
  })

  it('lists a record with 65 not-evidence-for entries as not recognized', () => {
    const parsed = withRecord({ not_evidence_for: lines(65) })
    expect(parsed?.records).toEqual([])
    expect(parsed?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
  })

  it('accepts a toolchain with exactly 16 entries', () => {
    expect(withRecord({ subject: { ...record().subject, toolchain: entries(16, 'tool') } })?.records).toHaveLength(1)
  })

  it('lists a toolchain with 17 entries as not recognized', () => {
    const parsed = withRecord({ subject: { ...record().subject, toolchain: entries(17, 'tool') } })
    expect(parsed?.records).toEqual([])
    expect(parsed?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
  })

  it('accepts controller sources with exactly 16 entries', () => {
    expect(withRecord({ subject: { ...record().subject, controller_sources_sha256: entries(16, 'file') } })?.records).toHaveLength(1)
  })

  it('lists controller sources with 17 entries as not recognized', () => {
    const parsed = withRecord({ subject: { ...record().subject, controller_sources_sha256: entries(17, 'file') } })
    expect(parsed?.records).toEqual([])
    expect(parsed?.unrecognized).toEqual([{ sha256: DIGEST_RECORD }])
  })
})

describe('pin trace bounds', () => {
  const event = pinTrace().events[0]
  const reset = pinTrace().resets[0]

  it('accepts a trace with exactly 10000 events', () => {
    expect(parsePinTrace(pinTrace({ events: Array.from({ length: 10000 }, () => event) })).events).toHaveLength(10000)
  })

  it('refuses a trace with 10001 events', () => {
    expect(() => parsePinTrace(pinTrace({ events: Array.from({ length: 10001 }, () => event) }))).toThrow(UnexpectedResponse)
  })

  it('accepts a trace with exactly 1024 resets', () => {
    expect(parsePinTrace(pinTrace({ resets: Array.from({ length: 1024 }, () => reset) })).resets).toHaveLength(1024)
  })

  it('refuses a trace with 1025 resets', () => {
    expect(() => parsePinTrace(pinTrace({ resets: Array.from({ length: 1025 }, () => reset) }))).toThrow(UnexpectedResponse)
  })

  it('accepts a trace with exactly 64 limitations', () => {
    expect(parsePinTrace(pinTrace({ limitations: Array.from({ length: 64 }, (_, index) => `limit ${index}`) })).limitations).toHaveLength(64)
  })

  it('refuses a trace with 65 limitations', () => {
    expect(() => parsePinTrace(pinTrace({ limitations: Array.from({ length: 65 }, (_, index) => `limit ${index}`) }))).toThrow(UnexpectedResponse)
  })

  it('accepts a trace with exactly 40 pins', () => {
    expect(parsePinTrace(pinTrace({ pins: Array.from({ length: 40 }, (_, index) => index) })).pins).toHaveLength(40)
  })

  it('refuses a trace with 41 pins', () => {
    expect(() => parsePinTrace(pinTrace({ pins: Array.from({ length: 41 }, (_, index) => index) }))).toThrow('Unexpected pin trace response.')
  })
})

describe('server copy of the bounds', () => {
  it('reads the record limits from tracecad/lab_evidence.py, and the server checks each of them', () => {
    expect(serverNumber('lab_evidence.py', 'NOT_EVIDENCE_FOR_LIMIT')).toBe(64)
    expect(serverNumber('lab_evidence.py', 'TOOLCHAIN_LIMIT')).toBe(16)
    expect(serverNumber('lab_evidence.py', 'CONTROLLER_SOURCES_LIMIT')).toBe(16)
    serverLine('lab_evidence.py', 'limitations bound', /limitations_limit = NOT_EVIDENCE_FOR_LIMIT/)
    for (const name of ['TOOLCHAIN_LIMIT', 'CONTROLLER_SOURCES_LIMIT']) {
      serverLine('lab_evidence.py', `${name} in check_record_bounds`, new RegExp(`> ${name}\\b`))
    }
  })

  it('matches the shared record limits in evidence.py', () => {
    const limits = { NETWORK_SCENARIOS_LIMIT, SCENARIO_ID_LIMIT, SCENARIO_TITLE_LIMIT, SCENARIO_CHECKS_LIMIT,
      NETWORK_SUITE_CHECKS_LIMIT, INTERVENTIONS_LIMIT, INTERVENTION_ID_LIMIT }
    for (const [name, value] of Object.entries(limits)) expect(serverNumber('evidence.py', name)).toBe(value)
  })

  it('reads the pin trace bounds from tracecad/pintrace.py, and the trace uses each of them', () => {
    expect(serverNumber('pintrace.py', 'MAX_EVENTS')).toBe(10000)
    expect(serverNumber('pintrace.py', 'MAX_RESETS')).toBe(1024)
    expect(serverNumber('pintrace.py', 'MAX_LIMITATIONS')).toBe(64)
    for (const name of ['MAX_EVENTS', 'MAX_RESETS', 'MAX_LIMITATIONS']) {
      serverLine('pintrace.py', `${name} used as max_length`, new RegExp(`max_length=${name}\\)`))
    }
  })
})
