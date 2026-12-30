import { renderToStaticMarkup } from 'react-dom/server'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ProjectHome } from './ProjectHome.tsx'
import { createTestPage, fakePage, FakeNode } from './reactTestPage'
import type { ProjectSummary } from './types'

const load = async () => new Blob()
const project: ProjectSummary = { name: 'board / one', revision: 'r' }

describe('ProjectHome', () => {
  it('links each supplied project once with an encoded destination', () => {
    const html = renderToStaticMarkup(<ProjectHome projects={[project]} load={load} focusName="" />)
    expect(html.match(/<a /g)).toHaveLength(1)
    expect(html).toContain('href="#/projects/board%20%2F%20one"')
    expect(html).toContain('1 project, most recently modified first')
    expect(html).toContain('No preview yet')
    expect(html).not.toContain('id="project-filter"')
    expect(html).not.toContain('data-project-owner')
    expect(html).not.toContain('project-card-meta')
  })
  it('shows hosted filters and metadata outside the single project link', () => {
    const html = renderToStaticMarkup(<ProjectHome projects={[
      { ...project, role: 'owner', general_access: 'viewer' },
      { name: 'shared', revision: 'r', role: 'viewer', access_source: 'direct', owner_name: 'Sam', member_count: 2 },
    ]} load={load} focusName="" accountMode notice="Info" noticeTone="info" />)
    expect(html).toContain('id="project-filter"')
    expect(html).toContain('All <span class="num project-filter-count">2</span>')
    expect(html).toContain('Mine <span class="num project-filter-count">1</span>')
    expect(html).toContain('Shared with me <span class="num project-filter-count">1</span>')
    expect(html).toContain('All members <span class="num project-filter-count">1</span>')
    expect(html).toContain('data-tone="info"')
    expect(html.match(/<a /g)).toHaveLength(2)
    expect(html).toContain('>board / one</a></h3><div class="project-card-meta" data-project-meta="board / one">')
    expect(html).toContain('data-project-owner="true">You')
    expect(html).toContain('data-project-owner="true">Sam')
    expect(html).toContain('data-project-access="true">All members can view')
    expect(html).toContain('data-project-access="true">Shared with 2')
  })
  it('shows an empty hosted state', () => {
    const html = renderToStaticMarkup(<ProjectHome projects={[]} load={load} focusName="" accountMode />)
    expect(html).toContain('id="project-list-empty"')
    expect(html).toContain('No projects available.')
  })
  it('renders render states, role, and schematic identification', () => {
    const preview = { job_id: null, revision: null, file: null, state: 'rendering' } as const
    const html = renderToStaticMarkup(<ProjectHome projects={[
      { ...project, role: 'editor', preview },
      { name: 'failed', revision: 'r', preview: { ...preview, state: 'failed' } },
      { name: 'schematic', revision: 'r', preview: { ...preview, job_id: 'j', file: 'schematic.svg', state: 'outdated' } },
    ]} load={load} focusName="" notice="Offline" />)
    expect(html).toContain('Rendering preview…')
    expect(html).toContain('Preview unavailable')
    expect(html).toContain('Editor')
    expect(html).toContain('Render out of date')
    expect(html).toContain('Schematic preview')
    expect(html.match(/role="status"/g)).toHaveLength(1)
  })
  it('renders actionable writer statuses and static viewer statuses', () => {
    for (const state of ['outdated', 'failed'] as const) {
      const text = state === 'outdated' ? 'Render out of date' : 'Render failed'
      const preview = { job_id: null, revision: null, file: null, state }
      const writer = renderToStaticMarkup(<ProjectHome projects={[{ ...project, preview }]} load={load} focusName="" onUpdateRender={() => {}} />)
      expect(writer).toContain(`aria-label="${text}, update renders for board / one"`)
      expect(writer).toContain('title="Update renders for board / one"')
      expect(writer).toContain('data-project-render-update="board / one"')
      expect(writer).not.toContain('<svg width="12"')
      expect(writer.match(/<a /g)).toHaveLength(1)
      const viewer = renderToStaticMarkup(<ProjectHome projects={[{ ...project, preview, role: 'viewer' }]} load={load} focusName="" onUpdateRender={() => {}} />)
      expect(viewer).not.toContain('<button')
      expect(viewer).not.toContain('<svg width="12"')
      expect(viewer).toContain(`>${text}</span>`)
    }
  })
  it('renders inactive and pending states, errors, and announcements', () => {
    const preview = { job_id: null, revision: null, file: null, state: 'outdated' } as const
    const props = { projects: [{ ...project, preview }], load, focusName: '', onUpdateRender: () => {} }
    const offline = renderToStaticMarkup(<ProjectHome {...props} unreachable renderErrors={{ [project.name]: 'Try again' }} renderAnnouncement="Queued" />)
    expect(offline).toContain('aria-disabled="true"')
    expect(offline).toContain('aria-label="Render out of date, can’t reach server"')
    expect(offline).toContain('title="Can’t reach server"')
    expect(offline).toContain('data-project-render-error="board / one">Try again</p>')
    expect(offline).toContain('id="project-home-status" class="sr-only" aria-live="polite">Queued</div>')
    expect(offline).not.toContain('role="status"')
    for (const extra of [{ startingRenders: { [project.name]: true } }, { queuedRenders: { [project.name]: { since: 1, previousJobId: null } } }, { projects: [{ ...project, preview: { ...preview, state: 'rendering' as const } }] }]) {
      const html = renderToStaticMarkup(<ProjectHome {...props} {...extra} />)
      expect(html).toContain('data-rendering="true"')
      expect(html).toContain('aria-disabled="true"')
      expect(html).toContain('aria-label="Rendering board / one"')
      expect(html).toContain('class="spinner"')
      expect(html).toContain('Rendering preview…')
    }
  })
})

