import { describe, expect, it } from 'vitest'
import type { LabResultSummary, LabRun } from './lab'
import { clockSeconds, entryTitles, firmwareEntries, focusAfter, isLimitChanged, newRunId, nextClock, nextEstimate, onArrival, runEntries, runNews, sameRequest, stoppedClock, visibleEntries } from './labOpenRuns'
import type { Arrival } from './labOpenRuns'
import { chipRun, openRun } from './labOpenRunsTestRuns'

const at = (minute: number) => `2026-12-25T12:${String(minute).padStart(2, '0')}:00Z`
const run = (id: string, minute: number, more: Partial<LabRun> = {}) => openRun({ id, created: at(minute), settings: { bench: id, corner: 'nominal' }, ...more })
const ended = (id: string, minute: number, more: Partial<LabRun> = {}) => run(id, minute, { state: 'stopped', ended: at(minute + 1), ...more })
const agent = { source: 'agent' as const }
const entriesOf = (runs: LabRun[], more: Partial<Parameters<typeof runEntries>[0]> = {}) =>
  runEntries({ runs, results: [], dismissed: [], canRun: true, ...more }).map(({ run: { id }, kind }) => `${id} ${kind}`)

describe('the same simulation', () => {
  const settings = { bench: 'a', corner: 'b' }
  const [points, listed] = [{ ...settings, gen_wave: 'points', gen_points: '0,0;1,1' }, { ...settings, gen_wave: 'points', gen_points_count: 2, gen_points_sha256: 'x' }]
  it.each<[string, object, object, boolean | 'unknown']>([
    ['equal settings', settings, { corner: 'b', bench: 'a' }, true], ['a number as text', { v: 3 }, { v: '3' }, true],
    ['another corner', settings, { ...settings, corner: 'c' }, false], ['one more setting', settings, { ...settings, gen_wave: 'dc' }, false],
    ['equal points', points, { ...points }, true], ['other points', points, { ...points, gen_points: '0,0;1,2' }, false],
    ['equal digests', listed, { ...listed }, true], ['other digests', listed, { ...listed, gen_points_sha256: 'y' }, false],
    ['points beside a digest', points, listed, 'unknown'], ['another wave beside a digest', { ...points, gen_wave: 'sine' }, listed, false],
  ])('%s', (_, a, b, same) => {
    expect(sameRequest({ revision: 'r', settings: a as typeof settings }, { revision: 'r', settings: b as typeof settings })).toBe(same)
  })
  it('is another one on another revision or without settings', () => {
    expect(sameRequest({ revision: 'r', settings }, { revision: 's', settings })).toBe(false)
    expect(sameRequest({ revision: 'r', settings: null }, { revision: 'r', settings })).toBe(false)
  })
})

