import { act, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Inspector } from './EditorShell'
import type { InspectorChecksProps, InspectorBomProps } from './InspectorMiniPanels'
import { formatRevisionDate } from './RevisionSelect'
import { testView } from './fieldTestView'
import { createTestPage, FakeNode, installTestPage } from './reactTestPage'
import type { Component, Job, Project } from './types'
import type { FieldView } from './useFieldView'

const revision = 'revision123456789'
const labRunDetails = { title: 'Test run', models: [], notes: { corrections: [], unverified: [], parameterNotes: [], run: [] }, limitations: [], comparison: '' }
const part: Component = { ref: 'R1', value: '10k', footprint: '0603', x: 1, y: 2, rotation: 0, pins: { '1': 'GND' } }
const status = { tone: 'pass' as const, word: 'Clean', details: [] }
const checksMini: InspectorChecksProps = {
  kicadStatus: status, packageStatus: status, blockerCount: 2, errorCount: 0,
  groupedFindings: [{ finding: { severity: 'error', code: 'x', message: 'Problem', ref: 'R1' }, count: 1 }],
  running: false, hasRun: true, viewedRevision: revision, selected: '',
  onOpenStage: () => {}, onSelectInPlace: () => {}, onShowRoute: () => {},
}
const bomMini: InspectorBomProps = { components: [part], selected: '', onSelectInPlace: () => {}, onOpenBom: () => {} }
const job = (id: string, kind: string, status: Job['status'], jobRevision = revision, created_at?: string): Job => ({
  id, kind, status, revision: jobRevision, created_at, findings: [], files: [],
})
const project = (jobs: Job[]): Project => ({
  name: 'Unique project name', revision, history: [revision, 'older'], revision_created_at: { [revision]: '2024-01-02T12:00:00Z', older: '2023-01-02T12:00:00Z' }, findings: [], jobs,
  design: { name: 'board', width: 40, height: 30, layers: 4, components: [part] },
})
const render = (jobs: Job[], options: { selected?: boolean; net?: boolean; revisions?: boolean; viewed?: string; field?: FieldView; activeTab?: string } = {}) => renderToStaticMarkup(
  <Inspector project={{ ...project(jobs), revision: options.viewed ?? revision }} part={options.selected ? part : undefined} selected={options.selected ? 'R1' : ''}
    selectedNet={options.selected || options.net ? 'GND' : ''} nets={new Map([['GND', [{ ref: 'R1', pin: '1' }]]])}
    comparisonRevision="" onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}}
    onCompare={() => {}} onRevision={options.revisions ? () => {} : undefined} activeTab={options.activeTab} onShowLayout={() => {}}
    fieldDetails={options.field && { field: options.field, tab: 'PCB', canRun: true, hasKicad: false, onPlaceNet: () => {}, onOpenLab: () => {}, onChangeLimit: () => {} }} />,
)
const sectionIds = (html: string) => [...html.matchAll(/<details id="([^"]+)"/g)].map(match => match[1])
const projectFold = (html: string) => html.match(/<details[^>]*id="project-details"[^>]*>/)?.[0] ?? ''