describe('ProjectHome interactions', () => {
  const { globals, place, someTasks } = createTestPage()
  let root: Root
  beforeEach(() => {
    for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
    fakePage.activeElement = null
    root = createRoot(place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await someTasks(); vi.restoreAllMocks(); vi.unstubAllGlobals() })
  it('guards inactive clicks and keeps the button mounted during rendering', async () => {
    const item: ProjectSummary = { ...project, preview: { job_id: null, revision: null, file: null, state: 'outdated' } }
    const update = vi.fn()
    const show = async (extra = {}) => { root.render(<ProjectHome projects={[item]} load={load} focusName="" focusOnMount={false} onUpdateRender={update} {...extra} />); await someTasks() }
    await show()
    const button = place.all().find(node => node.nodeName === 'BUTTON')!
    button.handlers.onClick()
    expect(update).toHaveBeenCalledExactlyOnceWith(item)
    await show({ unreachable: true })
    button.handlers.onClick()
    await show({ startingRenders: { [item.name]: true } })
    expect(place.all().find(node => node.nodeName === 'BUTTON')).toBe(button)
    button.handlers.onClick()
    expect(update).toHaveBeenCalledTimes(1)
  })
  it('restores focus to the project link when a focused render button disappears', async () => {
    const preview = { job_id: null, revision: null, file: null, state: 'outdated' } as const
    const update = vi.fn()
    root.render(<ProjectHome projects={[{ ...project, preview }]} load={load} focusName="" focusOnMount={false} onUpdateRender={update} />)
    await someTasks()
    const button = place.all().find(node => node.nodeName === 'BUTTON')!
    const link = place.all().find(node => node.nodeName === 'A')!
    const focus = vi.spyOn(FakeNode.prototype, 'focus')
    button.handlers.onFocus()
    fakePage.activeElement = null
    root.render(<ProjectHome projects={[{ ...project, preview: { ...preview, state: 'current' } }]} load={load} focusName="" focusOnMount={false} onUpdateRender={update} />)
    await someTasks()
    expect(focus.mock.instances).toContain(link)
  })
  it('does not steal focus after the render button blurs to another element', async () => {
    const preview = { job_id: null, revision: null, file: null, state: 'outdated' } as const
    const show = (state: 'outdated' | 'current') => root.render(<ProjectHome projects={[{ ...project, preview: { ...preview, state } }]} load={load} focusName="" focusOnMount={false} onUpdateRender={() => {}} />)
    show('outdated')
    await someTasks()
    const button = place.all().find(node => node.nodeName === 'BUTTON')!
    const link = place.all().find(node => node.nodeName === 'A')!
    const focus = vi.spyOn(FakeNode.prototype, 'focus')
    button.handlers.onFocus()
    button.handlers.onBlur({ relatedTarget: link })
    fakePage.activeElement = null
    show('current')
    await someTasks()
    expect(focus.mock.instances).not.toContain(link)
  })
})
