import { afterEach, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { testView } from './fieldTestView'
import { createRunChoice, showRunIn, SimulationRuns, SimulationValue } from './SimulationRuns'
import type { FieldRun } from './useFieldView'
import { createTestPage, FakeNode } from './reactTestPage'

let mountedRoot: Root | undefined
afterEach(async () => {
  if (mountedRoot) await act(async () => { mountedRoot?.unmount() })
  mountedRoot = undefined
  Reflect.deleteProperty(FakeNode.prototype, 'options')
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

const run = (id: string, fields: FieldRun['fields'], fail = 0): FieldRun => ({
  id, revision: 'v1', created: '2026-01-01T12:00:00Z', settings: { bench: 'same' }, checks: { pass: 0, fail, unknown: 0 }, fields,
})

it('selects a run from the mounted picker', async () => {
  const page = createTestPage()
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.defineProperty(FakeNode.prototype, 'options', { configurable: true, get() { return this.all().filter((node: FakeNode) => node.nodeName === 'OPTION') } })
  const picked = run('r2', 'ready')
  const pickRun = vi.fn()
  const setShownIn = vi.fn()
  mountedRoot = createRoot(page.place as unknown as Element)
  await act(async () => { mountedRoot!.render(<SimulationRuns field={testView({ runs: [picked], pickRun, setShownIn })} revision="v1" tab="3D" canRun onOpenLab={() => {}} />) })
  const select = page.place.all().find(node => node.nodeName === 'SELECT')!
  await act(async () => { select.handlers.onPointerDown(); select.handlers.onChange({ target: { value: 'r2' } }) })
  expect(pickRun).toHaveBeenCalledWith(picked)
  expect(setShownIn).toHaveBeenCalledWith('3D', true)
})

it('identifies a diagnostic run in the picker and folded value', () => {
  const diagnostic = { ...run('r1', 'ready'), purpose: 'diagnostic' as const }
  const field = testView({ runs: [diagnostic], shownRun: diagnostic })
  const html = renderToStaticMarkup(<SimulationRuns field={field} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)
  expect(html).toContain('same, Diagnostic')
  expect(html).toContain('data-variant="tag">Diagnostic')
  expect(renderToStaticMarkup(<SimulationValue field={field} />)).toContain('data-variant="tag">Diagnostic')
})

it('offers a placeholder without a result', () => {
  const html = renderToStaticMarkup(<SimulationRuns field={testView({ result: null })} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)
  expect(html).toContain('Choose a simulation')
})

it('groups runs and distinguishes equal titles', () => {
  const field = testView({ runs: [run('r1', 'ready'), run('r2', 'failed'), run('r3', 'none')] })
  const html = renderToStaticMarkup(<SimulationRuns field={field} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)
  expect(html).toContain('Fields ready')
  expect(html).toContain('Fields not available')
  expect(html).toContain('No fields yet')
  expect(html).toContain(new Date('2026-01-01T12:00:00Z').toLocaleString())
  expect(html).not.toContain('simulation-status')
})

it('shows failed checks and field status in the folded value', () => {
  const field = testView({ runs: [run('r1', 'failed', 1)], state: 'failed' })
  const html = renderToStaticMarkup(<SimulationValue field={field} />)
  expect(html).toContain('1 fail')
  expect(html).toContain('Fields failed')
  expect(renderToStaticMarkup(<SimulationRuns field={field} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)).toContain('simulation-status')
})

it('says in the list which runs have a problem, before one is chosen', () => {
  const unknown = { ...run('r3', 'none'), checks: { pass: 4, fail: 0, unknown: 2 } }
  const field = testView({ runs: [{ ...run('r1', 'ready'), settings: { bench: 'good' } }, { ...run('r2', 'ready', 1), settings: { bench: 'bad' } }, { ...unknown, settings: { bench: 'open' } }] })
  const html = renderToStaticMarkup(<SimulationRuns field={field} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)
  expect([...html.matchAll(/<option[^>]*>([^<]*)</g)].map(match => match[1])).toEqual(['good', 'bad, 1 fail', 'open, 2 not verified'])
})

it('keeps the failed check of a run of another revision in the folded value and in the list', () => {
  const result = { ...testView().result!, revision: 'old' }
  const field = testView({ result, runs: [], shownRun: { ...run('r1', 'ready', 1), revision: 'old' } })
  expect(renderToStaticMarkup(<SimulationValue field={field} />)).toContain('1 fail')
  const html = renderToStaticMarkup(<SimulationRuns field={field} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)
  expect(html).toContain('load-step, nominal, 1 fail')
  expect(html).toContain('data-status="fail"')
})

it('keeps the listed ready group without a status flash while state is unknown', () => {
  const field = testView({ runs: [run('r1', 'ready')], state: null })
  const html = renderToStaticMarkup(<SimulationRuns field={field} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)
  expect(html).toContain('label="Fields ready"')
  expect(html).not.toContain('simulation-status')
})

it('offers retry when ready fields could not be loaded', () => {
  const field = testView({ runs: [run('r1', 'ready')], dataFailed: true })
  const html = renderToStaticMarkup(<SimulationRuns field={field} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)
  expect(html).toContain('simulation-status')
  expect(html).toContain('Try again')
})

it('says it is checking, and offers no calculation, before the first answer', () => {
  const field = testView({ runs: [run('r1', 'none')], state: null })
  const html = renderToStaticMarkup(<SimulationRuns field={field} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)
  expect(html).toContain('Checking for fields…')
  expect(html).not.toContain('Calculate fields')
})

it('shows a picked run where it was chosen, with the results on there', () => {
  const pickRun = vi.fn()
  const setShownIn = vi.fn()
  const picked = run('r2', 'ready')
  showRunIn(testView({ runs: [picked], pickRun, setShownIn }), '3D', picked)
  expect(pickRun).toHaveBeenCalledWith(picked)
  expect(setShownIn).toHaveBeenCalledWith('3D', true)
})

it('shows nothing when the page went to another revision while the keyboard rested', () => {
  const pickRun = vi.fn()
  const setShownIn = vi.fn()
  showRunIn(testView({ runs: [run('new', 'none')], pickRun, setShownIn }), '3D', run('of the old revision', 'none'))
  expect(pickRun).not.toHaveBeenCalled()
  expect(setShownIn).not.toHaveBeenCalled()
})

it('places a displayed result from another revision in its own group', () => {
  const field = testView({ result: { ...testView().result!, revision: 'old' }, runs: [] })
  const html = renderToStaticMarkup(<SimulationRuns field={field} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)
  expect(html).toContain('label="Another revision"')
  expect(html).toContain('load-step, nominal')
})

it('puts a missing displayed result first without reordering the list', () => {
  const field = testView({ runs: [run('r2', 'ready'), run('r3', 'ready')] })
  const html = renderToStaticMarkup(<SimulationRuns field={field} revision="v1" tab="PCB" canRun onOpenLab={() => {}} />)
  expect(html.indexOf('value="r1"')).toBeLessThan(html.indexOf('value="r2"'))
  expect(html.indexOf('value="r2"')).toBeLessThan(html.indexOf('value="r3"'))
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('commits pointer choices at once, keyboard choices after rest or blur', () => {
  vi.useFakeTimers()
  const picked = vi.fn()
  const choice = createRunChoice(picked)
  const first = run('r1', 'ready'), second = run('r2', 'none')
  choice.choose(first, false)
  expect(picked).toHaveBeenCalledWith(first)
  choice.choose(first, true)
  vi.advanceTimersByTime(300)
  choice.choose(second, true)
  vi.advanceTimersByTime(399)
  expect(picked).toHaveBeenCalledTimes(1)
  vi.advanceTimersByTime(1)
  expect(picked).toHaveBeenLastCalledWith(second)
  choice.choose(first, true)
  choice.commit()
  expect(picked).toHaveBeenLastCalledWith(first)
  choice.cancel()
})
