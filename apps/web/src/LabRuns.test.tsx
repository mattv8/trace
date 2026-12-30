import { expect, test } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabRuns } from './LabRuns.tsx'
import type { FirmwareRun } from './firmwareLive'

const run = (id: string, kind: FirmwareRun['kind'], status: string): FirmwareRun => ({
  id, kind, status, revision: 'abcdef1234567890', ref: 'U1', target: 'esp', image: 'image', origin: 'hosted',
  scenario: { id: 'scenario', end_ns: 10e9, inputs: [], feedback: [], pulls: {} }, checks: [],
})
const base = { limit: null, hasOpenRuns: false, children: null, endings: {}, times: {}, selected: '', fresh: new Set<string>(), now: new Date('2025-01-01T00:05:00Z'), onSelect: () => {} }

test('can hide ended runs and device names', () => {
  const runs = [run('a', 'start', 'unknown')]
  const hidden = renderToStaticMarkup(<LabRuns {...base} runs={runs} older={[]} hideEnded limit={<span>limit</span>}><div id="lab-open-runs">open</div></LabRuns>)
  expect(hidden).toContain('lab-open-runs')
  expect(hidden).toContain('limit')
  for (const text of ['data-run-list-toggle', 'firmware-run-list-items', 'data-variant="count"']) expect(hidden).not.toContain(text)
  expect(renderToStaticMarkup(<LabRuns {...base} runs={runs} older={[]} namesDevice={false} />)).not.toContain('>U1</span>')
})

test('shows the empty state and all run titles, badges and selection', () => {
  expect(renderToStaticMarkup(<LabRuns {...base} runs={[]} older={[]} />)).toContain('No runs yet.')
  const runs = [run('q', 'qualification', 'pass'), run('e', 'experiment', 'fail'), run('s', 'start', 'unknown'), run('l', 'live', 'unknown'), run('u', 'qualification', 'unknown')]
  const html = renderToStaticMarkup(<LabRuns {...base} runs={runs} older={[]} selected="q" fresh={new Set(['q'])} times={{ q: { submitted: '2025-01-01T00:04:00Z', started: null, finished: null } }} />)
  for (const text of ['scenario', 'Experiment, scenario', 'Recorded start, 10 s', 'Power-on session', 'Pass', 'Failed', 'Finished', 'Not verified', 'New', '1 min ago']) expect(html).toContain(text)
  expect(html.match(/aria-current="true"/g)).toHaveLength(1)
  expect(html).toContain('Runs (5)')
  expect(html).toContain('aria-expanded="false"')
  expect(html).toContain('aria-controls="firmware-run-list-items"')
})

test('does not say that there are no runs beside one in progress', () => {
  const html = renderToStaticMarkup(<LabRuns {...base} hasOpenRuns runs={[]} older={[]}><i>open</i></LabRuns>)
  expect(html).toContain('<h3>Runs</h3>')
  expect(html).toContain('<i>open</i>')
  for (const text of ['No runs yet.', 'This revision', 'data-run-list-toggle', 'data-variant="count"']) expect(html).not.toContain(text)
  for (const rows of [{ runs: [run('a', 'start', 'unknown')], older: [] }, { runs: [], older: [run('a', 'start', 'unknown')] }])
    expect(renderToStaticMarkup(<LabRuns {...base} hasOpenRuns {...rows} />)).toContain('Runs (1)')
  const olderOnly = renderToStaticMarkup(<LabRuns {...base} hasOpenRuns runs={[]} older={[run('a', 'start', 'unknown')]} />)
  expect(olderOnly).toContain('Older revisions (1)')
  for (const text of ['No runs yet.', 'This revision']) expect(olderOnly).not.toContain(text)
})

test('folds older runs except when selected', () => {
  const older = [run('old', 'start', 'unknown')]
  const folded = renderToStaticMarkup(<LabRuns {...base} revisionMeta={{ history: ['new', 'abcdef1234567890'], revision_created_at: { abcdef1234567890: null } }} runs={[]} older={older} />)
  expect(folded).toContain('Older revisions (1)')
  expect(folded).toContain('<span class="mono">Rev. 1</span> (Creation time unavailable)')
  expect(folded).not.toContain('abcdef123456')
  expect(folded).not.toContain('badge mono')
  expect(folded).not.toMatch(/<details[^>]* open/)
  expect(renderToStaticMarkup(<LabRuns {...base} runs={[]} older={older} selected="old" />)).toMatch(/<details[^>]* open/)
})

test('says how a run ended that did not end by itself', () => {
  const runs = [run('a', 'start', 'unknown'), run('b', 'qualification', 'error'), run('c', 'start', 'error')]
  const html = renderToStaticMarkup(<LabRuns {...base} runs={runs} older={[]} endings={{ a: 'LIMIT', b: 'STOPPED', c: 'INTERRUPTED' }} />)
  for (const word of ['Time limit', 'Stopped', 'Interrupted']) expect(html).toContain(`>${word}</span>`)
  expect(html).not.toContain('>Error<')
})

test('has the limit above and the runs in progress in front of the rows', () => {
  const html = renderToStaticMarkup(<LabRuns {...base} runs={[run('a', 'start', 'unknown')]} older={[]} limit={<i>limit</i>}><i>open</i></LabRuns>)
  const places = ['limit', 'lab-run-scroll', '<i>open', 'data-run-list-toggle', 'lab-run-row'].map(text => html.indexOf(text))
  expect(places).toEqual([...places].sort((a, b) => a - b))
})
