import { expect, test } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabRunDetail, canResizeRunColumnsHeight } from './LabRunDetail.tsx'
import type { FirmwareRun } from './firmwareLive'

const run: FirmwareRun = { id: 'r', kind: 'qualification', status: 'pass', revision: 'new', ref: 'U1', target: 'esp', image: 'abcdef1234567890', origin: 'hosted', scenario: { id: 'scenario', end_ns: 1, inputs: [], feedback: [], pulls: {} }, checks: [{ status: 'pass', detail: 'good' }, { status: 'fail', detail: 'bad' }, { status: 'unknown', detail: 'unknown' }] }
const props = { run, now: new Date('2025-01-01T00:01:00Z'), revision: 'new', history: ['new', 'old'], problem: '', onRetry: () => {}, io: <div>io-node</div>, serial: <div>serial-node</div>, pins: <div>pins-node</div>, experiment: <div>experiment-node</div>, serialReadable: true }

test('renders checks and content in order', () => {
  const html = renderToStaticMarkup(<LabRunDetail {...props} />)
  for (const text of ['Qualification run', 'Pass', 'Failed', 'Not verified', 'good', 'bad', 'unknown', 'abcdef123456']) expect(html).toContain(text)
  const positions = ['io-node', 'serial-node', 'pins-node', 'firmware-checks', 'experiment-node'].map(text => html.indexOf(text))
  expect(positions).toEqual([...positions].sort((a, b) => a - b))
})

test('shows session end and hides checks for live and start', () => {
  const times = { submitted: null, started: '2025-01-01T00:00:00Z', finished: '2025-01-01T00:00:34Z' }
  const html = renderToStaticMarkup(<LabRunDetail {...props} times={times} run={{ ...run, kind: 'live', checks: [{ status: 'unknown', kind: 'session', detail: 'stopped', elapsed_ms: 34000 }] }} />)
  expect(html).toContain('Switched off after 0:34.')
  expect(html).toContain('just now')
  expect(html).toContain('dateTime="2025-01-01T00:00:34Z"')
  expect(html).not.toContain('firmware-checks')
  const start = renderToStaticMarkup(<LabRunDetail {...props} run={{ ...run, kind: 'start' }} />)
  expect(start).toContain('Not evidence. Does not count toward manufacturing.')
  expect(start).not.toContain('firmware-checks')
})

test('serial takes the full width when there is no I/O', () => {
  const html = renderToStaticMarkup(<LabRunDetail {...props} io={null} />)
  expect(html).toContain('Lamps, buttons and relays are shown only for runs of this revision.')
  expect(html).toContain('lab-run-columns-single')
})

test.each([
  { name: 'with I/O', io: props.io, isSingleColumn: false },
  { name: 'without I/O', io: null, isSingleColumn: true },
])('renders without resize handles on the server when serial is not readable, $name', ({ io, isSingleColumn }) => {
  const html = renderToStaticMarkup(<LabRunDetail {...props} io={io} serialReadable={false} />)
  expect(html).toContain('serial-node')
  expect(html.includes('io-node')).toBe(!isSingleColumn)
  expect(html.includes('lab-run-columns-single')).toBe(isSingleColumn)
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
  { isStacked: true, hasIo: true, serialReadable: false, expected: false },
  { isStacked: true, hasIo: false, serialReadable: false, expected: false },
  { isStacked: false, hasIo: false, serialReadable: false, expected: false },
  { isStacked: false, hasIo: true, serialReadable: false, expected: true },
  { isStacked: true, hasIo: true, serialReadable: true, expected: true },
  { isStacked: true, hasIo: false, serialReadable: true, expected: true },
  { isStacked: false, hasIo: true, serialReadable: true, expected: true },
  { isStacked: false, hasIo: false, serialReadable: true, expected: true },
])('canResizeRunColumnsHeight with $isStacked stacked, $hasIo I/O, $serialReadable readable', ({ expected, ...args }) => {
  expect(canResizeRunColumnsHeight(args)).toBe(expected)
})
