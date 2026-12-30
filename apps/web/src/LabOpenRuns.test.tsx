import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import type { LabFirmwareRun, LabRun } from './lab'
import { LabLimit } from './LabLimit'
import { LabOpenRuns } from './LabOpenRuns.tsx'
import type { LabOpenRunsProps } from './LabOpenRuns.tsx'
import { firmwareEntries, nextEstimate, runEntries } from './labOpenRuns'
import { chipRun, openRun } from './labOpenRunsTestRuns'

const reached = { axis: 's', value: 0.0042, end: 0.01 }
function render(runs: LabRun[], more: Partial<Omit<LabOpenRunsProps, 'state'>> & { state?: Partial<LabOpenRunsProps['state']> } = {}) {
  const canRun = more.canRun ?? true
  const session = { stop: vi.fn(), raise: vi.fn(), again: vi.fn(), dismiss: vi.fn(), showUnstored: vi.fn(), clockNow: () => 132.4 }
  const state = {
    estimates: new Map(runs.map(run => [run.id, nextEstimate(undefined, run, 0)])), stopping: new Set<string>(), isOffline: false, limitS: 600, starting: null,
    focusRequest: null, lastStarted: '', becameResult: new Map(), successors: new Map(), ...more.state,
  }
  return renderToStaticMarkup(<LabOpenRuns revisionMeta={{ history: ['r1', '0123456789abcdef'], revision_created_at: { '0123456789abcdef': null } }} session={session} entries={more.entries ?? runEntries({ runs, results: [], dismissed: [], canRun })} revision="r1" isCurrentRevision={id => id === 'r1'} {...more} canRun={canRun} state={state} />)
}
const text = (html: string) => html.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim()

