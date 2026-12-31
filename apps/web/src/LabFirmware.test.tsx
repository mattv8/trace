import { describe, expect, it, vi } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createApi } from './api'
import { FirmwareFailure, LabFirmware, LabStimulusLine, stimulusSummary } from './LabFirmware.tsx'
import { PinTracePanel } from './LabPinTrace.tsx'
import { classifyStimulus } from './labFirmwareGuard'
import type { FirmwareEvidenceRecordView, FirmwareEvidenceView } from './labFirmware'
import { DIGEST_RECORD, DIGEST_TRACE, NOT_EVIDENCE, gate, pinTrace, record, scenario, view } from './labFirmware.fixtures.test-utils'

describe('acceptance profile evidence', () => {
  it.each([true, false])('marks diagnostic scenarios without hiding failed checks (passed=%s)', (passed) => {
    const checks = [{ name: 'modelled', status: 'fail' as const, detail: 'unmodelled write' }]
    const item = record({ gates: [gate({ gate: 'firmware-faults', diagnostic_cases: ['diag'] })],
      scenarios: [scenario({ id: 'diag', passed, checks }), scenario({ id: 'other', passed: true })] })
    const root = loaded([item])
    const diagnostic = all(root, (element) => element.attrs['data-scenario-id'] === 'diag')[0]
    const other = all(root, (element) => element.attrs['data-scenario-id'] === 'other')[0]
    expect(textOf(diagnostic)).toContain('Diagnostic only')
    expect(textOf(diagnostic)).toContain('APP CPU')
    expect(textOf(diagnostic)).toContain('unmodelled write')
    expect(textOf(diagnostic)).toContain('Fail')
    expect(textOf(other)).not.toContain('Diagnostic only')
    expect(textOf(all(root, (element) => element.attrs['data-gate-id'] === 'firmware-faults')[0])).toContain('Recorded')
  })

  it('describes profile fixture emulation without claiming the real IDF driver', () => {
    const profile = record({ acceptance_profile: { version: 1, sha256: 'a'.repeat(64) } })
    const profileRoot = loaded([profile])
    const legacyRoot = loaded([record()])
    expect(textOf(profileRoot)).toContain("Fixture firmware on Trace's patched QEMU emulator without network.")
    expect(textOf(profileRoot)).not.toContain('real IDF driver')
    expect(textOf(legacyRoot)).toContain('real IDF driver')
  })

  it('binds profile identity and avoids repeating identical scenario id and title', () => {
    const digest = 'a'.repeat(64)
    const item = record({ acceptance_profile: { version: 1, sha256: digest }, scenarios: [scenario({ id: 'custom', title: 'custom' })] })
    const root = loaded([item])
    const fields = all(root, (element) => element.attrs['data-lab-field'] === 'acceptance-profile')
    expect(fields).toHaveLength(1)
    expect(fields[0].text).toContain('Digest ')
    expect(fields[0].text).toContain(', format 1')
    expect(textOf(fields[0])).toContain(digest.slice(0, 12))
    expect(all(fields[0], (element) => element.attrs.title === digest)).toHaveLength(1)
    const row = all(root, (element) => element.attrs['data-scenario-id'] === 'custom')[0]
    expect(textOf(all(row, (element) => element.tag === 'strong')[0]).trim()).toBe('custom')
  })

  it('names the pulse gate and explains the profile intervention', () => {
    const item = record({ gates: [gate({ gate: 'firmware-profile-pulses' })],
      interventions: [{ id: 'acceptance-profile', kind: 'acceptance-profile', image_sha256: 'a'.repeat(64), description: 'Profile', count: null, confirmed_by: null }] })
    const root = loaded([item])
    const gateRow = all(root, (element) => element.attrs['data-gate-id'] === 'firmware-profile-pulses')[0]
    expect(textOf(gateRow)).toContain('Output pulses, acceptance profile')
    const intervention = all(root, (element) => element.attrs['data-intervention-id'] === 'acceptance-profile')[0]
    expect(textOf(intervention)).toContain('identifies the criteria used to judge this record, not a change to the firmware')
  })

  it.each([true, false])('labels profile fault observations without a safety pass (%s)', (passed) => {
    const item = record({ gates: [gate({ gate: 'firmware-profile-faults', passed })] })
    const root = loaded([item])
    const row = all(root, (element) => element.attrs['data-gate-id'] === 'firmware-profile-faults')[0]
    expect(textOf(row)).toContain('Fault runs, acceptance profile')
    expect(textOf(row)).toContain(passed ? 'Recorded' : 'Incomplete')
    expect(textOf(row)).toContain('No pass or fail on safety.')
  })
})

describe('record command template', () => {
  it('shows the required placeholders alongside the server command prefix', () => {
    const root = render({ load: { status: 'loaded', view: view({ record_command: 'tracecad esp32 accept --project example' }) } })
    const content = textOf(root)
    expect(content).toContain('template')
    expect(content).toContain('tracecad esp32 accept --project example')
    for (const placeholder of ['--fixture-build <dir>', '--fixture-sources <dir>/sources', '--source-commit <commit>', '--image <image>']) {
      expect(content).toContain(placeholder)
    }
  })
})

// A small element tree over the static markup, so assertions can check ancestry
// (inside a details, inside a design item) without a DOM dependency.
type Element = { tag: string; attrs: Record<string, string>; children: Element[]; text: string; parent: Element | null }

const VOID = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'])

