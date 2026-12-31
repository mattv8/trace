import { describe, expect, it, test } from 'vitest'
// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabRunDetail } from './LabRunDetail.tsx'
import type { FirmwareRun } from './firmwareLive'
import { chipRun } from './labOpenRunsTestRuns'
import type { RunEnding } from './labRuns'

const run: FirmwareRun = { id: 'r', kind: 'qualification', status: 'pass', revision: 'new', ref: 'U1', target: 'esp', image: 'abcdef1234567890', origin: 'hosted', scenario: { id: 'scenario', end_ns: 1, inputs: [], feedback: [], pulls: {} }, checks: [{ status: 'pass', detail: 'good' }, { status: 'fail', detail: 'bad' }, { status: 'unknown', detail: 'unknown' }] }
const ending: RunEnding = { code: undefined, limitS: 600, canRun: true, isCurrentRevision: true, isStarting: false, problem: '', onAgain: () => {} }
const props = { open: null, ending, run, now: new Date('2025-01-01T00:01:00Z'), revision: 'new', history: ['new', 'old'], problem: '', onRetry: () => {}, io: <div>io-node</div>, serial: <div>serial-node</div>, pins: <div>pins-node</div>, experiment: <div>experiment-node</div>, serialReadable: true }

test('renders checks and content in order', () => {
  const html = renderToStaticMarkup(<LabRunDetail {...props} />)
  for (const text of ['Qualification run', 'Pass', 'Failed', 'Not verified', 'good', 'bad', 'unknown', 'abcdef123456']) expect(html).toContain(text)
  const positions = ['io-node', 'serial-node', 'pins-node', 'firmware-checks', 'experiment-node'].map(text => html.indexOf(text))
  expect(positions).toEqual([...positions].sort((a, b) => a - b))
  expect(html).toContain('class="lab-run-summary-line"')
  expect(html).toContain('class="lab-checks-list"')
})

test('shows scenario drives and linked checks, with optional summary', () => {
  const scenario = { ...run.scenario, inputs: [{ gpio: 4, at_ns: 0, level: 1 }], analog: [{ gpio: 32, at_ns: 0, mv: 1000 }] }
  const checks = [{ status: 'pass', detail: 'Pin check', gpio: 4 }]
  const html = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, scenario, checks }} linkedGpios={new Set([4])} pinLabels={{ '4': { name: 'Switch' } }} namesDevice={false} />)
  expect(html).toContain('Scenario drives: Switch, GPIO32.')
  expect(html).toContain('data-linked="true"')
  expect(html).toContain('<strong>Switch</strong> <span class="mono muted">GPIO4</span>')
  expect(html).not.toContain('>U1</span>')
  const hidden = renderToStaticMarkup(<LabRunDetail {...props} hideSummary />)
  expect(hidden).not.toContain('id="firmware-run-summary"')
  expect(hidden).toMatch(/id="firmware-run-title"[^>]*tabindex="-1"/)
  expect(html).toMatch(/data-firmware-check="Pin check"[^>]*tabindex="0"/)
})

test('falls back to scenario check gpio and detail text for check labels and linking', () => {
  const scenario = { ...run.scenario, checks: [{ kind: 'quiet' as const, gpio: 25 }, { kind: 'serial' as const, excludes: 'panic' }] }
  const checks = [{ kind: 'quiet', status: 'pass', detail: 'no observed transition' }, { status: 'pass', detail: 'GPIO 27 idle' }]
  const html = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, scenario, checks }} linkedGpios={new Set([25, 27])} pinLabels={{ '25': { name: 'K1 Relay' } }} />)
  expect(html).toContain('<strong>K1 Relay</strong> <span class="mono muted">GPIO25</span>')
  expect(html).toContain('data-firmware-check="no observed transition" data-linked="true"')
  expect(html).toContain('<span class="mono">GPIO27</span>')
  expect(html).toContain('data-firmware-check="GPIO 27 idle" data-linked="true"')
})