describe('LabOpenRuns', () => {
  it('is not there without entries', () => { expect(render([])).toBe('') })
  it('shows an own run with place, bar, estimate and Stop', () => {
    const html = render([openRun({ progress: 0.42, reached, needs_seconds: 315 })])
    expect(text(html)).toBe('Runs load-step, nominal Stop Simulating… 2:12 4.2 of 10 ms About 6 minutes in all.')
    expect(html).toContain('data-run-kind="own" data-run-state="running" tabindex="-1"')
    expect(html).toContain('aria-label="Progress of load-step, nominal" aria-valuetext="4.2 of 10 ms"')
    expect(html).toContain('aria-label="Stop load-step, nominal"')
    expect(html).not.toContain('spinner')
  })
  it('offers more time when the estimate does not fit', () => {
    const html = render([openRun({ progress: 0.11, reached, needs_seconds: 1430 })])
    expect(html).toContain('data-status="warning">Needs about 25 minutes, limit 10 minutes.')
    expect(html).toContain('data-run-action="raise">Allow 30 minutes</button>')
  })
  it('keeps the place of the bar and the button that is stopping', () => {
    const run = openRun()
    const html = render([run], { state: { stopping: new Set([run.id]) } })
    expect(html).toContain('<span class="lab-open-run-bar"></span>')
    expect(html).toMatch(/data-run-action="stop"[^>]*aria-disabled="true"/)
    expect(text(html)).toContain('Stopping…')
  })
  it('folds the runs of others, and says whose they are', () => {
    const html = render([openRun({ mine: false, by: 'Maria Weber', source: 'agent', progress: 0.42, reached })])
    expect(text(html)).toBe('Runs load-step, nominal 4.2 of 10 ms From an agent, Maria Weber 2:12 Limit 10 minutes. Stop')
    expect(html).toContain('<details><summary>')
  })
  it('marks a folded run whose limit is too low, and one that waits', () => {
    const agent = { source: 'agent' as const }
    expect(render([openRun({ ...agent, progress: 0.1, reached, needs_seconds: 1430 })])).toContain('data-status="warning">Limit too low')
    expect(text(render([openRun({ ...agent, state: 'waiting', started: null })]))).toContain('nominal Waiting From an agent')
  })
  it('gives a viewer neither Stop nor Allow', () => {
    const html = render([openRun({ progress: 0.11, reached, needs_seconds: 1430 })], { canRun: false })
    expect(html).toContain('Needs about 25 minutes')
    expect(html).not.toContain('data-run-action')
  })
  it('names another revision, and offers no second run for it', () => {
    const revision = '0123456789abcdef'
    expect(render([openRun({ revision })])).toContain('<span class="mono">Rev. 1</span> (Creation time unavailable)')
    expect(render([openRun({ revision })])).not.toContain('0123456789ab')
    expect(render([openRun({ revision, state: 'stopped' })])).not.toContain('data-run-action="again"')
  })
  it('shows an ended run with its reason, Dismiss and what can be done', () => {
    const html = render([openRun({ state: 'limit', ended: '2026-12-25T12:10:00Z', needs_seconds: 1430, reason: { code: 'LIMIT', text: 'The 10 minute limit ended it.' } })])
    expect(text(html)).toBe('Runs load-step, nominal Time limit The 10 minute limit ended it. Run again with 30 minutes')
    expect(html).toContain('data-run-state="ended"')
    expect(html).toContain('aria-label="Dismiss load-step, nominal"')
  })
  it('gives a stopped run two lines', () => {
    const html = render([openRun({ state: 'stopped', ended: '2026-12-25T12:10:00Z', progress: 0.42, reached })])
    expect(text(html)).toBe('Runs load-step, nominal Stopped at 4.2 of 10 ms Run again')
    expect(html).toContain('data-variant="link" data-run-action="again" aria-label="Run again: load-step, nominal"')
    expect(html).not.toContain('lab-open-run-note')
  })
  it('offers Dismiss all from three ended runs on', () => {
    const endedRuns = (count: number) => Array.from({ length: count }, (_, index) => openRun({ id: String(index), state: 'stopped', settings: { bench: String(index) } }))
    expect(render(endedRuns(3))).toContain('id="lab-open-runs-dismiss"')
    expect(render([...endedRuns(2), openRun()])).not.toContain('lab-open-runs-dismiss')
  })
  it('names entries of one name by their start, also in their buttons', () => {
    const html = render([openRun({ id: 'x', settings: { bench: 'a', v: 1 } }), openRun({ id: 'y', settings: { bench: 'a', v: 2 }, created: '2026-12-25T12:01:00Z' })])
    const names = [...html.matchAll(/aria-label="Stop (.*?)"/g)].map(([, name]) => name)
    expect(names).toHaveLength(2)
    expect(names[0]).toMatch(/^a, \d/)
    expect(new Set(names).size).toBe(2)
    for (const name of names) expect(html).toContain(`lab-open-run-name">${name}<`)
  })
  it('shows three and folds the rest', () => {
    const many = Array.from({ length: 7 }, (_, index) => openRun({ id: String(index), source: 'agent' }))
    const html = render(many)
    expect(html.match(/<li /g)).toHaveLength(3)
    expect(html).toContain('aria-expanded="false">Show 4 more</button>')
    expect(render(many.slice(0, 3))).not.toContain('lab-open-runs-more')
  })
})