describe('entries', () => {
  it('has one’s own that work, wait and ended, then the others, each newest first', () => {
    const runs = [run('old', 1), run('agent', 5, agent), run('new', 3), run('maria', 6, { mine: false, by: 'Maria Weber' }), run('cli', 4, { source: 'cli' }), ended('stopped', 8), run('waits', 7, { state: 'waiting', started: null }), run('paused', 2, { state: 'waiting' })]
    expect(entriesOf(runs)).toEqual(['new own', 'paused own', 'old own', 'waits own', 'stopped ended', 'maria other', 'agent other', 'cli other'])
  })
  it('folds everything for a viewer, who has no ended runs', () => {
    expect(entriesOf([run('a', 1), ended('b', 2), run('c', 3, agent)], { canRun: false })).toEqual(['c other', 'a other'])
  })
  it('lets ended runs of others, dismissed ones and those with a result go', () => {
    const runs = [ended('agent', 1, agent), ended('maria', 2, { mine: false }), ended('closed', 3), ended('stored', 4, { state: 'done', result: 'x' }), ended('unstored', 5, { state: 'done' })]
    expect(entriesOf(runs, { dismissed: ['closed'] })).toEqual(['unstored ended'])
  })
  it('lets an ended run go once the same settings were started again', () => {
    const settings = { bench: 'same' }
    const old = ended('old', 1, { settings })
    expect(entriesOf([old, run('new', 5, { settings })])).toEqual(['new own'])
    expect(entriesOf([old, ended('new', 5, { settings })])).toEqual(['new ended'])
    expect(entriesOf([old, run('new', 5, { settings, revision: 'other' })])).toEqual(['new own', 'old ended'])
    const result = { revision: 'r1', settings, created: at(9) } as unknown as LabResultSummary
    expect(entriesOf([old], { results: [result] })).toEqual([])
    expect(entriesOf([old], { results: [{ ...result, created: at(0) }] })).toEqual(['old ended'])
  })
  const inView = (runs: LabRun[], showsAll = false) =>
    visibleEntries(runEntries({ runs, results: [], dismissed: [], canRun: true }), showsAll).map(entry => entry.run.id)
  const maria = { mine: false, by: 'Maria Weber' }
  it.each<[string, LabRun[], string[]]>([
    ['an open run of another member before older ended ones', [ended('e1', 1), ended('e2', 2), ended('e3', 3), run('maria', 4, maria)], ['e3', 'e2', 'maria']],
    ['the one that has just ended before open ones of others', [ended('e1', 1), run('a', 2, agent), run('b', 3, agent), run('maria', 4, maria)], ['e1', 'maria', 'b']],
    ['the one that ended last, not the one that started last', [ended('long', 1, { ended: at(9) }), ended('later', 5), run('a', 6, agent), run('b', 7, agent)], ['long', 'b', 'a']],
    ['every own open run first', [run('o1', 1), run('o2', 2), run('o3', 3), ended('e4', 4), run('a', 5, agent)], ['o3', 'o2', 'o1']],
    ['an own open run, the last ended one and one of others', [run('long', 1), ended('e2', 2), ended('e3', 3), run('a', 5, agent), run('b', 6, agent)], ['long', 'e3', 'b']],
    ['all when there are three', [ended('e1', 1), ended('e2', 2), run('a', 3, agent)], ['e2', 'e1', 'a']],
  ])('has in view %s', (_, runs, ids) => {
    expect(inView(runs)).toEqual(ids)
    expect(inView(runs, true)).toHaveLength(runs.length)
  })
})

describe('the name of an entry', () => {
  const spaces = (title: string) => title.replaceAll('\u00a0', ' ')
  const settings = { bench: 'hot-plug', corner: 'hot', gen_wave: 'sine', gen_frequency_hz: 1e9 }
  const titles = (...runs: LabRun[]) => [...entryTitles(runEntries({ runs, results: [], dismissed: [], canRun: true }), (iso, { second }) => iso.slice(11, second ? 19 : 16)).values()].map(spaces)
  it('is the simulation alone while it is the only one of its name', () => {
    expect(titles(run('a', 2, { settings }), run('b', 1, { settings: { ...settings, gen_frequency_hz: 3.1e9 } }))).toEqual(['hot-plug, hot, sine 1 GHz', 'hot-plug, hot, sine 3.1 GHz'])
  })
  it('has the time of the start when there are two of one name, to the second if it has to be', () => {
    const louder = { ...settings, gen_amplitude: 2 }
    expect(titles(run('a', 2, { settings }), run('b', 1, { settings: louder }), run('c', 0))).toEqual(['hot-plug, hot, sine 1 GHz, 12:02', 'hot-plug, hot, sine 1 GHz, 12:01', 'c, nominal'])
    expect(titles(run('a', 2, { settings }), run('b', 1, { settings: louder, created: '2026-12-25T12:02:30Z' })))
      .toEqual(['hot-plug, hot, sine 1 GHz, 12:02:30', 'hot-plug, hot, sine 1 GHz, 12:02:00'])
  })
})

