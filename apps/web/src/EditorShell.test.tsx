import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { Drawers, Inspector, ViewTabs, extraTabs, orderedTabs } from './EditorShell'
import type { Project } from './types'

const tabProps = {
  tab: 'Schematic', openTabs: ['Checks', 'Notes'], checksBadge: null, addOpen: false, inspectorOpen: false,
  onActivate: () => {}, onClose: () => {}, onAddOpen: () => {}, onInspector: () => {},
}

describe('project view tabs', () => {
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
    expect(extraTabs).toEqual(['Components', 'Nets', 'BOM', 'Checks', 'Notes'])
    expect(orderedTabs(['Checks', 'Notes'])).toEqual(['Files', 'Schematic', 'PCB', '3D', 'Lab', 'Checks', 'Notes'])
  })

  it('renders the Notes tab with its icon and a count badge', () => {
    const html = renderToStaticMarkup(<ViewTabs {...tabProps} noteCount={3} />)
    expect(html).toContain('id="tab-Notes"')
    expect(html).toContain('d="M4 3h12v9l-5 5H4z M11 17v-5h5 M7 7h6 M7 10h3"')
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
    onSearch: () => {}, onSelect: () => {}, onNet: () => {}, onViewPanel: () => {},
    onCloseObjects: () => {}, onCloseView: () => {},
  }

  it.each([
    { objectsOpen: true, viewOpen: false },
    { objectsOpen: false, viewOpen: true },
    { objectsOpen: true, viewOpen: true },
  ])('renders cleanly with objects=$objectsOpen and view=$viewOpen', ({ objectsOpen, viewOpen }) => {
    const html = renderToStaticMarkup(<Drawers {...props} objectsOpen={objectsOpen} viewOpen={viewOpen} />)
    const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1])
    expect(ids.filter(id => id === 'drawers')).toHaveLength(1)
    expect(ids.includes('objects-panel')).toBe(objectsOpen)
    expect(ids.includes('view-panel')).toBe(viewOpen)
    expect(new Set(ids).size).toBe(ids.length)
    expect(html).not.toContain('data-view-resized')
    expect(html).not.toContain('--view-panel-height')
    expect(html).not.toContain('id="view-panel-resize"')
  })
})
