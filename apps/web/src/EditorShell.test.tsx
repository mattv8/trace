import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { Drawers, Inspector, ViewTabs, orderedTabs } from './EditorShell'
import { act, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { createTestPage } from './reactTestPage'
import type { Project } from './types'

const tabProps = {
  tab: 'Schematic', openTabs: ['Checks', 'Notes'], checksBadge: null, addOpen: false, inspectorOpen: false,
  onActivate: () => {}, onClose: () => {}, onAddOpen: () => {}, onInspector: () => {},
}

describe('project view tabs', () => {
  it('activates a tab when selected', async () => {
    const page = createTestPage()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    Object.assign(page.globals.document, { getElementById: () => null })
    const onActivate = vi.fn()
    function Tabs() {
      const [tab, setTab] = useState('Schematic')
      return <ViewTabs {...tabProps} tab={tab} onActivate={next => { onActivate(next); setTab(next) }} />
    }
    const root = createRoot(page.place as unknown as Element)
    try {
      await act(async () => { root.render(<Tabs />) })
      const checks = page.place.all().find(node => (node.handlers as unknown as { id?: string } | undefined)?.id === 'tab-Checks')!
      await act(async () => { checks.handlers.onClick() })
      expect(onActivate).toHaveBeenCalledWith('Checks')
      expect((checks.handlers as unknown as { 'aria-selected': boolean })['aria-selected']).toBe(true)
    } finally {
      await act(async () => { root.unmount() })
      vi.unstubAllGlobals()
    }
  })
  it('places the Lab switch between the tabs and the enabled Inspector', () => {
    const lab = renderToStaticMarkup(<ViewTabs {...tabProps} tab="Lab" />)
    expect(lab).not.toContain('id="view-tabs-actions"')
    expect(lab).toMatch(/<\/span><\/div><div id="lab-part-switch"[^>]*><\/div><button id="inspector-toggle"/)
    const inspector = lab.match(/<button id="inspector-toggle"[^>]*>/)?.[0]
    expect(inspector).toContain('class="icon-btn inspector-toggle"')
    expect(inspector).not.toContain('tray-chip')
    expect(inspector).not.toContain('disabled')
    expect(lab).not.toContain('id="share-trigger"')
    expect(renderToStaticMarkup(<ViewTabs {...tabProps} tab="Lab" overlayActive />)).not.toContain('id="lab-part-switch"')
    expect(renderToStaticMarkup(<ViewTabs {...tabProps} />)).not.toContain('id="lab-part-switch"')
  })
  it('offers Notes after Checks, as a closable view', () => {
    expect(orderedTabs(['Checks', 'Notes'])).toEqual(['Files', 'Schematic', 'PCB', '3D', 'Lab', 'Checks', 'Notes'])
  })

  it('renders the Notes tab with its icon and a count badge', () => {
    const html = renderToStaticMarkup(<ViewTabs {...tabProps} noteCount={3} />)
    expect(html).toContain('id="tab-Notes"')
    expect(html).toContain('<span class="badge" data-variant="count" data-status="neutral" aria-label="3 notes">3</span>')
  })

  it('uses the singular for one note and hides the badge without notes', () => {
    expect(renderToStaticMarkup(<ViewTabs {...tabProps} noteCount={1} />)).toContain('aria-label="1 note">1</span>')
    expect(renderToStaticMarkup(<ViewTabs {...tabProps} noteCount={0} />)).not.toContain('aria-label="0 note')
  })

  it('offers Notes in Add view while it is closed', () => {
    const html = renderToStaticMarkup(<ViewTabs {...tabProps} openTabs={['Checks']} addOpen />)
    expect(html).not.toContain('id="tab-Notes"')
    expect(html).toContain('class="menu-item">Notes</button>')
  })

  it.each(['fail', 'warning', 'info'] as const)('shows the %s Checks badge', tone => {
    const html = renderToStaticMarkup(<ViewTabs {...tabProps} checksBadge={{ count: 2, tone, label: '2 items to resolve' }} />)
    expect(html).toContain(`<span class="badge" data-variant="count" data-status="${tone}" aria-label="2 items to resolve">2</span>`)
  })

  it('shows no count on Checks when the badge is null', () => {
    const html = renderToStaticMarkup(<ViewTabs {...tabProps} />)
    expect(html).toContain('id="tab-Checks"')
    expect(html).not.toContain('class="badge"')
  })
})

describe('project facts', () => {
  const projectWith = (fabrication?: Project['design']['fabrication']): Project => ({
    name: 'board', revision: 'revision123456789', history: ['revision123456789'], findings: [], jobs: [],
    design: { name: 'board', width: 40, height: 30, layers: 4, components: [], ...(fabrication && { fabrication }) },
  })
  const inspect = (project: Project) => renderToStaticMarkup(
    <Inspector project={project} part={undefined} selected="" selectedNet="" nets={new Map()} comparisonRevision=""
      requestedRevision={project.revision} onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}} onCompare={() => {}} />,
  )
  const manufacturingTarget = (html: string) => html.match(/<dd id="project-manufacturing-target">([\s\S]*?)<\/dd>/)?.[1] ?? ''

  it('shows the default manufacturing target when none is saved', () => {
    const target = manufacturingTarget(inspect(projectWith()))
    expect(target).toContain('<span>Generic</span>')
    expect(target).toContain('<span>Fabrication &amp; assembly</span>')
    expect(target).toContain('<span>Default</span>')
  })

  it('shows an explicit manufacturing target without the default marker', () => {
    const target = manufacturingTarget(inspect(projectWith({ profile: 'oshpark', scope: 'bare_board' })))
    expect(target).toContain('<span>OSH Park</span>')
    expect(target).toContain('<span>Bare board</span>')
    expect(target).not.toContain('Default')
  })
})

describe('drawers', () => {
  const props = {
    components: [], filtered: [], selected: '', selectedNet: '', search: '', nets: new Map(),
    onSearch: () => {}, onSelect: () => {}, onNet: () => {}, onCloseObjects: () => {},
  }

  it('renders Objects with unique ids', () => {
    const html = renderToStaticMarkup(<Drawers {...props} objectsOpen />)
    const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1])
    expect(ids.filter(id => id === 'drawers')).toHaveLength(1)
    expect(ids.includes('objects-panel')).toBe(true)
    expect(new Set(ids).size).toBe(ids.length)
  })
  it('renders nothing when Objects is closed', () => {
    expect(renderToStaticMarkup(<Drawers {...props} objectsOpen={false} />)).toBe('')
  })
})