describe('a run ends with a result', () => {
  const base: Arrival = { isLastPressed: true, isTouched: false, isVisible: true, isViewedRevision: true, hasShownResult: true }
  it.each<[string, Partial<Arrival>, ReturnType<typeof onArrival>]>([
    ['the last press, nothing touched since', {}, 'show'],
    ['something in the result was used since', { isTouched: true }, 'list'],
    ['another run was pressed after it, or somebody else started it', { isLastPressed: false }, 'list'],
    ['another tab is open', { isVisible: false }, 'later'],
    ['another tab is open and the result was used', { isVisible: false, isTouched: true }, 'list'],
    ['another tab is open and somebody else started it', { isVisible: false, isLastPressed: false }, 'list'],
    ['another revision', { isViewedRevision: false }, 'list'],
    ['another revision, and nothing is shown', { isViewedRevision: false, hasShownResult: false }, 'list'],
    ['nothing is shown, whoever started it', { hasShownResult: false, isLastPressed: false, isTouched: true }, 'show'],
    ['nothing is shown and another tab is open', { hasShownResult: false, isLastPressed: false, isVisible: false }, 'later'],
  ])('%s', (_, situation, decision) => { expect(onArrival({ ...base, ...situation })).toBe(decision) })
})

describe('the estimate', () => {
  const needs = (needs_seconds: number | null, max_seconds: number | null = 600) => openRun({ needs_seconds, max_seconds })
  const first = nextEstimate(undefined, needs(500), 0)
  it('is renewed every 5 s at most, but at once with another limit', () => {
    expect(first).toMatchObject({ needsS: 500, isTooLong: false })
    expect(nextEstimate(first, needs(700), 4999)).toBe(first)
    expect(nextEstimate(first, needs(700), 5000)).toMatchObject({ needsS: 700, isTooLong: true })
    expect(nextEstimate(first, needs(700, 550), 10)).toMatchObject({ needsS: 700, isTooLong: true })
  })
  it('comes at once when there was none, and stays when the server has none for a moment', () => {
    expect(nextEstimate(nextEstimate(undefined, needs(null), 0), needs(500), 10).needsS).toBe(500)
    expect(nextEstimate(first, needs(null), 9000)).toBe(first)
  })
  it('warns until the limit is raised or the estimate is below 90 % of it', () => {
    const warned = nextEstimate(undefined, needs(601), 0)
    expect(warned.isTooLong).toBe(true)
    expect(nextEstimate(warned, needs(541), 5000).isTooLong).toBe(true)
    expect(nextEstimate(warned, needs(539), 5000).isTooLong).toBe(false)
    expect(nextEstimate(warned, needs(601, 1800), 10).isTooLong).toBe(false)
    expect(nextEstimate(undefined, needs(541), 0).isTooLong).toBe(false)
    expect(nextEstimate(undefined, needs(9999, null), 0).isTooLong).toBe(false)
  })
})

describe('the clock', () => {
  const start = nextClock(undefined, openRun({ seconds: 10 }), 1000)
  it('counts on and does not jump for the way of an answer', () => {
    expect(clockSeconds(start, 3000)).toBe(12)
    expect(nextClock(start, openRun({ seconds: 11.2 }), 3000)).toBe(start)
    expect(clockSeconds(nextClock(start, openRun({ seconds: 20 }), 3000), 3000)).toBe(20)
  })
  it('stands while the run waits, is paused or has no connection', () => {
    const paused = nextClock(start, openRun({ state: 'waiting', seconds: 12 }), 3000)
    expect(clockSeconds(paused, 9000)).toBe(12)
    expect(clockSeconds(nextClock(paused, openRun({ seconds: 12 }), 9000), 10_000)).toBe(13)
    expect(clockSeconds(stoppedClock(start, 3000), 9000)).toBe(12)
  })
})

