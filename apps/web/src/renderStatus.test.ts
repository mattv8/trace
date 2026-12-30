import { createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import { hasRenderNotice, RenderNotice, UpdateRendersButton } from './RenderStatus.tsx'
import type { RenderNoticeProps } from './RenderStatus.tsx'
import { createTestPage, fakePage } from './reactTestPage'
import { needsRender, renderState, updateRendersTitle } from './renderStatus'
import type { RenderState } from './renderStatus'
import type { Job, Project } from './types'

const job = (overrides: Partial<Job> = {}): Job => ({
  id: 'job', revision: 'current', kind: 'preview', status: 'ready',
  files: ['schematic.svg'], findings: [], ...overrides,
})
const project = (jobs: Job[] = [], overrides: Partial<Project> = {}): Project => ({
  name: 'project', revision: 'current', history: ['current'], jobs, findings: [],
  design: { name: 'design', width: 1, height: 1, layers: 2, components: [] },
  ...overrides,
})
const notice = (props: Partial<RenderNoticeProps> = {}): RenderNoticeProps => ({
  state: 'ready', actionNotice: null, unreachable: false, ...props,
})
const noticeHtml = (props: RenderNoticeProps) => renderToStaticMarkup(createElement(RenderNotice, props))
const buttonHtml = (state: RenderState, overrides: { starting?: boolean; enabled?: boolean; visible?: boolean } = {}) =>
  renderToStaticMarkup(createElement(UpdateRendersButton, { state, starting: false, enabled: true, onRun: () => {}, ...overrides }))

describe('mounted render status', () => {
  const { globals, place, someTasks } = createTestPage()
  let root: Root
  beforeEach(() => {
    for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
    fakePage.activeElement = null
    root = createRoot(place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await someTasks(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

  test.each([null, 'Review checks'])('announces completion with action notice %s and no checks link', async actionNotice => {
    const show = (state: RenderState) => root.render(createElement(RenderNotice, notice({ state, actionNotice, announceUpdated: true })))
    show('queued')
    await someTasks()
    expect(place.text).toBe('Renders queued')
    show('ready')
    await someTasks()
    expect(place.text).toBe('Renders updated')
  })

  test('announces completion alongside the checks link and persists across ready re-renders', async () => {
    const show = (state: RenderState, actionNotice: string | null) =>
      root.render(createElement(RenderNotice, notice({ state, actionNotice, onChecks: () => {}, announceUpdated: true })))
    show('running', '1 blocker')
    await someTasks()
    expect(place.text).toBe('Rendering')
    show('ready', '1 blocker')
    await someTasks()
    expect(place.text).toBe('1 blockerRenders updated')
    show('ready', '1 blocker')
    await someTasks()
    expect(place.text).toBe('1 blockerRenders updated')
    show('outdated', '1 blocker')
    await someTasks()
    expect(place.text).toBe('')
  })

  test.each([[false, 'revision-picker'], [true, 'menu-trigger']] as const)('restores focus when hidden (mobile: %s)', async (mobile, targetId) => {
    const focus = vi.fn()
    const getElementById = vi.fn((id: string) => id === targetId ? { focus } : null)
    vi.stubGlobal('document', { ...fakePage, getElementById })
    vi.stubGlobal('window', { ...globals.window, matchMedia: () => ({ matches: mobile }) })
    const show = (visible: boolean) => root.render(createElement(UpdateRendersButton, { state: 'outdated', starting: false, enabled: true, visible, onRun: () => {} }))
    show(true)
    await someTasks()
    place.all().find(node => node.nodeName === 'BUTTON')!.handlers.onFocus()
    show(false)
    await someTasks()
    expect(getElementById).toHaveBeenCalledWith(targetId)
    expect(focus).toHaveBeenCalledOnce()
  })

  test('ignores clicks while inactive or updating', async () => {
    const onRun = vi.fn()
    const show = async (state: RenderState, enabled: boolean, starting = false) => {
      root.render(createElement(UpdateRendersButton, { state, starting, enabled, onRun }))
      await someTasks()
      place.all().find(node => node.nodeName === 'BUTTON')!.handlers.onClick()
    }
    await show('outdated', true)
    await show('outdated', false)
    await show('outdated', true, true)
    await show('queued', true)
    await show('running', true)
    expect(onRun).toHaveBeenCalledOnce()
  })
})

test('describes update render availability', () => {
  const base = { name: 'board', canWrite: true, historicalRevision: false, unreachable: false }
  expect(updateRendersTitle({ ...base, canWrite: false })).toBe('Viewers cannot update renders')
  expect(updateRendersTitle({ ...base, historicalRevision: true })).toBe('Return to the latest revision to update renders')
  expect(updateRendersTitle({ ...base, unreachable: true })).toBe('Can’t reach server')
  expect(updateRendersTitle(base)).toBe('Render the latest revision of board')
  expect(updateRendersTitle({ ...base, name: '' })).toBeUndefined()
})

describe('render state', () => {
  test('handles missing projects, current previews, and revision history', () => {
    expect(renderState(null)).toBe('idle')
    expect(renderState(project())).toBe('missing')
    expect(renderState(project([job()]))).toBe('ready')
    expect(renderState(project([job({ revision: 'old' })]))).toBe('outdated')
    expect(renderState(project([job({ revision: 'old' })], { history: ['newest', 'current'] }))).toBe('idle')
    expect(renderState(project([], { history: ['newest', 'current'] }))).toBe('idle')
  })

  test.each(['queued', 'running'] as const)('reports %s for the newest current preview', status => {
    expect(renderState(project([job({ status }), job()]))).toBe(status)
  })

  test('ignores newer non-preview jobs and older preview revisions', () => {
    expect(renderState(project([job({ kind: 'checks', status: 'running' }), job({ kind: 'manufacturing', status: 'queued' }), job()]))).toBe('ready')
    expect(renderState(project([job({ revision: 'old', status: 'running' }), job()]))).toBe('ready')
  })

  test('requires a render file and treats failed jobs with findings as ready', () => {
    const finding = { severity: 'error' as const, code: 'x', message: 'problem' }
    for (const file of ['schematic.svg', 'pcb.svg', 'board.glb', 'top.png']) {
      expect(renderState(project([job({ files: [file] })]))).toBe('ready')
    }
    expect(renderState(project([job({ status: 'partial', files: ['report.json'], findings: [finding] })]))).toBe('failed')
    expect(renderState(project([job({ status: 'failed', findings: [] })]))).toBe('failed')
    expect(renderState(project([job({ status: 'failed', findings: [finding] })]))).toBe('ready')
  })

  test.each([
    ['idle', false], ['ready', false], ['missing', true], ['outdated', true],
    ['queued', false], ['running', false], ['failed', true],
  ] as const)('needsRender(%s) is %s', (state, expected) => {
    expect(needsRender(state)).toBe(expected)
  })
})

describe('render notice', () => {
  test('reports visible notices and omits invisible ones', () => {
    expect(hasRenderNotice(notice({ state: 'failed' }))).toBe(true)
    for (const state of ['idle', 'ready', 'queued', 'running', 'missing', 'outdated'] as const) expect(hasRenderNotice(notice({ state }))).toBe(false)
    expect(noticeHtml(notice())).toBe('')
    expect(noticeHtml(notice({ state: 'missing' }))).toBe('')
    expect(noticeHtml(notice({ state: 'outdated' }))).toBe('')
    expect(noticeHtml(notice({ state: 'failed' }))).toContain('Render stopped')
    expect(noticeHtml(notice({ state: 'queued' }))).toContain('<span class="sr-only">Renders queued</span>')
    expect(noticeHtml(notice({ state: 'running' }))).toContain('<span class="sr-only">Rendering</span>')
  })

  test('unreachable takes precedence over every state', () => {
    const props = notice({ state: 'failed', unreachable: true, onChecks: () => {} })
    expect(hasRenderNotice(props)).toBe(true)
    expect(noticeHtml(props)).toContain('status-dot error')
    expect(noticeHtml(props)).toContain('Can’t reach server')
    expect(noticeHtml(props)).not.toContain('Render failed')
  })

  test('links a failed render to Checks only when they are available', () => {
    const onChecks = () => {}
    expect(noticeHtml(notice({ state: 'failed', onChecks }))).toContain('View checks</button>')
    expect(noticeHtml(notice({ state: 'failed' }))).not.toContain('<button')
  })

  test('shows the action notice as a link to Checks', () => {
    const onChecks = () => {}
    const props = notice({ actionNotice: '2 items need review', onChecks })
    expect(hasRenderNotice(props)).toBe(true)
    expect(noticeHtml(props)).toBe('<span class="render-notice"><button class="btn" data-variant="link">2 items need review</button></span>')
  })

  test.each([
    ['is null', { actionNotice: null, onChecks: () => {} }],
    ['is empty', { actionNotice: '', onChecks: () => {} }],
    ['has no way to Checks', { actionNotice: '2 items need review' }],
  ])('shows nothing when the action notice %s', (_, overrides) => {
    const props = notice(overrides)
    expect(hasRenderNotice(props)).toBe(false)
    expect(noticeHtml(props)).toBe('')
  })

  test('keeps other render states ahead of the action notice', () => {
    const props = notice({ state: 'outdated', actionNotice: '2 items need review', onChecks: () => {} })
    expect(noticeHtml(props)).not.toContain('Renders out of date')
    expect(noticeHtml(props)).not.toContain('2 items need review')
  })
})

describe('update renders button', () => {
  test('shows the enabled tooltip without changing the label', () => {
    const html = renderToStaticMarkup(createElement(UpdateRendersButton, {
      state: 'outdated', starting: false, enabled: true,
      title: 'Render the latest revision of led-circuit', onRun: () => {},
    }))
    expect(html).toContain('title="Render the latest revision of led-circuit"')
    expect(html).toContain('>Update renders</button>')
  })

  test('uses the app bar chip and stays focusable when inactive', () => {
    for (const state of ['missing', 'outdated', 'failed'] as const) {
      expect(buttonHtml(state)).toContain('class="app-bar-update"')
      expect(buttonHtml(state)).toContain('aria-disabled="false"')
      expect(buttonHtml(state, { enabled: false })).toContain('aria-disabled="true"')
    }
    expect(buttonHtml('ready')).not.toContain('data-variant=')
    expect(buttonHtml('idle')).not.toContain('<svg')
    expect(buttonHtml('missing', { visible: false })).toBe('')
    expect(buttonHtml('missing', { enabled: false })).not.toMatch(/ disabled[=> ]/)
  })

  test('shows loading labels and spinners', () => {
    expect(buttonHtml('queued')).toContain('Queued…')
    expect(buttonHtml('running')).toContain('Rendering…')
    expect(buttonHtml('failed', { starting: true })).toContain('Queued…')
    for (const html of [buttonHtml('queued'), buttonHtml('running'), buttonHtml('failed', { starting: true })]) {
      expect(html).toContain('class="spinner"')
      expect(html).toContain('aria-disabled="true"')
    }
    expect(buttonHtml('ready')).toContain('Update renders')
  })

})