function decode(text: string): string {
  return text.replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&')
}

function parse(html: string): Element {
  const root: Element = { tag: 'root', attrs: {}, children: [], text: '', parent: null }
  const stack = [root]
  const pattern = /<!--[\s\S]*?-->|<(\/?)([a-zA-Z][\w-]*)((?:\s+[^\s=>/]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g
  for (const match of html.matchAll(pattern)) {
    const [, closing, tag, attributes, selfClosing, text] = match
    const top = stack[stack.length - 1]
    if (text !== undefined) {
      top.text += decode(text)
    } else if (tag === undefined) {
      continue
    } else if (closing) {
      for (let index = stack.length - 1; index > 0; index--) {
        if (stack[index].tag === tag) { stack.length = index; break }
      }
    } else {
      const attrs: Record<string, string> = {}
      for (const [, name, value] of attributes.matchAll(/([^\s=]+)(?:="([^"]*)")?/g)) attrs[name] = decode(value ?? '')
      const element: Element = { tag, attrs, children: [], text: '', parent: top }
      top.children.push(element)
      if (!selfClosing && !VOID.has(tag)) stack.push(element)
    }
  }
  return root
}

function all(root: Element, predicate: (element: Element) => boolean): Element[] {
  const found: Element[] = []
  const visit = (element: Element) => {
    if (predicate(element)) found.push(element)
    element.children.forEach(visit)
  }
  visit(root)
  return found
}

function byId(root: Element, id: string): Element {
  const [element] = all(root, (item) => item.attrs.id === id)
  if (!element) throw new Error(`no element #${id}`)
  return element
}

function textOf(element: Element): string {
  return element.text + element.children.map(textOf).join(' ')
}

function hasAncestor(element: Element, predicate: (element: Element) => boolean): boolean {
  for (let node = element.parent; node; node = node.parent) if (predicate(node)) return true
  return false
}

function buttons(root: Element, label: string): Element[] {
  return all(root, (item) => item.tag === 'button' && textOf(item) === label)
}

// The only success-tone badge in the section is a measured design item (design section 2.2).
function assertOneSuccessTone(root: Element) {
  const passing = all(root, (item) => item.attrs['data-status'] === 'pass')
  expect(passing.length).toBeLessThanOrEqual(1)
  for (const item of passing) {
    expect(hasAncestor(item, (node) => node.attrs['data-design-item'] !== undefined)).toBe(true)
    expect(textOf(item)).toBe('Measured')
  }
}

function render(overrides: Partial<Parameters<typeof LabFirmware>[0]> = {}) {
  const props = {
    load: { status: 'loaded' as const, view: view() },
    api: createApi(''),
    projectName: 'garage-controller',
    onError: () => undefined,
    onRetry: () => undefined,
    openTrace: null,
    openCount: 0,
    onShowTrace: () => undefined,
    onCloseTrace: () => undefined,
    ...overrides,
  }
  const root = parse(renderToStaticMarkup(createElement(LabFirmware, props)))
  assertOneSuccessTone(root)
  return root
}

function loaded(records: FirmwareEvidenceRecordView[], overrides: Partial<FirmwareEvidenceView> = {}) {
  return render({ load: { status: 'loaded', view: view({ records, ...overrides }) } })
}

it('names the network suite beside its gate and nowhere on other records', () => {
  const suite = { id: 'demo-suite', title: 'Demo suite', sha256: 'a'.repeat(64), driver_sha256: 'b'.repeat(64),
    scenarios: [{ id: 'hello', title: 'Hello', checks: ['observed'] }] }
  const network = record({ method: 'emulated-system', network_suite: suite,
    gates: [gate({ gate: 'firmware-network' })] })
  const root = loaded([network])
  const fields = all(root, (item) => item.attrs['data-lab-field'] === 'network-suite')
  expect(fields).toHaveLength(1)
  expect(textOf(fields[0])).toContain('Suite Demo suite')
  expect(textOf(fields[0])).toContain('demo-suite')
  expect(textOf(fields[0])).toContain('aaaaaaaaaaaa')
  expect(hasAncestor(fields[0], (item) => item.attrs['data-gate-id'] === 'firmware-network')).toBe(true)
  expect(all(loaded([record()]), (item) => item.attrs['data-lab-field'] === 'network-suite')).toHaveLength(0)
})

describe('firmware evidence section', () => {
  it('renders the empty state with the record command when there are no records', () => {
    const root = render()
    expect(textOf(byId(root, 'lab-firmware-empty'))).toContain('No firmware evidence yet')
    expect(textOf(byId(root, 'lab-firmware-empty'))).toContain('tracecad esp32 accept --project garage-controller')
    expect(all(root, (item) => item.attrs['data-evidence-sha256'] !== undefined)).toHaveLength(0)
  })

  it('shows nothing but the empty state while a project has neither records nor items to measure', () => {
    const section = byId(render({ load: { status: 'loaded', view: view({ physical_items: [] }) } }), 'lab-firmware')
    expect(section.children.map((item) => item.attrs.id)).toEqual(['lab-firmware-title', 'lab-firmware-empty'])
    expect(textOf(byId(section, 'lab-firmware-title')).trim()).toBe('Firmware evidence')
    expect(textOf(byId(section, 'lab-firmware-empty'))).toContain('No firmware evidence yet')
  })

  it('still names the files it cannot show when there is nothing else', () => {
    const root = render({ load: { status: 'loaded', view: view({ physical_items: [], unrecognized: [{ sha256: DIGEST_RECORD }] }) } })
    expect(textOf(byId(root, 'lab-firmware-unreadable'))).toContain('1 record uses values this version of the app does not recognize')
  })

  it('does not call the records empty when every file was unreadable', () => {
    const root = render({ load: { status: 'loaded', view: view({ unreadable: [{ file: 'a.json', reason: 'invalid record' }] }) } })
    const empty = byId(root, 'lab-firmware-empty')
    expect(textOf(empty)).toContain('No readable firmware evidence')
    expect(textOf(empty)).not.toContain('No firmware evidence yet')
  })

  it('renders nothing at all when the endpoint returns null for a non-garage project', () => {
    const root = render({ load: { status: 'loaded', view: null } })
    expect(all(root, (item) => item.attrs.id === 'lab-firmware')).toHaveLength(0)
  })

  it('renders no section while the request is in flight', () => {
    expect(all(render({ load: null }), (item) => item.attrs.id === 'lab-firmware')).toHaveLength(0)
  })

  it('leaves out the command and its sentence when no command would accept the project', () => {
    const root = render({ load: { status: 'loaded', view: view({ record_command: null }) } })
    expect(textOf(byId(root, 'lab-firmware-empty'))).toContain('No firmware evidence yet')
    expect(textOf(byId(root, 'lab-firmware-empty'))).not.toContain('Records are made')
  })

  it('shows evidence for a project with any name', () => {
    const root = render({ projectName: 'tinypico-board', load: { status: 'loaded', view: view({ records: [record()] }) } })
    expect(byId(root, 'lab-firmware').tag).toBe('section')
    expect(all(root, (item) => item.attrs['data-evidence-sha256'] !== undefined)).toHaveLength(1)
  })

  it('shows an error state with a retry that is only about this section', () => {
    const failed = render({ load: { status: 'error', message: 'Gateway down.' } })
    const error = byId(failed, 'lab-firmware-error')
    expect(error.attrs.role).toBe('alert')
    expect(textOf(error)).toContain('Gateway down.')
    expect(buttons(error, 'Retry')).toHaveLength(1)
  })

  it('says the current build is unknown, not that the user can set it', () => {
    const root = render()
    expect(textOf(byId(root, 'lab-firmware-current'))).toContain(
      "Unknown. Trace does not know which firmware build is current, so records are not checked against one.")
  })

  it('explains an empty physical block instead of showing a heading over nothing', () => {
    const root = loaded([record()], { physical_items: [] })
    expect(textOf(byId(root, 'lab-firmware-physical'))).toContain(
      "This revision's design lists none of the items that only a measurement can resolve. Each record's \"Not evidence for\" list still applies.")
  })

  it('shows the physical items with their own badges and only one success tone', () => {
    const root = render()
    expect(textOf(all(root, (item) => item.attrs['data-design-item'] === 'supply')[0])).toContain('Measured')
    expect(textOf(all(root, (item) => item.attrs['data-design-item'] === 'startup')[0])).toContain('Open')
    expect(textOf(all(root, (item) => item.attrs['data-design-item'] === 'contacts')[0])).toContain('Resolved without a measurement')
  })
})

describe('records', () => {
  it('shows one passed gate as met in emulation in the info tone, never as a pass', () => {
    const root = loaded([record()])
    const row = all(root, (item) => item.attrs['data-gate-id'] === 'firmware-pulses')[0]
    expect(textOf(row)).toContain('Met in emulation')
    expect(all(row, (item) => item.attrs['data-status'] === 'info')).not.toHaveLength(0)
    expect(textOf(row)).not.toContain('Met by calculation')
  })

  it('names the record for its target, not "on" it', () => {
    const root = loaded([record()])
    expect(textOf(byId(root, 'lab-evidence-cccccccccccc'))).toBe('Emulated peripheral: Fixture image, build profile tinypico')
  })

  it('states neither " on " nor " for " in the heading of any kind, and sets the target as a name', () => {
    for (const kind of ['fixture', 'production-image', 'profile-image', 'test-key-image'] as const) {
      const heading = byId(loaded([record({ subject: { ...record().subject, kind } })]), 'lab-evidence-cccccccccccc')
      expect(textOf(heading)).toContain(', build profile tinypico')
      expect(textOf(heading)).not.toContain(' on ')
      expect(textOf(heading)).not.toContain(' for ')
      expect(all(heading, (item) => item.attrs.translate === 'no').map(textOf)).toEqual(['tinypico'])
    }
  })

  it('does not call an emulated-system image of another kind a production image', () => {
    const testKey = record({
      method: 'emulated-system',
      subject: { ...record().subject, kind: 'test-key-image' },
      scenarios: [scenario({ observations_sha256: ['c'.repeat(64)] })],
    })
    const text = textOf(loaded([testKey]))
    expect(text).toContain("Firmware image on Trace's patched emulator with a simulated network.")
    expect(text).not.toContain('Production image on')
  })

  it('explains the derived-profile kind in one sentence, and shows it for no other kind', () => {
    const sentence = "Built from the production firmware's source with a derived build profile, not the production one. Results apply to this profile's settings only."
    for (const kind of ['fixture', 'production-image', 'test-key-image'] as const) {
      const root = loaded([record({ subject: { ...record().subject, kind } })])
      expect(all(root, (item) => item.attrs.class === 'muted lab-evidence-kind')).toHaveLength(0)
      expect(textOf(root)).not.toContain('Built from the production firmware')
    }
    const [explained] = all(loaded([record({ subject: { ...record().subject, kind: 'profile-image', target: 'mini' } })]), (item) => item.attrs.class === 'muted lab-evidence-kind')
    expect(textOf(explained)).toBe(sentence)
  })

  it('states the run count the gate carries, not the count of its scenarios', () => {
    const row = all(loaded([record({ gates: [gate({ runs: 5 })] })]), (item) => item.attrs['data-gate-id'] === 'firmware-pulses')[0]
    expect(textOf(row)).toContain('Same pin-trace shape and peripheral-timed widths over 5 runs. CPU-timed edges can differ between runs, and 5 runs do not cover every timing.')
  })

  it('uses the singular words for a gate that carries one run', () => {
    const row = all(loaded([record({ gates: [gate({ runs: 1 })] })]), (item) => item.attrs['data-gate-id'] === 'firmware-pulses')[0]
    expect(textOf(row)).toContain('Same pin-trace shape and peripheral-timed widths over 1 run. CPU-timed edges can differ between runs, and one run does not cover every timing.')
  })

  it('shows a profile image and its target as given, with the profile kind named plainly', () => {
    const profile = record({ subject: { ...record().subject, kind: 'profile-image', target: 'mini' } })
    expect(textOf(byId(loaded([profile]), 'lab-evidence-cccccccccccc'))).toBe('Emulated peripheral: Derived-profile image, build profile mini')
  })

  it('shows a blocked gate with every blocker, and no repeatability line beside it', () => {
    const blocked = record({ gates: [gate({ passed: false, blockers: ['Scenario A2 did not pass.', 'Method mock is not allowed.'], reproducibility: 'outcome' })] })
    const root = loaded([blocked])
    const row = all(root, (item) => item.attrs['data-gate-id'] === 'firmware-pulses')[0]
    expect(textOf(row)).toContain('Blocked')
    expect(all(row, (item) => item.tag === 'li').map(textOf)).toEqual(['Scenario A2 did not pass.', 'Method mock is not allowed.'])
    expect(textOf(row)).not.toContain('Same outcome')
  })

  it('shows a passed gate with blockers as blocked, not met', () => {
    const odd = record({ gates: [gate({ passed: true, blockers: ['A scenario has no checks.'] })] })
    const row = all(loaded([odd]), (item) => item.attrs['data-gate-id'] === 'firmware-pulses')[0]
    expect(textOf(row)).toContain('Blocked')
    expect(textOf(row)).not.toContain('Met in emulation')
    expect(textOf(row)).not.toContain('Same ')
  })

  it('shows the mock reason beside a mock that the server marked passed', () => {
    const mock = record({ method: 'mock', gates: [gate({ passed: true, blockers: [] })] })
    const row = all(loaded([mock]), (item) => item.attrs['data-gate-id'] === 'firmware-pulses')[0]
    expect(textOf(row)).toContain('Blocked')
    expect(textOf(row)).toContain('A mock result cannot meet a firmware gate.')
  })

  it('labels every gate row of a steered record with the steered badge', () => {
    const steered = record({
      interventions: [{ id: 'auth-threshold', kind: 'guest-state', description: 'Threshold override.', image_sha256: 'g'.repeat(64), count: 1, confirmed_by: 'serial log' }],
      gates: [gate({ steered: true }), gate({ gate: 'firmware-faults', steered: false, passed: true, reproducibility: 'shape', runs: 3 })],
    })
    const root = loaded([steered])
    const rows = all(root, (item) => item.attrs['data-gate-id'] !== undefined)
    expect(rows).toHaveLength(2)
    for (const row of rows) {
      expect(all(row, (item) => item.attrs['data-steered'] !== undefined)).toHaveLength(1)
    }
    const summary = all(all(root, (item) => item.attrs['data-evidence-part'] === 'scenarios')[0], (item) => item.tag === 'summary')[0]
    expect(all(summary, (item) => item.attrs['data-steered'] !== undefined)).toHaveLength(1)
    expect(textOf(root)).toContain('Unmodified image, steered execution')
  })

  it('explains the steered label in the header without changing it', () => {
    const steered = record({ interventions: [{ id: 'x', kind: 'guest-state', description: 'd', image_sha256: 'g'.repeat(64), count: 1, confirmed_by: 'log' }] })
    const header = byId(loaded([steered]), 'lab-evidence-cccccccccccc').parent!
    expect(textOf(header)).toContain('The image file was not changed during the run. A tool wrote to its memory or registers while it ran, so the results show steered behavior.')
  })

  it('writes guest-state details from parts, with the missing values said plainly', () => {
    const one = record({ interventions: [{ id: 'x', kind: 'guest-state', description: 'd', image_sha256: 'g'.repeat(64), count: 1, confirmed_by: 'serial log' }] })
    expect(textOf(loaded([one]))).toContain(`Written once into image ${'g'.repeat(12)}. Confirmed by serial log.`)
    const many = record({ interventions: [{ id: 'x', kind: 'guest-state', description: 'd', image_sha256: null, count: 3, confirmed_by: null }] })
    const text = textOf(loaded([many]))
    expect(text).toContain('Written 3 times, image not recorded.')
    expect(text).toContain('No independent confirmation recorded.')
    const unknown = record({ interventions: [{ id: 'x', kind: 'guest-state', description: 'd', image_sha256: null, count: null, confirmed_by: null }] })
    expect(textOf(loaded([unknown]))).toContain('Write count not recorded')
  })

  it('lists the not-evidence items outside every collapsed element, with design ids as ids', () => {
    const root = loaded([record()])
    const list = all(root, (item) => item.tag === 'ul' && item.attrs.class === 'lab-evidence-not-list')[0]
    expect(hasAncestor(list, (item) => item.tag === 'details')).toBe(false)
    expect(all(list, (item) => item.tag === 'li')).toHaveLength(NOT_EVIDENCE.length)
    expect(all(list, (item) => item.tag === 'span' && item.attrs.class === 'mono' && item.text === 'startup')).toHaveLength(1)
  })

  it('keeps the scenario list collapsed, with the pin trace action inside it and no paragraph or button inside a span', () => {
    const root = loaded([record()])
    const details = all(root, (item) => item.attrs['data-evidence-part'] === 'scenarios')[0]
    expect(details.tag).toBe('details')
    expect(details.attrs.open).toBeUndefined()
    expect(buttons(details, 'Show pin trace')).toHaveLength(1)
    const row = all(root, (item) => item.attrs['data-scenario-id'] !== undefined)[0]
    const spans = row.children.filter((child) => child.tag === 'span')
    expect(spans.length).toBeGreaterThan(0)
    for (const span of spans) {
      expect(all(span, (item) => item.tag === 'p' || item.tag === 'button')).toHaveLength(0)
    }
  })

  it('does not read a scenario with no checks as a pass on the page', () => {
    const noChecks = record({ scenarios: [scenario({ checks: [] })] })
    const row = all(loaded([noChecks]), (item) => item.attrs['data-scenario-id'] !== undefined)[0]
    expect(textOf(row)).toContain('Not verified')
    expect(textOf(row)).toContain('No checks recorded')
    expect(textOf(row)).not.toContain('0 of 0 checks pass')
    expect(all(row, (item) => item.attrs['data-status'] === 'info')).toHaveLength(0)
  })

  it('states the repeatability caveat for shape-reproducible gates and scenarios', () => {
    const root = loaded([record()])
    const gateRow = all(root, (item) => item.attrs['data-gate-id'] === 'firmware-pulses')[0]
    expect(textOf(gateRow)).toContain(
      'Same pin-trace shape and peripheral-timed widths over 3 runs. CPU-timed edges can differ between runs, and 3 runs do not cover every timing.')
    expect(textOf(root)).toContain('Matching pin-trace shapes over a few runs do not cover every timing. CPU-timed edges can differ between runs.')
    expect(textOf(root)).not.toContain('One schedule')
  })

  it('shows the faulty record as observations: closures, the open closure in the warning tone, and no verdict', () => {
    const faulty = record({
      scenarios: [scenario({ id: 'A7-poweron', title: 'Reset during a pulse: power-on through EN', checks: [] })],
      gates: [gate({ gate: 'firmware-faults', passed: true, runs: 3 })],
      faults: [
        { id: 'A7-poweron:A7-poweron:gpio25', scenario: 'A7-poweron', fault: 'A7-poweron', gpio: 25, closure_ns: 1_500_000, window_ns: 2_000_000_000 },
        { id: 'A7-poweron:A7-poweron:gpio27', scenario: 'A7-poweron', fault: 'A7-poweron', gpio: 27, closure_ns: null, window_ns: 2_000_000_000 },
      ],
    })
    const root = loaded([faulty])
    const rows = all(root, (item) => item.attrs['data-fault-id'] !== undefined)
    expect(rows.map(row => row.attrs['data-fault-id'])).toEqual(['A7-poweron:A7-poweron:gpio25', 'A7-poweron:A7-poweron:gpio27'])
    expect(textOf(rows[0])).toContain('1.5000 ms')
    expect(textOf(root)).toContain('How long each output stayed closed in total, including any time before the fault')
    expect(textOf(rows[1])).toContain('Still closed at the end of the 2000 ms window')
    expect(all(rows[1], (item) => item.attrs.class === 'lab-warning')).toHaveLength(1)
    const faultGate = all(root, (item) => item.attrs['data-gate-id'] === 'firmware-faults')[0]
    expect(textOf(faultGate)).toContain('Recorded')
    expect(textOf(faultGate)).toContain('No pass or fail on safety')
    expect(textOf(faultGate)).toContain('Same pin-trace shape and peripheral-timed widths over 3 runs.')
    expect(all(faultGate, (item) => item.attrs['data-status'] === 'info' || item.attrs['data-status'] === 'pass')).toHaveLength(0)
  })

  it('shows the mock method in the heading and on the record', () => {
    const mock = record({ method: 'mock', gates: [gate({ passed: false, blockers: ['Method mock is not allowed.'] })] })
    expect(textOf(loaded([mock]))).toContain('Mock: Fixture image, build profile tinypico')
  })
})

describe('unreadable files', () => {
  it('reports unreadable files as a warning and never shows them as records', () => {
    const root = loaded([record()], { unreadable: [{ file: 'bad.json', reason: 'invalid record' }, { file: 'big.json', reason: 'too large' }] })
    const banner = byId(root, 'lab-firmware-unreadable')
    expect(banner.attrs['data-tone']).toBe('warning')
    expect(textOf(banner)).toContain('2 record files could not be read and are not shown.')
    expect(textOf(banner)).toContain('bad.json: invalid record')
    expect(all(root, (item) => item.attrs['data-evidence-sha256'] !== undefined)).toHaveLength(1)
  })

  it('uses the singular for one unreadable file', () => {
    const root = render({ load: { status: 'loaded', view: view({ unreadable: [{ file: 'bad.json', reason: 'invalid record' }] }) } })
    expect(textOf(byId(root, 'lab-firmware-unreadable'))).toContain('1 record file could not be read and is not shown.')
  })
})

describe('stimulus line', () => {
  const matchingView = view({ records: [record()] })
  const stimulusLine = (raw: unknown, status: unknown, load: Parameters<typeof LabStimulusLine>[0]['load'] = { status: 'loaded', view: matchingView }) => {
    const stimulus = classifyStimulus(raw, status)
    if (!stimulus) throw new Error('no stimulus')
    return parse(renderToStaticMarkup(createElement(LabStimulusLine, { stimulus, load, onShowTrace: () => undefined })))
  }
  const refused = { kind: 'pin-trace', sha256: DIGEST_TRACE }
  const accepted = { kind: 'pin-trace', method: 'emulated-peripheral', sha256: DIGEST_TRACE, steered: false, label: 'x' }

  it('says a refused trace was not used, even when a record lists its digest', () => {
    const line = byId(stimulusLine(refused, 'unavailable'), 'lab-stimulus')
    expect(textOf(line)).toContain('Refused')
    expect(textOf(line)).toContain('Not used for this run.')
    expect(textOf(line)).not.toContain('scenario A2')
    expect(buttons(line, 'Show pin trace')).toHaveLength(0)
  })

  it('says a refused trace was not used when its digest could not be computed', () => {
    const line = byId(stimulusLine({ kind: 'pin-trace', sha256: null }, 'unavailable'), 'lab-stimulus')
    expect(textOf(line)).toContain('Not used for this run.')
    expect(buttons(line, 'Show pin trace')).toHaveLength(0)
  })

  it('names the method and the scenario of an accepted trace, with a link to it', () => {
    const line = byId(stimulusLine(accepted, 'simulated'), 'lab-stimulus')
    expect(textOf(line)).toContain('Emulated peripheral pin trace, scenario A2 GPIO25 pulse from RMT channel 0')
    expect(buttons(line, 'Show pin trace')).toHaveLength(1)
  })

  it('names the method of an accepted trace that no record lists, and says so', () => {
    const line = byId(stimulusLine(accepted, 'simulated', { status: 'loaded', view: view() }), 'lab-stimulus')
    expect(textOf(line)).toContain('Emulated peripheral pin trace')
    expect(textOf(line)).toContain('Not in any record')
    expect(textOf(line)).not.toContain('Recorded pin trace')
  })

  it('names the method while the firmware view is still loading, without a verdict', () => {
    const line = byId(stimulusLine(accepted, 'simulated', null), 'lab-stimulus')
    expect(textOf(line)).toContain('Emulated peripheral pin trace')
    expect(textOf(line)).not.toContain('Not in any record')
  })

  it('warns when the matched record names a different method', () => {
    const differs = view({ records: [record({ method: 'emulated-system' })] })
    const line = byId(stimulusLine(accepted, 'simulated', { status: 'loaded', view: differs }), 'lab-stimulus')
    expect(textOf(line)).toContain('Method differs from record')
  })

  it('shows the steered badge when the stimulus is steered, even with no match', () => {
    const steered = { ...accepted, steered: true }
    const line = byId(stimulusLine(steered, 'simulated', { status: 'loaded', view: view() }), 'lab-stimulus')
    expect(textOf(line)).toContain('Unmodified image, steered execution')
  })

  it('says what a calculated stimulus is', () => {
    const line = byId(stimulusLine({ kind: 'capture', method: 'calculation', sha256: 'f'.repeat(64) }, 'simulated'), 'lab-stimulus')
    expect(textOf(line)).toContain('Calculated pulses from')
    expect(textOf(line)).toContain('rmt_capture.json')
  })

  it('does not guess at an unknown stimulus', () => {
    const line = byId(stimulusLine({ kind: 'pin-trace', method: 'emulated-future', sha256: DIGEST_TRACE, steered: false }, 'simulated'), 'lab-stimulus')
    expect(textOf(line)).toContain('Unknown')
    expect(textOf(line)).toContain('This version of the app cannot tell what drove this run.')
    expect(textOf(line)).not.toContain('Not understood')
    expect(textOf(line)).not.toContain('Calculated pulses')
    expect(buttons(line, 'Show pin trace')).toHaveLength(0)
  })
})

describe('pin trace panel', () => {
  const panel = (state: Parameters<typeof PinTracePanel>[0]['state'], width = 800) => parse(renderToStaticMarkup(createElement(PinTracePanel, {
    state, sha256: DIGEST_TRACE, scenario: { id: 'A2', title: 'GPIO25 pulse from RMT channel 0' },
    method: 'emulated-peripheral', steered: false, width, onRetry: () => undefined, onClose: () => undefined,
  })))

  it('names the method in its heading and says it is not a capture from this board', () => {
    const root = panel({ status: 'loading' })
    expect(textOf(byId(root, 'lab-pin-trace-title'))).toBe('Emulated peripheral pin trace, A2 GPIO25 pulse from RMT channel 0')
    expect(buttons(root, 'Close pin trace')).toHaveLength(1)
  })

  it('shows loading', () => {
    expect(textOf(panel({ status: 'loading' }))).toContain('Loading pin trace')
  })

  it('shows a missing file as missing, with no retry', () => {
    const root = panel({ status: 'missing' })
    expect(textOf(root)).toContain('This pin trace file is no longer in the project. Run the command again to record it.')
    expect(buttons(root, 'Retry')).toHaveLength(0)
  })

  it('shows an unreadable file as terminal, with no retry', () => {
    const root = panel({ status: 'unreadable', message: 'pin trace is larger than 8 MiB' })
    expect(textOf(root)).toContain("Couldn't load the pin trace. pin trace is larger than 8 MiB")
    expect(buttons(root, 'Retry')).toHaveLength(0)
  })

  it('shows any other failure with a retry', () => {
    const root = panel({ status: 'error', message: 'unavailable' })
    expect(textOf(root)).toContain("Couldn't load the pin trace. unavailable")
    expect(buttons(root, 'Retry')).toHaveLength(1)
  })

  it('draws a loaded trace with its disclaimer, audits, resets, intervals and a labelled chart', () => {
    const root = panel({ status: 'loaded', trace: pinTrace() })
    expect(textOf(root)).toContain('Emulator time and modeled pin states. Not a capture from this board.')
    expect(textOf(byId(root, 'lab-pin-audits'))).toContain('GPIO25: 2 configuring register writes.')
    expect(textOf(byId(root, 'lab-pin-audits'))).toContain('GPIO26: untouched (no events, 0 configuring register writes).')
    expect(all(root, (item) => item.attrs['data-reset-time'] !== undefined)).toHaveLength(1)
    expect(textOf(byId(root, 'lab-pin-resets'))).toContain('Power-on')
    // GPIO25 has three states (power-on, high, low) and GPIO26 one (power-on to the end of the run).
    expect(all(root, (item) => item.attrs['data-pin'] !== undefined && item.tag === 'tr')).toHaveLength(4)
    expect(byId(root, 'lab-pin-chart').attrs['aria-label']).toContain('Pin timeline for GPIO25 and GPIO26')
    expect(textOf(byId(root, 'lab-pin-legend'))).toContain('High impedance')
  })

  it('names the scope of each reset in its chart tooltip, so same-time resets are told apart', () => {
    const root = panel({ status: 'loaded', trace: pinTrace({ resets: [
      { t_ns: 4_200_000_000, cause: 'SW', scope: 'power-on', injected_by: 'test' },
      { t_ns: 4_200_000_000, cause: 'SW', scope: 'digital', injected_by: 'test' },
    ] }) })
    const tips = all(byId(root, 'lab-pin-chart'), (item) => item.tag === 'title').map((item) => textOf(item))
    expect(tips).toHaveLength(2)
    expect(tips[0]).toContain('Power-on')
    expect(tips[1]).toContain('Digital')
  })
})

describe('records this version does not recognize', () => {
  const NOT_RECOGNIZED = 'not recognized by this version of the app'

  it('names the hidden record by its full digest and says it is not recognized', () => {
    const root = render({ load: { status: 'loaded', view: view({ unrecognized: [{ sha256: DIGEST_RECORD }] }) } })
    const banner = byId(root, 'lab-firmware-unreadable')
    expect(textOf(banner)).toContain('1 record uses values this version of the app does not recognize and is not shown.')
    expect(textOf(banner)).toContain(`${DIGEST_RECORD}.json: ${NOT_RECOGNIZED}`)
    expect(textOf(banner)).not.toContain('could not be read')
  })

  it('uses the plural sentence for several hidden records', () => {
    const root = render({ load: { status: 'loaded', view: view({ unrecognized: [{ sha256: DIGEST_RECORD }, { sha256: 'a'.repeat(64) }] }) } })
    expect(textOf(byId(root, 'lab-firmware-unreadable'))).toContain('2 records use values this version of the app does not recognize and are not shown.')
  })

  it('states both kinds of hidden file, one sentence after the other', () => {
    const root = render({ load: { status: 'loaded', view: view({
      unreadable: [{ file: 'bad.json', reason: 'invalid record' }],
      unrecognized: [{ sha256: DIGEST_RECORD }],
    }) } })
    const text = textOf(byId(root, 'lab-firmware-unreadable'))
    expect(text).toContain('1 record file could not be read and is not shown.')
    expect(text).toContain('1 record uses values this version of the app does not recognize and is not shown.')
    expect(text.indexOf('could not be read')).toBeLessThan(text.indexOf('does not recognize'))
    expect(textOf(byId(root, 'lab-firmware-empty'))).toContain('No readable firmware evidence')
  })

  it('reads the record without a readable digest as its own entry', () => {
    const root = render({ load: { status: 'loaded', view: view({ unrecognized: [{ sha256: null }] }) } })
    expect(textOf(byId(root, 'lab-firmware-unreadable'))).toContain(`A record without a readable digest: ${NOT_RECOGNIZED}`)
  })

  it('titles the empty state for the case where every record is hidden as not recognized', () => {
    const root = render({ load: { status: 'loaded', view: view({ unrecognized: [{ sha256: DIGEST_RECORD }] }) } })
    const empty = byId(root, 'lab-firmware-empty')
    expect(textOf(empty)).toContain('No records this version of the app can show')
    expect(textOf(empty)).not.toContain('No firmware evidence yet')
  })

  it('still shows a readable record beside the hidden one', () => {
    const root = loaded([record()], { unrecognized: [{ sha256: 'a'.repeat(64) }] })
    expect(all(root, (item) => item.attrs['data-evidence-sha256'] !== undefined)).toHaveLength(1)
    expect(textOf(byId(root, 'lab-firmware-unreadable'))).toContain('1 record uses values this version of the app does not recognize')
  })

  it('gives the hidden records unique keys even when several have no digest', () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    try {
      render({ load: { status: 'loaded', view: view({ unrecognized: [{ sha256: null }, { sha256: null }] }) } })
      expect(errors).not.toHaveBeenCalled()
    } finally {
      errors.mockRestore()
    }
  })
})

describe('stimulus summary for the screen-reader run line', () => {
  it('names the method of an accepted pin trace, the way the visible line names it', () => {
    expect(stimulusSummary({ kind: 'pin-trace', sha256: DIGEST_TRACE, method: 'emulated-peripheral', steered: false }))
      .toBe('emulated peripheral pin trace')
    expect(stimulusSummary({ kind: 'pin-trace', sha256: DIGEST_TRACE, method: 'emulated-system', steered: false }))
      .toBe('emulated system pin trace')
  })

  it('says a refused trace was refused and not used', () => {
    expect(stimulusSummary({ kind: 'refused', sha256: DIGEST_TRACE })).toBe('pin trace refused, not used')
    expect(stimulusSummary({ kind: 'refused', sha256: null })).toBe('pin trace refused, not used')
  })

  it('says a calculated stimulus and an unknown one', () => {
    expect(stimulusSummary({ kind: 'calculation', sha256: 'f'.repeat(64) })).toBe('calculated pulses')
    expect(stimulusSummary({ kind: 'unknown' })).toBe('unknown')
  })
})

describe('zero-length pin trace (deferred minor)', () => {
  it('renders without duplicate keys, without NaN, and with no axis ticks', () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    try {
      const zero = pinTrace({ duration_ns: 0, events: [], resets: [] })
      const html = renderToStaticMarkup(createElement(PinTracePanel, {
        state: { status: 'loaded', trace: zero }, sha256: DIGEST_TRACE, scenario: { id: 'A2', title: 'x' },
        method: 'emulated-peripheral', steered: false, onRetry: () => undefined, onClose: () => undefined,
      }))
      expect(errors).not.toHaveBeenCalled()
      expect(html).not.toMatch(/NaN|Infinity/)
      const chart = byId(parse(html), 'lab-pin-chart')
      expect(all(chart, (item) => item.tag === 'text' && item.attrs['text-anchor'] === 'middle')).toHaveLength(0)
    } finally {
      errors.mockRestore()
    }
  })
})

describe('section failure fallback (V7 backstop)', () => {
  it('renders the section error state with a retry', () => {
    const root = parse(renderToStaticMarkup(createElement(FirmwareFailure, { onRetry: () => undefined })))
    expect(textOf(root)).toContain("Couldn't check for firmware evidence.")
    expect(buttons(root, 'Retry')).toHaveLength(1)
  })
})

describe('stable hooks on repeated boundaries', () => {
  it('gives the checks list, the fault table and the two pin tables a hook', () => {
    const scenarioRoot = loaded([record({ faults: [{ id: 'f1', scenario: 'A2', fault: 'short', gpio: 25, closure_ns: 1, window_ns: 2 }] })])
    expect(all(scenarioRoot, (item) => item.attrs['data-evidence-part'] === 'checks')).toHaveLength(1)
    expect(all(scenarioRoot, (item) => item.attrs['data-evidence-part'] === 'fault-table')).toHaveLength(1)
    const pinRoot = parse(renderToStaticMarkup(createElement(PinTracePanel, {
      state: { status: 'loaded', trace: pinTrace() }, sha256: DIGEST_TRACE, scenario: { id: 'A2', title: 'GPIO25 pulse from RMT channel 0' },
      method: 'emulated-peripheral', steered: false, width: 800, onRetry: () => undefined, onClose: () => undefined,
    })))
    expect(byId(pinRoot, 'lab-pin-resets-table').tag).toBe('table')
    expect(byId(pinRoot, 'lab-pin-intervals-table').tag).toBe('table')
  })
})

describe('source line and section intro wording', () => {
  const buildRow = (root: Element) => all(root, (item) => item.attrs['data-evidence-part'] === 'build')[0]

  it('states what the build record says about the source commit, for each verification state', () => {
    expect(textOf(buildRow(loaded([record()])))).toContain("per the image's build record")
    const unverified = record({ subject: { ...record().subject, source_commit_verified: false } })
    expect(textOf(buildRow(loaded([unverified])))).toContain('build record does not confirm this commit')
  })

  it('states in the intro what the stored records are and what the page does not check', () => {
    expect(textOf(byId(render(), 'lab-firmware-intro'))).toBe('Stored records of firmware run in an emulator, a mock or a calculation. They describe the firmware in a model of the ESP32, not this board. The page shows what each record states and does not check who wrote it.')
  })

  it('says a record that declares no interventions declares none', () => {
    const text = textOf(loaded([record({ interventions: [] })]))
    expect(text).toContain('This record declares none.')
    expect(text).not.toContain('A run fails if anything is changed')
  })

  it('labels the gates of a record as the results in this record', () => {
    const heading = all(loaded([record()]), (item) => item.tag === 'h4' && textOf(item) === 'Gate results in this record')
    expect(heading).toHaveLength(1)
  })
})