test('shows experiment provenance without exposing UART payloads', () => {
  const scenario = { ...run.scenario, coupled: { coupling: 'supply', corner: 'hot' }, network: { hostname: 'peer.test', path: '/ws', message: 'secret', gpio: 4, level: 1 },
    uart: [{ at_ns: 1000000000, uart: 0, baud: 115200, hex: '534543524554' }],
    feedback: [{ output: 2, input: 3, delay_ns: 100, inverted: false }] }
  const checks = [{ kind: 'network', status: 'pass', detail: 'Peer completed', report: { dns_count: 2, dns_answer_count: 1, upgrade_count: 3, reconnect_count: 2 } }]
  const html = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, kind: 'experiment', scenario, checks }} />)
  expect(html).toContain('class="lab-provenance-grid"')
  for (const text of ['Closed loop', 'hot', 'supply', 'Simulated WebSocket peer', 'peer.test', 'DNS', 'upgrade', 'reconnect', 'UART0', '115200', '1 s']) expect(html).toContain(text)
  expect(html).not.toContain('534543524554')
  expect(html).not.toContain('/ws')
  expect(html).toContain('Not used for package checks')
  expect(html).toContain('replay')
  const qualification = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, scenario, checks }} />)
  expect(qualification).not.toContain('Closed loop')
})

test('shows the first closed-loop feedback from the report when present', () => {
  const scenario = { ...run.scenario, coupled: { coupling: 'supply', corner: 'hot' } }
  const checks = [{ kind: 'coupled', status: 'pass', detail: 'Finished', report: { feedback: { kind: 'isolated', input: { at_ns: 2000000000, observed: true }, output: { at_ns: 3000000000, observed: true } } } }]
  const html = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, kind: 'experiment', scenario, checks }} />)
  expect(html).toContain('First feedback')
  expect(html).toContain('2 s')
  expect(html).toContain('3 s')
  const withoutResponse = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, kind: 'experiment', scenario, checks: [{ ...checks[0], report: { feedback: { input: { at_ns: 2000000000 }, result: null } } }] }} />)
  expect(withoutResponse).toContain('No observed response')
  const comparison = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, kind: 'experiment', scenario, checks: [{ ...checks[0], report: { feedback: { kind: 'comparison', input: null, reset: null, output: { at_ns: 4000000000 } } } }] }} />)
  expect(comparison).toContain('4 s')
  expect(comparison).not.toContain('First feedback input')
})

test.each(['coupled', 'network'] as const)('custom %s experiments do not offer generic actions', kind => {
  const scenario = { ...run.scenario, [kind]: kind === 'coupled' ? { coupling: 'c', corner: 'hot' } : { hostname: 'peer', path: '/', message: 'secret', gpio: 1, level: 1 } }
  const work = chipRun({ state: 'limit', reason: { code: 'LIMIT', text: 'Ended early.' } })
  const html = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, kind: 'experiment', scenario, work }} ending={{ ...ending, code: 'LIMIT' }} experiment={<button>Start experiment from this run</button>} />)
  expect(html).not.toContain('data-run-action="again"')
  expect(html).not.toContain('Start experiment from this run')
})

test('network observations give GPIO time as correlation, not causation', () => {
  const scenario = { ...run.scenario, network: { hostname: 'peer', path: '/', message: 'secret', gpio: 4, level: 1 } }
  const checks = [{ kind: 'network', status: 'pass', detail: 'network', report: { dns_count: 2, upgrade_count: 1, reconnect_count: 0, gpio_at_ns: 4000000000 } }]
  const html = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, kind: 'experiment', scenario, checks }} />)
  expect(html).toContain('Observed DNS queries: 2')
  expect(html).toContain('GPIO 4')
  expect(html).toContain('4 s')
  expect(html).toContain('does not establish causation')
})