describe('LabOpenRuns with runs of the chip', () => {
  const place = { progress: 0.34, reached: { axis: 's', value: 412, end: 1200 } }
  const chip = (run: LabFirmwareRun, { canRun = true, ...firmware }: Partial<NonNullable<LabOpenRunsProps['firmware']>> & { canRun?: boolean } = {}) => render([], {
    entries: firmwareEntries([run], canRun), canRun, state: { estimates: new Map([[run.id, nextEstimate(undefined, run, 0)]]) },
    firmware: { shown: 'one', onShow: vi.fn(), places: 7, namesDevice: false, liveBadge: () => ({ word: 'On', tone: 'info' }), ...firmware },
  })
  it('shows an own one whose name opens its record', () => {
    const html = chip(chipRun({ ...place, needs_seconds: 400 }))
    expect(text(html)).toBe('In progress Recorded start, 1200 s Stop Emulating… 2:12 Chip time 412 of 1200 s About 7 minutes in all.')
    expect(html).toContain('data-variant="link" data-firmware-run="one" aria-current="true">Recorded start, 1200 s</button>')
    expect(html).toContain('aria-valuetext="Chip time 412 of 1200 s"')
    expect(html).toContain('aria-label="Stop Recorded start, 1200 s"')
    expect(chip(chipRun(place), { shown: 'other' })).not.toContain('aria-current')
  })
  it('names the device where there are several, and another revision', () => {
    expect(text(chip(chipRun({ revision: '0123456789abcdef' }), { namesDevice: true }))).toContain('Recorded start, 1200 s U1 Rev. 1 (Creation time unavailable) Stop')
  })
  it('folds those of others, with the share beside the name and the record behind a link', () => {
    const html = chip(chipRun({ ...place, source: 'agent', mine: false, by: 'Maria Weber' }))
    expect(text(html)).toBe('In progress Recorded start, 1200 s 34 % From an agent, Maria Weber 2:12 Chip time 412 of 1200 s Limit 10 minutes. Stop Show record')
    expect(html.match(/data-firmware-run="one"/g)).toHaveLength(1)
  })
  it('says once what one of others waits for', () => {
    expect(text(chip(chipRun({ source: 'agent', state: 'waiting', started: null, waits_for: 'emulator' })))).toContain('Waiting From an agent Waiting for a free emulator. The time limit has not started. Stop Show record')
  })
  it('leaves a viewer only the record', () => {
    const html = chip(chipRun({ ...place, needs_seconds: 1430 }), { canRun: false })
    expect([...html.matchAll(/data-run-action="(.*?)"/g)].map(([, action]) => action)).toEqual(['show'])
  })
  it('has one line for a live view', () => {
    const html = chip(chipRun({ firmware: { kind: 'live' } }))
    expect(text(html)).toBe('In progress Power-on session On')
    expect(html).toContain('data-run-kind="live"')
    expect(html).not.toContain('data-run-action')
  })
  it('says whose a live view is, unless it is this person\'s own', () => {
    expect(text(chip(chipRun({ mine: false, by: 'Anna Berg', firmware: { kind: 'live' } })))).toBe('In progress Power-on session From Anna Berg On')
  })
  it('says that a run of others is paused, instead of a clock that stands still', () => {
    const paused = { ...place, mine: false, by: 'Maria Weber', state: 'waiting' as const }
    expect(text(chip(chipRun(paused)))).toContain('34 % From Maria Weber Paused Chip time')
    expect(text(chip(chipRun(paused)))).not.toContain('2:12')
    expect(text(chip(chipRun({ ...paused, state: 'running' })))).toContain('From Maria Weber 2:12')
  })
  it('switches off a live view whose device has no power bar, and says there what went wrong', () => {
    const live = chipRun({ firmware: { kind: 'live' } })
    const absent = { run: 'one', power: { label: 'Power off' as const, disabled: false }, problem: '', onPowerOff: vi.fn() }
    const html = chip(live, { namesDevice: true, absent })
    expect(text(html)).toBe('In progress Power-on session U1 On Power off')
    expect(html).toContain('data-run-action="power" aria-label="Power off Power-on session, U1"')
    expect(chip(live, { absent: { ...absent, power: { label: 'Power off', disabled: true } } })).toMatch(/data-run-action="power"[^>]*aria-disabled="true"/)
    expect(chip(live, { absent: { ...absent, problem: 'Connection lost. Try again.' } })).toMatch(/role="alert"[^>]*>Connection lost/)
    expect(chip(live, { absent: { ...absent, run: 'other' } })).not.toContain('data-run-action')
  })
})

describe('LabLimit', () => {
  const limit = (more: object = {}) => renderToStaticMarkup(<LabLimit limitS={600} canChange isChanging={false} onChanging={vi.fn()} onSave={vi.fn()} {...more} />)
  it('says the limit, with Change for members only', () => {
    expect(limit()).toContain('<span>Time limit: 10 minutes</span>')
    expect(limit()).toContain('aria-label="Change the time limit"')
    expect(limit({ canChange: false })).not.toContain('button')
  })
  it('keeps its line while the limit is unknown', () => {
    expect(limit({ limitS: null, isChanging: true })).toBe('<p id="lab-limit" class="lab-limit"></p>')
  })
  it('has input and Save in a form of their own', () => {
    const html = limit({ isChanging: true })
    expect(html.match(/form="lab-limit-form"/g)).toHaveLength(2)
    expect(html).toContain('value="10"')
    expect(html).toContain('inputMode="decimal"')
  })
})