describe('Inspector', () => {
  it('renders project facts without repeating the project name', () => {
    const html = render([])
    expect(html).toContain('<h2>Project</h2>')
    expect(html).not.toContain('Unique project name')
    expect(html).toContain('<dt>Board</dt><dd>40 × 30 mm</dd>')
    expect(html).toContain('<dt>Layers</dt><dd>4</dd>')
    expect(html).toContain('<dt>Components</dt><dd>1</dd>')
    expect(html).toContain(`<dt>Revision</dt><dd><span class="mono">Rev. 2</span> (${formatRevisionDate('2024-01-02T12:00:00Z')})</dd>`)
  })

  it('shows only viewed revision runs in supplied order with status and available time', () => {
    const html = render([job('new', 'preview', 'ready', revision, new Date().toISOString()), job('other', 'preview', 'failed', 'older'), job('old', 'manufacturing', 'partial')])
    expect(html).toContain('data-run-id="new"')
    expect(html).not.toContain('data-run-id="other"')
    expect(html.indexOf('data-run-id="new"')).toBeLessThan(html.indexOf('data-run-id="old"'))
    expect(html).toContain('>Preview</')
    expect(html).toContain('>Manufacturing</')
    expect(html).toContain('>Ready</span>')
    expect(html).toContain('>Partial</span>')
    expect(html).toContain('just now')
    expect(html.match(/data-run-id="old"[\s\S]*?<\/div>/)?.[0]).not.toContain('muted')
  })

  it('shows the empty state when no run belongs to the viewed revision', () => {
    expect(render([job('other', 'preview', 'ready', 'older')])).toContain('No runs for this revision.')
  })

  it('offers layout jumps for component and net only on non-canvas tabs', () => {
    expect(render([], { selected: true, activeTab: 'Files' }).match(/data-inspector-jump="layout"/g)).toHaveLength(2)
    for (const activeTab of ['Schematic', 'PCB', '3D', 'Lab']) {
      expect(render([], { selected: true, activeTab })).not.toContain('Show on Layout')
    }
  })

  it('does not offer a layout jump for a component missing from the revision', () => {
    const html = renderToStaticMarkup(<Inspector project={project([])} selected="R2" selectedNet="" nets={new Map()} comparisonRevision=""
      onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}} onCompare={() => {}} activeTab="Files" onShowLayout={() => {}} />)
    expect(html).toContain('Not in this revision.')
    expect(html).not.toContain('data-inspector-jump="layout"')
  })

  it('renders the supplied checks and package badges and active stage', () => {
    for (const active of ['checks', 'package'] as const) {
      const html = renderToStaticMarkup(<Inspector project={project([])} selected="" selectedNet="" nets={new Map()} comparisonRevision=""
        onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}} onCompare={() => {}}
        statusItems={[
          { id: 'checks', label: 'KiCad checks', badge: { text: 'Unknown', tone: 'warning' }, active: active === 'checks', onClick: () => {} },
          { id: 'package', label: 'Release package', badge: { text: 'Checking…', tone: 'info' }, active: active === 'package', onClick: () => {} },
        ]} />)
      expect(html).toContain('data-status="warning">Unknown</span>')
      expect(html).toContain('data-status="info">Checking…</span>')
      expect(html.match(new RegExp(`<button[^>]*data-status-row="${active}"[^>]*>`))?.[0]).toContain('aria-current="true"')
      expect(html.match(/aria-current="true"/g)).toHaveLength(1)
    }
  })

  it('shows status rows and marks the active item', () => {
    const ids = ['checks', 'package', 'lab', 'notes', 'files', 'components', 'nets', 'bom'] as const
    const html = renderToStaticMarkup(<Inspector project={project([])} selected="" selectedNet="" nets={new Map()} comparisonRevision=""
      onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}} onCompare={() => {}}
      statusItems={ids.map(id => ({ id, label: id, active: id === 'lab', onClick: () => {} }))} />)
    expect(html).toContain('id="project-status"')
    for (const id of ids) expect(html).toContain(`data-status-row="${id}"`)
    expect(html.match(/<button[^>]*data-status-row="lab"[^>]*>/)?.[0]).toContain('aria-current="true"')
  })

  it('shows a route revision by name and date, never by its identifier', () => {
    const route = {
      rule_id: 'decouple', from_pad: 'U17.3', to_pad: 'C33.1', net: 'VDD', status: 'fail' as const, reason: null,
      length_mm: 14.2, via_count: 3, layer_changes: 2, layers: ['F.Cu'], limits: { max_length_mm: 10, max_vias: 1 },
      geometry: { segments: [], vias: [], pads: [] }, return_path: { status: 'not_requested' as const }, revision,
    }
    const html = renderToStaticMarkup(<Inspector project={project([])} selected="" selectedNet="" nets={new Map()} comparisonRevision=""
      onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}} onCompare={() => {}}
      route={{ route, hiddenLayers: [], onShowLayer: () => {}, onClear: () => {}, onBack: () => {} }} />)
    const details = html.match(/<details id="route-details"[\s\S]*?<\/details>/)?.[0] ?? ''
    expect(details).toContain(`Rev. 2 (${formatRevisionDate('2024-01-02T12:00:00Z')})`)
    expect(details).not.toContain(revision)
  })

  it('preserves selected component and net details and folds project details', () => {
    const html = render([], { selected: true })
    expect(html).toContain('id="component-details"')
    expect(html).toContain('data-inspector-section="component"')
    expect(html).toContain('10k')
    expect(html).toContain('id="net-details"')
    expect(html).toContain('data-inspector-section="net"')
    expect(html).toContain('R1.1')
    expect(html).toMatch(/<details[^>]*id="project-details"[^>]*>/)
    expect(html.match(/<details[^>]*id="project-details"[^>]*>/)?.[0]).not.toContain('open=')
  })

  it('only offers revisions when a handler is supplied', () => {
    expect(render([])).not.toContain('id="project-revisions"')
    const html = render([], { revisions: true })
    expect(html).toContain('<h2>Revisions</h2>')
    expect(html).toContain('data-status="neutral" data-variant="count">2</span>')
    expect(html.match(/data-revision=/g)).toHaveLength(2)
    expect(html.indexOf(`data-revision="${revision}"`)).toBeLessThan(html.indexOf('data-revision="older"'))
    expect(html).toContain('<span class="mono">Rev. 2</span>')
    expect(html.match(/>Latest</g)).toHaveLength(1)
    expect(html).toContain(`<span class="mono">Rev. 2</span><span class="muted project-revision-latest">Latest</span><span class="muted">(${formatRevisionDate('2024-01-02T12:00:00Z')})</span>`)
    const revisionList = html.match(/<nav id="project-revision-list"[\s\S]*?<\/nav>/)?.[0] ?? ''
    expect(revisionList.replace(/ data-(?:project-revision-entry|revision|compare-revision)="[^"]*"/g, '')).not.toContain(revision)
    expect(html).toContain(`aria-label="Rev. 2 (${formatRevisionDate('2024-01-02T12:00:00Z')}), latest"`)
    expect(html).toContain(`aria-label="Rev. 1 (${formatRevisionDate('2023-01-02T12:00:00Z')})"`)
    expect(html.match(/aria-current="true"/g)).toHaveLength(1)
  })

  it('marks an older viewed revision and folds revisions when a component is selected', () => {
    const html = render([], { revisions: true, viewed: 'older', selected: true })
    expect(html).toContain(`aria-label="Rev. 2 (${formatRevisionDate('2024-01-02T12:00:00Z')}), latest"`)
    expect(html).toContain(`aria-label="Rev. 1 (${formatRevisionDate('2023-01-02T12:00:00Z')})"`)
    expect(html.match(/<button[^>]*data-revision="older"[^>]*>/)?.[0]).toContain('aria-current="true"')
    expect(html.match(/aria-current="true"/g)).toHaveLength(1)
    expect(html.match(/<details[^>]*id="project-revisions"[^>]*>/)?.[0]).not.toContain('open=')
  })

  it('retains an older comparison in the full navigation history', () => {
    const history = Array.from({ length: 15 }, (_, index) => `revision-${String(index).padStart(2, '0')}`)
    const html = renderToStaticMarkup(<Inspector project={{ ...project([]), revision: history[0], history }} selected="" selectedNet="" nets={new Map()}
      comparisonRevision={history[14]} onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}}
      onCompare={() => {}} onRevision={() => {}} />)
    expect(html.match(/data-revision=/g)).toHaveLength(15)
    expect(html).toContain('data-project-revision-entry="revision-14"')
    expect(html).toContain('data-compare-revision="revision-14"')
    expect(html).toContain('aria-label="Compare with Rev. 1"')
    expect(html).toContain('aria-pressed="true"')
  })
})