test('shows session end and hides checks for live and start', () => {
  const times = { submitted: null, started: '2025-01-01T00:00:00Z', finished: '2025-01-01T00:00:34Z' }
  const html = renderToStaticMarkup(<LabRunDetail {...props} times={times} run={{ ...run, kind: 'live', checks: [{ status: 'unknown', kind: 'session', detail: 'stopped', elapsed_ms: 34000 }] }} />)
  expect(html).toContain('Switched off after 0:34.')
  expect(html).toContain('>Ended just now</time>')
  expect(html).toContain('dateTime="2025-01-01T00:00:34Z"')
  expect(html).not.toContain('firmware-checks')
  const start = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, kind: 'start' }} />)
  expect(start).toContain('Not evidence. Does not count toward manufacturing.')
  expect(start).not.toContain('firmware-checks')
})

test('serial takes the full width when there is no I/O', () => {
  const html = renderToStaticMarkup(<LabRunDetail {...props} io={null} />)
  expect(html).toContain('Lamps, buttons and relays are shown only for runs of this revision.')
  expect(html).toContain('data-run-layout="sparse-io"')
})

test.each([
  { name: 'with I/O', io: props.io, isSingleColumn: false },
  { name: 'without I/O', io: null, isSingleColumn: true },
])('renders without resize handles on the server when serial is not readable, $name', ({ io, isSingleColumn }) => {
  const html = renderToStaticMarkup(<LabRunDetail {...props} io={io} serialReadable={false} />)
  expect(html).toContain('serial-node')
  expect(html.includes('io-node')).toBe(!isSingleColumn)
  expect(html).toContain(`data-run-layout="${isSingleColumn ? 'plain' : 'compact-serial'}"`)
  expect(html).not.toContain('role="separator"')
  expect(html).not.toContain('lab-io-resize')
  expect(html).not.toContain('lab-run-columns-resize')
  expect(html).not.toContain('data-columns-resized')
})

test('distinguishes old and other revisions, errors and retry', () => {
  const old = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, revision: 'old', status: 'error', checks: [{ status: 'error', detail: 'Broke.' }] }} problem="Disconnected" />)
  expect(old).toContain('before the latest design change. Its results may not hold now.')
  expect(old).toContain('The run ended with an error. It is not a result: Broke.')
  expect(old).not.toContain('Broke..')
  expect(old).toContain('Retry')
  expect(old).not.toContain('firmware-checks')
  expect(renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, revision: 'other' }} />)).toContain('not the one shown.')
})

test.each([
  [1, 'terminal', 'row-bento'], [1, 'compact', 'compact-serial'],
  [0, 'terminal', 'sparse-io'], [0, 'viewer', 'plain'],
] as const)('selects layout for %s readings and %s serial', (ioCount, serialMode, layout) => {
  expect(renderToStaticMarkup(<LabRunDetail {...props} ioCount={ioCount} serialMode={serialMode} />)).toContain(`data-run-layout="${layout}"`)
})

test('keeps responsive resize and sticky layout contracts', () => {
  const css = readFileSync(new URL('./LabRunDetail.css', import.meta.url), 'utf8') as string
  const source = import.meta.glob<string>('./LabRunDetail.tsx', { query: '?raw', import: 'default', eager: true })['./LabRunDetail.tsx']
  for (const rule of ['@container (min-width: 720px)', '@container (min-width: 1040px)', '@container (min-width: 1360px)', '.lab-io-col', ':has(.lab-power-problem)', '--lab-sticky-top', 'calc(100cqh - var(--lab-sticky-top) - var(--gap-panel))', ':is(#lab-io, #firmware-serial)', "grid-template-areas: 'io' '.' 'serial' 'rowsplit' 'pins'", "[data-run-layout='sparse-io'] #firmware-serial[data-serial-mode='terminal'] .lab-serial-terminal", '55% - 290px', 'clamp(334px, 24%, 460px)', '#firmware-experiment-provenance .section-title']) expect(css).toContain(rule)
  expect(css).not.toContain('[data-power-allow]')
  expect(css).not.toContain(".lab-run-columns[data-run-layout='sparse-io'] .lab-serial-terminal { height: auto; }")
  for (const rule of ["'lab-run-columns-resize:row'", "'lab-run-columns-resize:terminal'", 'heir="#firmware-run-title"', 'observeRef: columnsRef', 'firmwareSideBySideRowHeight', "hasAttribute('data-columns-resized')", 'Resize serial output height', 'Resize board I/O and serial height', 'Resize serial and pins height', 'Resize workspace row height']) expect(source).toContain(rule)
})