describe('what is said aloud', () => {
  const texts = (more: Partial<LabRun>, needsS: number | null = null) =>
    runNews(openRun(more), nextEstimate(undefined, openRun({ ...more, needs_seconds: needsS }), 0)).map(({ text }) => text)
  it('names what happens to a run', () => {
    expect(texts({})).toEqual(['load-step, nominal is being simulated.'])
    expect(texts({ state: 'waiting', started: null })).toEqual(['load-step, nominal waits for its turn.'])
    expect(texts({}, 1430)).toEqual(['load-step, nominal is being simulated.', 'load-step, nominal needs about 25 minutes. The limit is 10 minutes.'])
    expect(texts({ state: 'stopped', seconds: 132 })).toEqual(['load-step, nominal: stopped after 2:12'])
    const text = (words: string) => texts({ state: 'limit', reason: { code: 'LIMIT', text: words } })
    expect(text('The 10 minute limit ended it.')).toEqual(['load-step, nominal: the 10 minute limit ended it.'])
    expect(text('SPICE failed.')).toEqual(['load-step, nominal: SPICE failed.'])
  })
  it('says nothing about a pause, a check of the result or a stored result', () => {
    expect(texts({ state: 'waiting' })).toEqual([])
    expect(texts({ progress: 1 }, 1430)).toEqual(['load-step, nominal is being simulated.'])
    expect(texts({ state: 'done', result: 'x' })).toEqual([])
  })
})

describe('the focus after its control is gone', () => {
  const lost = { id: 'b' as string | null, action: 'stop', hasAction: false, before: ['a', 'b', 'c'], after: ['a', 'b', 'c'], results: new Map<string, string>(), successors: new Map<string, string>() }
  it.each<[string, Partial<typeof lost>, ReturnType<typeof focusAfter>]>([
    ['Stop, then ended: the entry itself', {}, { kind: 'entry', id: 'b' }],
    ['Allow: Stop of the same entry', { action: 'raise' }, { kind: 'action', id: 'b', action: 'stop' }],
    ['an entry that has moved: the same button', { hasAction: true, after: ['b', 'a', 'c'] }, { kind: 'action', id: 'b', action: 'stop' }],
    ['Dismiss all, with entries left: the title', { id: null, after: ['a'] }, { kind: 'title' }],
    ['Dismiss all: the results', { id: null, after: [] }, { kind: 'results' }],
    ['Run again: the new entry', { action: 'again', after: ['n', 'a', 'c'], successors: new Map([['b', 'n']]) }, { kind: 'entry', id: 'n' }],
    ['Run again that was done at once: its row', { after: ['a', 'c'], successors: new Map([['b', 'n']]), results: new Map([['n', 'r']]) }, { kind: 'result', id: 'r' }],
    ['a result: its row', { after: ['a', 'c'], results: new Map([['b', 'r']]) }, { kind: 'result', id: 'r' }],
    ['Dismiss: the next entry', { action: 'dismiss', after: ['a', 'c'] }, { kind: 'entry', id: 'c' }],
    ['Dismiss of the last one: the title', { action: 'dismiss', after: ['a'] }, { kind: 'title' }],
    ['Dismiss of the only one: the results', { action: 'dismiss', after: [] }, { kind: 'results' }],
  ])('%s', (_, situation, target) => { expect(focusAfter({ ...lost, ...situation })).toEqual(target) })
})

it.each([
  ['the number as it was', { text: '10', openedS: 600, presentS: 600 }, false],
  ['a rounded number that nobody typed', { text: '10.4', openedS: 625, presentS: 625 }, false],
  ['another number', { text: '30', openedS: 600, presentS: 600 }, true],
  ['the number as it was, after somebody else has changed the limit', { text: '10', openedS: 600, presentS: 1800 }, true],
])('Save has something to send for %s: %j', (_, form, isChanged) => { expect(isLimitChanged(form)).toBe(isChanged) })

