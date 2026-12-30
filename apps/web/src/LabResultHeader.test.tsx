import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { checkBadges, correctionParts, correctionWords, failureNames, LabResultHeader, type LabResultHeaderProps, type ResultLine, tallyRow } from './LabResultHeader'
import type { LabDiagnostic, LabReport, LabResultSummary } from './lab'
import type { CheckTally } from './labResults'

const plain = (text: string) => text.replace(/\u00a0/g, ' ')
const empty = { corrections: [], unverified: [], run: [] }
const report = {
  revision: 'a'.repeat(40), status: 'simulated', engine: 'ngspice', version: '42', settings: {}, axis: 's', x: [], traces: [], checks: [], limitations: [], events: [],
  waveform_sha256: 'f'.repeat(64),
} as unknown as LabReport
const line: ResultLine = {
  title: 'firmware-lock-pulse, slow-contact', status: { label: 'Simulated (unverified models)', tone: 'warning' }, exploratory: false,
  checks: { pass: 7, fail: 0, unknown: 0, failed: [] }, unmodeled: 0, source: 'From an agent', age: '2 h ago',
}
const base: LabResultHeaderProps = { models: [], notes: empty, limitations: [], comparison: '', differences: [], detailsOpen: false, onToggleDetails: () => {} }
const render = (props: Partial<LabResultHeaderProps> = {}) => plain(renderToStaticMarkup(<LabResultHeader {...base} {...props} />))
const tally = (overrides: Partial<CheckTally> = {}): CheckTally => ({ pass: 0, fail: 0, unknown: 0, failed: [], ...overrides })
const note = (code: string, message: string, ref?: string): LabDiagnostic => ({ code, message, ref })

it('separates port-only coverage and warns only about probed unresolved ports', () => {
  const port_only = { total: 2, boundary: 1, unresolved: 1, on_probed_rails: 1, items: [] }
  const html = render({ line, report: { ...report, coverage: { port_only } }, models: [{ label: 'pin map only', count: 2, missing: false }] })
  expect(html).toContain('1 port without behavior')
  expect(html).toContain('2 port-only')
  expect(html).not.toContain('2 port,')
  expect(render({ line, report: { ...report, coverage: { port_only: { ...port_only, on_probed_rails: 0 } } } })).not.toContain('without behavior')
})

it('shows diagnostic purpose and packaged model provenance', () => {
  const html = render({ line: { ...line, benchPurpose: 'diagnostic' }, detailsOpen: true, report: {
    ...report, purpose: 'diagnostic', diagnostic_suite_digest: '123456789abcdef',
    device_provenance: { U1: { model: 'supervisor', version: '1', digest: 'abcdefghijklmnop', mpn: 'part', footprint: 'SOT', source: 'packaged', verified: false, pins: { '1': 'VCC' } } },
  } })
  expect(html).toContain('id="lab-run-purpose"')
  expect(html).toContain('data-lab-purpose-notice="diagnostic"')
  expect(html).toContain('Companion diagnostic suite. Does not gate manufacturing sign-off.')
  expect(html).toContain('data-device-provenance="U1"')
  expect(html).toContain('Unverified')
  expect(html).toContain('data-device-pin="1"')
  expect(html).toContain('pad <span class="mono">VCC</span>')
  expect(html).toContain('123456789abc')
})

it('shows shared pads and control pin notes in device provenance', () => {
  const html = render({ line, report: { ...report, device_provenance: {
    U1: { model: 'efuse', version: '1', digest: 'abc', mpn: 'part', footprint: 'SOT', source: 'packaged', verified: false,
      pins: { in: '3', out: '5' }, shared_pads: { in: ['4'] },
      control_pins: { en: { pad: '1', net: 'EN', external_parts: [], note: 'Enabled externally' } } },
  } } })
  expect(html).toContain('data-device-pin="in"><span class="mono">in</span>: pads <span class="mono">3, 4</span>')
  expect(html).toContain('data-device-pin="out"><span class="mono">out</span>: pad <span class="mono">5</span>')
  expect(html).toContain('data-device-pins="U1"')
  expect(html).toContain('data-device-controls="U1"')
  expect(html).toContain('data-device-control="en"><span class="mono">en</span> (pad <span class="mono">1</span>, <span class="mono">EN</span>): Enabled externally')
})

it('leaves out empty or missing MPN and footprint rows in device provenance', () => {
  const device = { model: 'efuse_qod', version: '1', digest: 'abc', source: 'packaged', verified: false, pins: { in: '3' } }
  const html = render({ line, report: { ...report, device_provenance: { U1: { ...device, mpn: null, footprint: '' } } } })
  expect(html).toContain('data-device-provenance="U1"')
  expect(html).not.toContain('<dt>MPN</dt>')
  expect(html).not.toContain('<dt>Footprint</dt>')
  const named = render({ line, report: { ...report, device_provenance: { U1: { ...device, mpn: 'part', footprint: 'SOT' } } } })
  expect(named).toContain('<dt>MPN</dt><dd class="mono">part</dd>')
  expect(named).toContain('<dt>Footprint</dt><dd>SOT</dd>')
})