describe('the end of a run', () => {
  const work = chipRun({ state: 'limit', max_seconds: 600, needs_seconds: 1700, reason: { code: 'LIMIT', text: 'The 10 minute limit ended it.' } })
  const recording: FirmwareRun = { ...run, kind: 'start', status: 'unknown', checks: [], work }
  const render = (more: Partial<FirmwareRun> = {}, end: Partial<RunEnding> = {}) =>
    renderToStaticMarkup(<LabRunDetail {...props} run={{ ...recording, ...more }} ending={{ ...ending, code: 'LIMIT', ...end }} />)
  it('says why, and offers a new start with enough time', () => {
    const html = render()
    expect(html).toContain('data-variant="tag">Time limit</span>')
    expect(html).toContain('<p>The 10 minute limit ended it.</p>')
    expect(html).toMatch(/data-run-action="again"[^>]*>Run again with 45 minutes</)
    expect(render({}, { limitS: 2700 })).toMatch(/data-run-action="again"[^>]*>Run again</)
  })
  it('offers it neither to a viewer, nor for another revision, nor after an end that would come again', () => {
    expect(render({}, { canRun: false })).not.toContain('data-run-action')
    expect(render({}, { isCurrentRevision: false })).toContain('The 10 minute limit ended it. Lab runs only on the current revision.')
    expect(render({}, { isCurrentRevision: false })).not.toContain('data-run-action')
    expect(render({}, { code: 'MEMORY' })).not.toContain('data-run-action')
    expect(render({ kind: 'live' })).not.toContain('data-run-action')
  })
  it('shows a crash as an error, but not an interrupted run or a stopped qualification', () => {
    expect(render({ status: 'error' }, { code: 'CRASHED' })).toMatch(/role="alert" class="lab-run-end banner" data-tone="error"/)
    expect(render({ status: 'error' }, { code: 'INTERRUPTED' })).not.toContain('role="alert"')
    const reason = { code: 'STOPPED' as const, text: 'Stopped before the run ended. It neither passed nor failed.' }
    const stopped = render({ kind: 'qualification', status: 'error', work: { ...work, reason } }, { code: 'STOPPED' })
    expect(stopped).toContain('Stopped before the run ended. It neither passed nor failed.')
    expect(stopped).not.toContain('role="alert"')
  })
  it('does not say that an experiment had no checks when it was only cut short', () => {
    expect(render({ kind: 'experiment' })).toContain('Not checked, because the run ended early.')
    expect(render({ kind: 'experiment', work: null }, { code: undefined })).toContain('No checks reported.')
  })
  it('says at its button why a new start was refused', () => {
    const html = render({}, { problem: 'You already have as many open runs.' })
    expect(html.indexOf('role="alert"')).toBeGreaterThan(html.indexOf('data-run-action="again"'))
    expect(html).toMatch(/role="alert"[^>]*>You already have as many open runs\.</)
    expect(render()).not.toContain('role="alert"')
  })
  it('has its checks only when it has ended', () => {
    const working = (more: object) => renderToStaticMarkup(<LabRunDetail {...props} run={{ ...recording, kind: 'experiment', status: 'running' }} ending={ending} {...more} />)
    for (const html of [working({ open: chipRun() }), working({ open: null })]) {
      expect(html).toContain('Checked when the run has ended.')
      expect(html).not.toContain('No checks reported.')
    }
  })
  it('has the badge of the open run while it works', () => {
    const html = (more: object) => renderToStaticMarkup(<LabRunDetail {...props} run={recording} ending={ending} open={chipRun(more)} />)
    expect(html({ state: 'waiting' })).toContain('data-variant="tag">Paused</span>')
    expect(html({ state: 'waiting', started: null })).toContain('data-variant="tag">Waiting</span>')
    expect(html({})).toContain('data-variant="tag">Running</span>')
    expect(html({})).not.toContain('lab-run-end')
  })
})