it('makes ids of 32 hex digits', () => {
  expect(newRunId()).toMatch(/^[0-9a-f]{32}$/)
  expect(newRunId()).not.toBe(newRunId())
})

describe('runs of the chip', () => {
  const chip = (id: string, minute: number, { firmware, ...more }: Parameters<typeof chipRun>[0] = {}) => chipRun({ id, created: at(minute), ...more, firmware: { run: id, ...firmware } })
  const live = (id: string, minute: number) => chip(id, minute, { mine: false, firmware: { kind: 'live' } })
  it('has only open ones, the live view after one’s own that work', () => {
    const runs = [chip('own', 1), live('live', 9), chip('waits', 8, { state: 'waiting', started: null }), chip('agent', 7, agent), chip('ended', 6, { state: 'stopped' }), chip('done', 5, { state: 'done' })]
    expect(firmwareEntries(runs, true).map(({ run: { id }, kind }) => `${id} ${kind}`)).toEqual(['own own', 'live live', 'waits own', 'agent other'])
    expect(firmwareEntries(runs, false).map(({ kind }) => kind)).toEqual(['live', 'other', 'other', 'other'])
  })
  it('keeps the live view in sight', () => {
    const entries = firmwareEntries([live('live', 1), ...[2, 3, 4].map(minute => chip(`a${minute}`, minute, agent))], true)
    expect(visibleEntries(entries, false).map(({ run: { id } }) => id)).toEqual(['live', 'a4', 'a3'])
  })
  it('are named by their chip time or scenario, and by their start if two are called the same', () => {
    const titles = (...runs: ReturnType<typeof chip>[]) => [...entryTitles(firmwareEntries(runs, true), iso => iso.slice(11, 16)).values()]
    expect(titles(chip('a', 2), chip('b', 1, { firmware: { kind: 'experiment', scenario: 'long-soak' } }))).toEqual(['Recorded start, 1200 s', 'Experiment, long-soak'])
    expect(titles(chip('a', 2), chip('b', 1))).toEqual(['Recorded start, 1200 s, 12:02', 'Recorded start, 1200 s, 12:01'])
  })
  const says = (run: Parameters<typeof chipRun>[0], needsS: number | null = null) =>
    runNews(chipRun(run), nextEstimate(undefined, chipRun({ ...run, needs_seconds: needsS }), 0)).map(({ text }) => text)
  it('say what happens to them', () => {
    expect(says({})).toEqual(['Recorded start, 1200 s, is being emulated.'])
    expect(says({}, 1430)[1]).toBe('Recorded start, 1200 s, needs about 25 minutes. The limit is 10 minutes.')
    expect(says({ firmware: { kind: 'qualification', scenario: 'door-opens' } })).toEqual(['door-opens is being emulated.'])
    const waits = { state: 'waiting' as const, started: null }
    expect(says({ ...waits, waits_for: 'emulator' })).toEqual(['Recorded start, 1200 s, waits for a free emulator.'])
    expect(says({ ...waits, waits_for: 'turn' })).toEqual(['Recorded start, 1200 s, waits for its turn.'])
    expect(says(waits)).toEqual([])
    expect(says({ state: 'done' })).toEqual(['Recorded start, 1200 s, is done.'])
    expect(says({ state: 'limit', reason: { code: 'LIMIT', text: 'The 10 minute limit ended it.' } })).toEqual(['Recorded start, 1200 s: the 10 minute limit ended it.'])
  })
  it('speak of a live view only near its end', () => {
    const on = { firmware: { kind: 'live' as const } }
    expect(says({ ...on, seconds: 479 })).toEqual([])
    expect(says({ ...on, seconds: 481 })).toEqual(['U1 switches off in less than 2 minutes. The limit is 10 minutes.'])
    expect(says({ ...on, state: 'stopped', reason: { code: 'STOPPED', text: 'Switched off after 4:12.' } })).toEqual([])
  })
})