it('shows a control pin without a net or pad as its note alone', () => {
  const html = render({ line, report: { ...report, device_provenance: { U1: {
    model: 'efuse', version: '1', digest: 'abc', mpn: null, footprint: null, source: 'packaged', verified: false, pins: { in: '3' },
    control_pins: { fault: { pad: '', net: '', external_parts: [], note: 'Read by host' } },
  } } } })
  expect(html).toContain('data-device-control="fault"><span class="mono">fault</span>: Read by host')
})

it('shows only the highest-priority stress badge without altering completion', () => {
  const exceeded = render({ line: { ...line, stress: { exceeded: 2, unverified: 1 }, completion: 'Run complete.' }, report })
  expect(exceeded).toContain('id="lab-run-stress" class="badge" data-status="fail">2 stress limits exceeded')
  expect(exceeded).not.toContain('stress limit not verified')
  expect(exceeded).toContain('<span class="sr-only">Run complete.</span>')
  expect(render({ line: { ...line, stress: { exceeded: 0, unverified: 1 } } })).toContain('data-status="warning">1 stress limit not verified')
  expect(render({ line: { ...line, stress: { exceeded: 0, unverified: 0 } } })).not.toContain('id="lab-run-stress"')
  expect(render({ line })).not.toContain('id="lab-run-stress"')
})

describe('check counts', () => {
  it('names the failed checks of a result row from its check status', () => {
    const row = { checks: { pass: 1, fail: 2, unknown: 0 }, check_status: { a: 'fail', b: 'pass', c: 'fail' } } as unknown as LabResultSummary
    expect(tallyRow(row)).toEqual({ pass: 1, fail: 2, unknown: 0, failed: ['a', 'c'] })
  })

  it.each([
    [['a'], 'a'],
    [['a', 'b'], 'a and b'],
    [['a', 'b', 'c'], 'a, b and 1 more'],
    [['a', 'b', 'c', 'd'], 'a, b and 2 more'],
  ])('shortens the names %j to %s', (names, expected) => {
    expect(failureNames(names)).toBe(expected)
  })

  it('shows one failure with its name and leaves out the zero counts', () => {
    expect(checkBadges(tally({ pass: 6, fail: 1, failed: ['duration'] }))).toEqual([
      { word: '1 fail: duration', tone: 'fail' },
      { word: '6 pass', tone: 'pass' },
    ])
  })

  it('shows three failures with two names and the rest counted', () => {
    expect(checkBadges(tally({ fail: 3, failed: ['a', 'b', 'c'] }))[0].word).toBe('3 fail: a, b and 1 more')
  })

  it('shows checks that are not verified as a warning', () => {
    expect(checkBadges(tally({ pass: 2, unknown: 1 }))).toEqual([
      { word: '1 not verified', tone: 'warning' },
      { word: '2 pass', tone: 'pass' },
    ])
  })

  it('says there are no checks when there are none', () => {
    expect(checkBadges(tally())).toEqual([{ word: 'No checks', tone: 'neutral' }])
  })
})

describe('model correction words and parts', () => {
  it.each([[1, '1 model correction'], [2, '2 model corrections']])('writes %i', (count, expected) => {
    expect(correctionWords(count)).toBe(expected)
  })

  it('shows the part once, without the prefix the server writes in front', () => {
    expect(correctionParts(note('LIMITATION_CORRECTION', 'U2: lmr36510a version 3: model replaced', 'U2'))).toEqual({
      part: 'U2', text: 'lmr36510a version 3: model replaced',
    })
  })

  it('keeps a message without the prefix whole', () => {
    expect(correctionParts(note('LIMITATION_CORRECTION', 'Model replaced', 'U2'))).toEqual({ part: 'U2', text: 'Model replaced' })
    expect(correctionParts(note('LIMITATION_CORRECTION', 'Model replaced'))).toEqual({ part: undefined, text: 'Model replaced' })
  })
})

