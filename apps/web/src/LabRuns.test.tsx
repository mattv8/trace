import { expect, test } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabRuns } from './LabRuns.tsx'
import type { FirmwareRun } from './firmwareLive'

const run = (id: string, kind: FirmwareRun['kind'], status: string): FirmwareRun => ({
  id, kind, status, revision: 'abcdef1234567890', ref: 'U1', target: 'esp', image: 'image', origin: 'hosted',
  scenario: { id: 'scenario', end_ns: 1, inputs: [], feedback: [], pulls: {} }, checks: [],
})
const base = { times: {}, selected: '', fresh: new Set<string>(), now: new Date('2025-01-01T00:05:00Z'), onSelect: () => {} }

test('shows the empty state and all run titles, badges and selection', () => {
  expect(renderToStaticMarkup(<LabRuns {...base} runs={[]} older={[]} />)).toContain('No runs yet.')
  const runs = [run('q', 'qualification', 'pass'), run('e', 'experiment', 'fail'), run('s', 'start', 'unknown'), run('l', 'live', 'running'), run('u', 'qualification', 'unknown')]
  const html = renderToStaticMarkup(<LabRuns {...base} runs={runs} older={[]} selected="q" fresh={new Set(['q'])} times={{ q: { submitted: '2025-01-01T00:04:00Z', started: null, finished: null } }} />)
  for (const text of ['scenario', 'Experiment, scenario', 'Recorded start, 10 s', 'Power-on session', 'Pass', 'Failed', 'Finished', 'On', 'Not verified', 'New', '1 min ago']) expect(html).toContain(text)
  expect(html.match(/aria-current="true"/g)).toHaveLength(1)
  expect(html).toContain('Runs (5)')
  expect(html).toContain('aria-expanded="false"')
  expect(html).toContain('aria-controls="firmware-run-list-items"')
})

test('folds older runs except when selected', () => {
  const older = [run('old', 'start', 'unknown')]
  const folded = renderToStaticMarkup(<LabRuns {...base} runs={[]} older={older} />)
  expect(folded).toContain('Older revisions (1)')
  expect(folded).toContain('abcdef123456')
  expect(folded).not.toContain('badge mono')
  expect(folded).not.toMatch(/<details[^>]* open/)
  expect(renderToStaticMarkup(<LabRuns {...base} runs={[]} older={older} selected="old" />)).toMatch(/<details[^>]* open/)
})