describe('Inspector sections', () => {
  it('places folded mini panels between net and status with clean summaries', () => {
    for (const selected of [false, true]) for (const simulation of [false, true]) {
      const html = renderToStaticMarkup(<Inspector project={project([])} part={selected ? part : undefined} selected={selected ? 'R1' : ''}
        selectedNet="GND" nets={new Map()} comparisonRevision="" onClose={() => {}} onClear={() => {}} onNet={() => {}}
        onSelect={() => {}} onCompare={() => {}} checksMini={checksMini} bomMini={bomMini}
        labRunDetails={simulation ? labRunDetails : undefined} statusItems={[{ id: 'lab', label: 'Lab', onClick: () => {} }]} />)
      const ids = sectionIds(html)
      expect(ids.slice(ids.indexOf('net-details'), ids.indexOf('project-status') + 1)).toEqual(['net-details', 'inspector-checks', 'inspector-bom', 'project-status'])
      for (const id of ['inspector-checks', 'inspector-bom']) {
        expect(html.match(new RegExp(`<details id="${id}"[^>]*>`))?.[0]).not.toContain('open=')
      }
      expect(html.match(/<details id="inspector-checks"[\s\S]*?<\/summary>/)?.[0]).toContain('2 blockers')
      expect(html.match(/<details id="inspector-bom"[\s\S]*?<\/summary>/)?.[0]).toContain('1 line, 1 part')
    }
    expect(render([], { activeTab: 'Files', net: true })).not.toMatch(/id="inspector-(checks|bom)"/)
  })

  it('unfolds simulation and schedules its summary focus once per request', async () => {
    const { globals, place, someTasks } = createTestPage()
    const stored = new Map<string, string>([['simulation-test', '{"simulation":false}']])
    const frames: FrameRequestCallback[] = []
    const focus = vi.fn(), scrollIntoView = vi.fn()
    Object.defineProperty(FakeNode.prototype, 'options', { configurable: true, get() { return this.childNodes } })
    installTestPage({ globals })
    vi.stubGlobal('document', { ...globals.document, querySelector: () => ({ focus, scrollIntoView }) })
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    vi.stubGlobal('localStorage', { getItem: (key: string) => stored.get(key) ?? null, setItem: (key: string, value: string) => stored.set(key, value) })
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.push(cb); return frames.length })
    const root = createRoot(place as unknown as Element)
    const view = (request: object | null) => <Inspector project={project([])} selected="" selectedNet="" nets={new Map()} comparisonRevision=""
      onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}} onCompare={() => {}}
      storageKey="simulation-test" simulationRequest={request}
      fieldDetails={{ field: testView(), tab: 'PCB', canRun: true, hasKicad: false, onPlaceNet: () => {}, onOpenLab: () => {}, onChangeLimit: () => {} }} />
    try {
      await act(async () => { root.render(view(null)); await someTasks() })
      const section = () => place.all().find(node => (node.handlers as { id?: string } | undefined)?.id === 'inspector-simulation')
      expect((section()?.handlers as { open?: boolean }).open).toBe(false)
      const request = {}
      await act(async () => { root.render(view(request)); await someTasks() })
      expect((section()?.handlers as { open?: boolean }).open).toBe(true)
      expect(frames).toHaveLength(1)
      frames[0](0)
      expect(scrollIntoView).toHaveBeenCalledWith({ block: 'nearest' })
      expect(focus).toHaveBeenCalledOnce()
      await act(async () => { root.render(view(request)); await someTasks() })
      expect(frames).toHaveLength(1)
    } finally {
      await act(async () => { root.unmount() })
      delete (FakeNode.prototype as unknown as { options?: unknown }).options
      vi.unstubAllGlobals()
    }
  })

  it.each(['checks', 'bom'])('preserves scroll position when a %s selection mounts component details', async panel => {
    const { globals, place } = createTestPage()
    installTestPage({ globals })
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    const root = createRoot(place as unknown as Element)
    const delegate = vi.fn()
    const view = (selected: boolean) => <Inspector project={project([])} part={selected ? part : undefined} selected={selected ? 'R1' : ''}
      selectedNet="" nets={new Map()} comparisonRevision="" onClose={() => {}} onClear={() => {}} onNet={() => {}}
      onSelect={() => {}} onCompare={() => {}} checksMini={{ ...checksMini, onSelectInPlace: delegate }}
      bomMini={{ ...bomMini, onSelectInPlace: delegate }} />
    try {
      await act(async () => { root.render(view(false)) })
      const body = place.all().find(node => (node.handlers as { id?: string } | undefined)?.id === 'inspector-body')!
      const anchors = place.all().filter(node => node.nodeName === 'BUTTON' && node.text === 'R1')
      const anchor = anchors[panel === 'checks' ? 0 : 1]
      let top = 100
      Object.assign(body, { scrollTop: 20, contains: (node: unknown) => node === anchor })
      Object.assign(anchor, { isConnected: true, getBoundingClientRect: () => ({ top }) })
      await act(async () => { anchor.handlers.onClick({ currentTarget: anchor }) })
      expect(delegate).toHaveBeenCalledWith('R1', anchor)
      top = 155
      await act(async () => { root.render(view(true)) })
      expect((body as unknown as { scrollTop: number }).scrollTop).toBe(75)
      await act(async () => { anchor.handlers.onClick({ currentTarget: anchor }) })
      top = 200
      await act(async () => { root.render(view(false)) })
      expect((body as unknown as { scrollTop: number }).scrollTop).toBe(75)
    } finally {
      await act(async () => { root.unmount() })
      vi.unstubAllGlobals()
    }
  })

  it('routes component, net, comparison and revision interactions', async () => {
    const page = createTestPage()
    installTestPage(page)
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    Object.defineProperty(FakeNode.prototype, 'options', { configurable: true, get() { return this.all().filter((node: FakeNode) => node.nodeName === 'OPTION') } })
    const onNet = vi.fn(), onSelect = vi.fn(), onRevision = vi.fn(), onCompare = vi.fn()
    function View() {
      const [comparison, setComparison] = useState('')
      return <Inspector project={project([])} part={part} selected="R1" selectedNet="GND" nets={new Map([['GND', [{ ref: 'R1', pin: '1' }]]])}
        comparisonRevision={comparison} onClose={() => {}} onClear={() => {}} onNet={onNet} onSelect={onSelect}
        onRevision={onRevision} onCompare={value => { onCompare(value); setComparison(value) }} />
    }
    const root = createRoot(page.place as unknown as Element)
    try {
      await act(async () => { root.render(<View />) })
      const byProp = (key: string, value: string) => page.place.all().find(node => (node.handlers as unknown as Record<string, unknown> | undefined)?.[key] === value)!
      await act(async () => { byProp('aria-label', 'Trace net GND, pin 1').handlers.onClick() })
      expect(onNet).toHaveBeenCalledWith('GND')
      await act(async () => { page.press('R1.1GND') })
      expect(onSelect).toHaveBeenCalledWith('R1')
      await act(async () => { byProp('data-compare-revision', 'older').handlers.onClick() })
      await act(async () => { byProp('data-compare-revision', 'older').handlers.onClick() })
      expect(onCompare.mock.calls).toEqual([['older'], ['']])
      await act(async () => { byProp('data-revision', 'older').handlers.onClick() })
      expect(onRevision).toHaveBeenCalledWith('older')
    } finally {
      await act(async () => { root.unmount() })
      Reflect.deleteProperty(FakeNode.prototype, 'options')
      vi.unstubAllGlobals()
    }
  })

  it('places run details before component, net, status, project and revisions', () => {
    const html = renderToStaticMarkup(<Inspector project={project([])} part={part} selected="R1" selectedNet="GND"
      nets={new Map([['GND', [{ ref: 'R1', pin: '1' }]]])} comparisonRevision="" onClose={() => {}} onClear={() => {}}
      onNet={() => {}} onSelect={() => {}} onCompare={() => {}} onRevision={() => {}}
      statusItems={[{ id: 'lab', label: 'Lab', onClick: () => {} }]} labRunDetails={labRunDetails} />)
    expect(sectionIds(html)).toEqual(['inspector-lab-run', 'component-details', 'net-details', 'project-status', 'project-details', 'project-revisions'])
    expect(html.match(/<details id="inspector-lab-run"[\s\S]*?<\/details>/)?.[0]).toContain('id="lab-run-details"')
  })

  it('folds status, project and revisions by default for a Lab run', () => {
    const html = renderToStaticMarkup(<Inspector project={project([])} selected="" selectedNet="" nets={new Map()}
      comparisonRevision="" onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}} onCompare={() => {}}
      onRevision={() => {}} statusItems={[{ id: 'lab', label: 'Lab', onClick: () => {} }]} labRunDetails={labRunDetails} />)
    for (const id of ['project-status', 'project-details', 'project-revisions']) {
      const openingTag = html.match(new RegExp(`<details[^>]*id="${id}"[^>]*>`))?.[0]
      expect(openingTag).toBeDefined()
      expect(openingTag).not.toContain('open=')
    }
  })

  it('unfolds run details and schedules focus when requested', async () => {
    const { globals, place, someTasks } = createTestPage()
    const storageKey = 'test-inspector-lab-run-request'
    const stored = new Map<string, string>([[storageKey, JSON.stringify({ labRun: false })]])
    const frames: FrameRequestCallback[] = []
    installTestPage({ globals })
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => { stored.set(key, value) },
    })
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.push(cb); return frames.length })
    const root = createRoot(place as unknown as Element)
    const runDetails = () => place.all().find(node => (node.handlers as { id?: string } | undefined)?.id === 'inspector-lab-run')
    const view = (labRunRequest: object | null) => <Inspector project={project([])} selected="" selectedNet="" nets={new Map()}
      comparisonRevision="" onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}} onCompare={() => {}}
      storageKey={storageKey} labRunDetails={labRunDetails} labRunRequest={labRunRequest} />
    try {
      await act(async () => { root.render(view(null)); await someTasks() })
      expect((runDetails()?.handlers as { open?: boolean } | undefined)?.open).toBe(false)
      await act(async () => { root.render(view({})); await someTasks() })
      expect((runDetails()?.handlers as { open?: boolean } | undefined)?.open).toBe(true)
      expect(JSON.parse(stored.get(storageKey) ?? '{}').labRun).toBe(true)
      expect(frames.length).toBeGreaterThan(0)
    } finally {
      await act(async () => { root.unmount() })
      vi.unstubAllGlobals()
    }
  })

  it('stands the field sections before the component on Layout and 3D View', () => {
    expect(sectionIds(render([], { selected: true, revisions: true, field: testView() }))).toEqual([
      'inspector-simulation', 'inspector-visualization', 'inspector-places', 'inspector-connections', 'field-validity',
      'component-details', 'net-details', 'project-details', 'project-revisions',
    ])
  })

  it('has no field sections on Schematic', () => {
    expect(sectionIds(render([], { selected: true, revisions: true }))).toEqual(['component-details', 'net-details', 'project-details', 'project-revisions'])
  })

  it('opens Project only without a simulation to choose and without a selection', () => {
    expect(projectFold(render([]))).toContain('open=')
    expect(projectFold(render([], { field: testView() }))).not.toContain('open=')
    expect(projectFold(render([], { selected: true }))).not.toContain('open=')
    expect(projectFold(render([], { net: true }))).toContain('open=')
  })

  it('unfolds Project when requested by the menu even while a component is selected', async () => {
    const { globals, place, someTasks } = createTestPage()
    const storageKey = 'test-inspector-project-request'
    const stored = new Map<string, string>([[storageKey, JSON.stringify({ project: false })]])
    const frames: FrameRequestCallback[] = []
    installTestPage({ globals })
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => { stored.set(key, value) },
    })
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.push(cb); return frames.length })
    const root = createRoot(place as unknown as Element)
    const projectDetails = () => place.all().find(node => (node.handlers as { id?: string } | undefined)?.id === 'project-details')
    const view = (projectRequest: object | null) => (
      <Inspector project={project([])} part={part} selected="R1" selectedNet="" nets={new Map()}
        comparisonRevision="" onClose={() => {}} onClear={() => {}} onNet={() => {}} onSelect={() => {}}
        onCompare={() => {}} storageKey={storageKey} projectRequest={projectRequest} />
    )
    try {
      await act(async () => { root.render(view(null)); await someTasks() })
      expect((projectDetails()?.handlers as { open?: boolean } | undefined)?.open).toBe(false)
      await act(async () => { root.render(view({})); await someTasks() })
      expect((projectDetails()?.handlers as { open?: boolean } | undefined)?.open).toBe(true)
      expect(JSON.parse(stored.get(storageKey) ?? '{}').project).toBe(true)
      expect(frames.length).toBeGreaterThan(0)
    } finally {
      await act(async () => { root.unmount() })
      vi.unstubAllGlobals()
    }
  })
})