describe('result line', () => {
  it('shows the title, status, counts, source and age in one line, with Run details closed', () => {
    const html = render({ line, report })
    expect(html).toContain('id="lab-result-header"')
    expect(html).toContain('firmware-lock-pulse, slow-contact')
    expect(html).toContain('Simulated (unverified models)')
    expect(html).toContain('7 pass')
    expect(html).toContain('From an agent')
    expect(html).toContain('2 h ago')
    expect(html).toContain('aria-expanded="false"')
    expect(html).toContain('aria-controls="lab-run-details"')
  })

  it('keeps the status and counts in the live region, but not the source and age', () => {
    const html = render({ line, report })
    const start = html.indexOf('id="lab-run-summary"')
    const live = html.slice(start, html.indexOf('</div>', start))
    expect(live).toContain('7 pass')
    expect(live).toContain('Simulated (unverified models)')
    expect(live).not.toContain('From an agent')
    expect(live).not.toContain('2 h ago')
  })

  it('shows the completion sentence for screen readers only', () => {
    const html = render({ line: { ...line, completion: 'Run complete: Simulated, 0 fail, 0 not verified, 7 pass.' }, report })
    expect(html).toContain('<span class="sr-only">Run complete: Simulated, 0 fail, 0 not verified, 7 pass.</span>')
  })

  it('shows an exploratory run and unmodeled parts as their own words', () => {
    const html = render({ line: { ...line, exploratory: true, unmodeled: 3 }, report })
    expect(html).toContain('Exploratory')
    expect(html).toContain('3 not modeled')
  })

  it('shows no counts for an unavailable run', () => {
    const html = render({ line: { ...line, checks: null, status: { label: 'Unavailable', tone: 'neutral' } }, report: { ...report, status: 'unavailable' } })
    expect(html).not.toContain('pass')
    expect(html).not.toContain('No checks')
  })

  it('names a loading run from its row, with no status, notes or Run details button', () => {
    const html = render({ line: { title: 'firmware-lock-pulse', exploratory: false, checks: tally({ pass: 4 }), unmodeled: 0, source: 'From the page', age: '5 min ago' } })
    expect(html).toContain('firmware-lock-pulse')
    expect(html).toContain('4 pass')
    expect(html).toContain('From the page')
    expect(html).not.toContain('Run details')
    expect(html).not.toContain('Simulated')
  })
})

describe('Run details', () => {
  it('counts the model corrections on the button, and keeps the panel hidden while closed', () => {
    const html = render({ line, report, notes: { corrections: [note('LIMITATION_CORRECTION', 'U2: a'), note('LIMITATION_CORRECTION', 'U3: b')], unverified: [], run: [] } })
    expect(html).toContain('2 model corrections')
    expect(html).toMatch(/id="lab-run-details"[^>]* hidden=""/)
  })

  it('opens when the person has opened it', () => {
    const html = render({ line, report, detailsOpen: true })
    expect(html).toContain('aria-expanded="true"')
    expect(html).not.toMatch(/id="lab-run-details"[^>]* hidden/)
  })

  it('lists the facts without bench or corner, with unmodeled parts flagged', () => {
    const html = render({ line, report, revisionMeta: { history: [report.revision], revision_created_at: { [report.revision]: null } }, models: [{ label: 'SPICE', count: 46, missing: false }, { label: 'not modeled', count: 3, missing: true }] })
    expect(html).toContain('Engine')
    expect(html).toContain('ngspice 42')
    expect(html).toContain('<span class="mono">Rev. 1</span> (Creation time unavailable)')
    expect(html).not.toContain('aaaaaaaaaaaa')
    expect(html).toContain('title="' + 'f'.repeat(64) + '"')
    expect(html).toContain('46 SPICE')
    expect(html).toContain('<span class="lab-warning">3 not modeled</span>')
    expect(html).not.toContain('Bench')
    expect(html).not.toContain('Corner')
  })

  it('puts the corrections, the unverified sentence and the comparison in full', () => {
    const html = render({
      line, report, detailsOpen: true, comparison: 'Previous result with these settings: no check changed.',
      notes: { corrections: [note('LIMITATION_CORRECTION', 'U2: lmr36510a version 3: model replaced', 'U2')], unverified: [note('UNVERIFIED', 'Two models are not verified.')], run: [] },
    })
    expect(html).toContain('<section id="lab-model-corrections">')
    expect(html).toContain('<span class="mono">U2</span> lmr36510a version 3: model replaced')
    expect(html).not.toContain('U2: lmr36510a')
    expect(html).toContain('Two models are not verified.')
    expect(html).toContain('id="lab-comparison"')
  })

  it('folds the limitations under All limitations with their count, for a run that worked', () => {
    const html = render({ line, report, limitations: ['Thermal effects are not modeled.'] })
    expect(html).toContain('<details id="lab-limitations"')
    expect(html).toContain('All limitations (1)')
    expect(html).toContain('id="lab-limitations-list"')
  })

  it('lists the limitations openly for an unavailable run', () => {
    const html = render({ line: { ...line, checks: null }, report: { ...report, status: 'unavailable' }, detailsOpen: true, limitations: ['Thermal effects are not modeled.'] })
    expect(html).not.toContain('<details id="lab-limitations"')
    expect(html).toContain('>Limitations</h3>')
    expect(html).toContain('Thermal effects are not modeled.')
  })
})

describe('notes below the line', () => {
  it('shows every explicit parameter range with its own badge, without changing correction counts', () => {
    const outside = { code: 'PARAMETER_RANGE', message: 'U1 limit exceeded', ref: 'U1', parameter: 'voltage', basis: 'outside_published' } as LabDiagnostic
    const neutral = [
      ['typical_only', 'Typical only'], ['at_published_bound', 'At published bound'], ['assumption', 'Assumption'],
      ['independent_characterization', 'Independent characterization'], ['no_comparable_fact', 'No comparable fact'],
    ].map(([basis, word]) => ({ item: { ...outside, message: `${basis} note`, basis } as LabDiagnostic, word }))
    const html = render({ line, report, notes: { corrections: [note('LIMITATION_CORRECTION', 'Correction')], unverified: [], run: [outside, ...neutral.map(({ item }) => item)] } })
    expect(html).toContain('data-diagnostic-ref="U1"')
    expect(html).toContain('data-parameter="voltage"')
    expect(html).toContain('data-range-basis="outside_published"')
    expect(html).toContain('Outside published range')
    expect(html).toContain('1 model correction')
    for (const { item, word } of neutral) {
      expect(html).toContain(`data-range-basis="${item.basis}"`)
      expect(html).toContain(`<span class="badge" data-status="neutral">${word}</span>`)
      expect(html).toContain(`${item.message}`)
    }
    expect(render({ line, report, notes: { corrections: [], unverified: [], run: [neutral[0].item] } })).toContain('id="lab-diagnostics"')
  })

  it('treats a parameter note without a basis as outside the published range', () => {
    const html = render({ line, report, notes: { corrections: [], unverified: [], run: [note('PARAMETER_RANGE', 'Raw fallback', 'U2')] } })
    expect(html).toContain('Raw fallback')
    expect(html).toContain('data-status="warning">Outside published range</span>')
    expect(html).toContain('data-diagnostic-ref="U2"')
  })

  it('shows loading in the summary once and omits duplicate diagnostics', () => {
    const item = { ref: 'F1', model: 'fuse', observable: 'current', quantity: 'current', steady_value: 2, peak_value: 3, unit: 'A', rating: { min: null, max: 1, unit: 'A' }, regime: 'above_continuous', message: 'above' }
    const notes = { corrections: [], unverified: [], run: [note('DEVICE_LOADING', 'fuse loading')] }
    const html = render({ line, report: { ...report, device_loading: [item] } as unknown as LabReport, notes })
    expect(html).toContain('1 above rating')
    expect(html).not.toContain('fuse loading')
    for (const regime of ['within_continuous', 'transient_only']) {
      expect(render({ line, report: { ...report, device_loading: [{ ...item, regime }] } as unknown as LabReport })).not.toContain('above rating')
    }
    expect(render({ line, report, notes })).toContain('fuse loading')
  })
  it('shows what concerns this run in full, with unknown codes too', () => {
    const html = render({ line, report, notes: { corrections: [], unverified: [], run: [note('KNOWN_FAULT', 'Fault A7 applied.'), note('FUTURE_CODE', 'Something new.')] } })
    expect(html).toContain('id="lab-diagnostics"')
    expect(html).toContain('data-diagnostic-code="FUTURE_CODE"')
    expect(html.indexOf('Something new.')).toBeLessThan(html.indexOf('id="lab-run-details"'))
  })

  it('shows the notes of the design in full before any run', () => {
    const html = render({ notes: { corrections: [], unverified: [], run: [note('NO_BENCH', 'Add a bench.')] } })
    expect(html).toContain('Add a bench.')
    expect(html).not.toContain('Run details')
  })

  it('shows the fault replay, the server adjustments and the stimulus in order', () => {
    const html = render({ line, report, faultCase: 'A7-dig', differences: ['duration 2 → 3'], notes: { corrections: [], unverified: [], run: [note('KNOWN_FAULT', 'Fault A7 applied.')] } })
    expect(html.indexOf('id="lab-fault-replay"')).toBeLessThan(html.indexOf('Server adjusted: duration 2 → 3'))
    expect(html.indexOf('Server adjusted')).toBeLessThan(html.indexOf('id="lab-diagnostics"'))
  })

  it('is hidden when there is nothing to show, but keeps its live region for the first result', () => {
    const html = render()
    expect(html).toMatch(/id="lab-result-header"[^>]* hidden=""/)
    expect(html).toMatch(/id="lab-run-summary"[^>]* aria-live="polite"><\/div>/)
  })

  it('shows notes with the same words each time', () => {
    const twice = [note('KNOWN_FAULT', 'Fault A7 applied.'), note('KNOWN_FAULT', 'Fault A7 applied.')]
    expect(render({ line, report, notes: { corrections: [], unverified: [], run: twice } }).split('Fault A7 applied.')).toHaveLength(3)
  })
})
