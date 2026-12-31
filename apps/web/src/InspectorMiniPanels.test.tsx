import { describe, expect, it, vi } from 'vitest'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { bomMiniSummary, checksMiniSummary, InspectorBom, InspectorChecks } from './InspectorMiniPanels'
import { createTestPage } from './reactTestPage'
import type { InspectorChecksProps } from './InspectorMiniPanels'
import type { Component, Finding, RoutedPathResult } from './types'

const status = { tone: 'pass' as const, word: 'Clean', details: [] }
const part = (ref: string, value = '10k'): Component => ({ ref, value, footprint: '0603', mpn: 'ABC', x: 0, y: 0, rotation: 0, pins: {} })
const props: InspectorChecksProps = {
  kicadStatus: status, packageStatus: status, blockerCount: 0, errorCount: 0,
  groupedFindings: [], running: false, hasRun: true, viewedRevision: 'rev', selected: '',
  onOpenStage: vi.fn(), onSelectInPlace: vi.fn(), onShowRoute: vi.fn(),
}
const checks = (overrides: Partial<InspectorChecksProps> = {}) => renderToStaticMarkup(<InspectorChecks {...props} {...overrides} />)
const bom = (components: Component[]) => renderToStaticMarkup(<InspectorBom components={components} selected="" onSelectInPlace={() => {}} onOpenBom={() => {}} />)

describe('inspector mini panels', () => {
  it('prioritizes blockers, errors, warnings, clean and unknown', () => {
    const warning = { finding: { severity: 'warning' as const, code: 'w', message: 'warn' }, count: 1 }
    const summary = (overrides: Partial<InspectorChecksProps>) => renderToStaticMarkup(checksMiniSummary({ ...props, groupedFindings: [warning], ...overrides }))
    expect(summary({ blockerCount: 2, errorCount: 3 })).toContain('2 blockers')
    expect(summary({ errorCount: 1 })).toContain('1 error')
    expect(summary({})).toContain('1 warning')
    expect(summary({ groupedFindings: [] })).toContain('KiCad clean')
    expect(summary({ groupedFindings: [], kicadStatus: { tone: 'neutral', word: 'Unknown', details: [] } })).toContain('Unknown')
  })
  it('shows the appropriate checks state', () => {
    expect(checks({ running: true })).toContain('Checking this revision')
    expect(checks({ hasRun: false })).toContain('Checks have not run')
    expect(checks()).toContain('KiCad reported no findings')
    expect(checks({ kicadStatus: { tone: 'neutral', word: 'Unknown', details: ['Unavailable now.'] } })).toContain('Unavailable now.')
    expect(checks({ kicadStatus: { tone: 'neutral', word: 'Unknown', details: [] } })).toContain('Check status unavailable.')
  })
  it('orders and limits findings and hides stale routes', () => {
    const route = { geometry: { segments: [{}], vias: [], pads: [] }, return_path: { status: 'not_requested' }, revision: 'rev' } as unknown as RoutedPathResult
    const group = (severity: Finding['severity'], message: string, routed_path?: RoutedPathResult) => ({ finding: { severity, code: message, message, ref: 'R1', routed_path }, count: 2 })
    const html = checks({ selected: 'R1', groupedFindings: [group('info', 'last'), group('warning', 'warn'), group('error', 'first', route), group('info', 'other'), group('warning', 'warn2'), group('info', 'hidden')] })
    expect(html.indexOf('first')).toBeLessThan(html.indexOf('warn'))
    expect(html.match(/data-mini-finding/g)).toHaveLength(5)
    expect(html).toContain('Open Checks (1 more)')
    expect(html).toContain('data-mini-finding="first:R1"')
    expect(html).toContain('<div class="inspector-mini-message">first</div>')
    expect(html).toContain('data-clamped="true" title="warn"')
    expect(html).toContain('aria-pressed="true"')
    expect(html).toContain('Show route')
    expect(checks({ groupedFindings: [group('error', 'stale', { ...route, revision: 'old' })] })).not.toContain('Show route')
  })
  it('summarizes purchased parts and excludes board-only parts', () => {
    expect(bomMiniSummary([{ ...part('H1'), assembly: 'board-only' }])).toBe('No parts')
    expect(bomMiniSummary([part('R1'), part('R2'), part('C1', '1u')])).toBe('2 lines, 3 parts')
  })
  it('shows empty BOM and only offers filtering for more than six lines', () => {
    expect(bom([])).toContain('No BOM parts in this revision.')
    expect(bom(Array.from({ length: 6 }, (_, i) => part(`R${i}`, `${i}`)))).not.toContain('inspector-bom-filter')
    expect(bom(Array.from({ length: 7 }, (_, i) => part(`R${i}`, `${i}`)))).toContain('inspector-bom-filter')
    expect(bom(Array.from({ length: 7 }, (_, i) => part(`R${i}`)))).toContain('+1')
    expect(bom([part('R1')])).toContain('data-bom-line="[&quot;ABC&quot;,&quot;10k&quot;,&quot;0603&quot;]"')
  })
  it('expands references and filters by footprint or MPN', async () => {
    const page = createTestPage()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    const root = createRoot(page.place as unknown as Element)
    const components = [...Array.from({ length: 7 }, (_, i) => part(`R${i}`)), ...Array.from({ length: 6 }, (_, i) => ({ ...part(`C${i}`, `value${i}`), footprint: `foot${i}`, mpn: `mpn${i}` }))]
    try {
      await act(async () => { root.render(<InspectorBom components={components} selected="" onSelectInPlace={() => {}} onOpenBom={() => {}} />) })
      expect(page.place.text).not.toContain('R6')
      const input = page.place.all().find(node => node.nodeName === 'INPUT')!
      await act(async () => { input.handlers.onChange({ currentTarget: { value: 'R6' } }) })
      expect(page.place.text).toContain('R6')
      await act(async () => { input.handlers.onChange({ currentTarget: { value: '' } }) })
      await act(async () => { page.press('+1') })
      expect(page.place.text).toContain('R6')
      await act(async () => { input.handlers.onChange({ currentTarget: { value: 'foot2' } }) })
      expect(page.place.text).toContain('value2')
      expect(page.place.text).toContain('foot2')
      expect(page.place.text).not.toContain('value1')
      await act(async () => { input.handlers.onChange({ currentTarget: { value: 'mpn3' } }) })
      expect(page.place.text).toContain('value3')
      expect(page.place.text).toContain('mpn3')
      await act(async () => { input.handlers.onChange({ currentTarget: { value: 'missing' } }) })
      expect(page.place.text).toContain('No matching lines.')
    } finally {
      await act(async () => { root.unmount() })
      vi.unstubAllGlobals()
    }
  })
  it('routes stage, ref and route actions to their handlers', async () => {
    const page = createTestPage()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    const root = createRoot(page.place as unknown as Element)
    const onOpenStage = vi.fn(), onSelectInPlace = vi.fn(), onShowRoute = vi.fn()
    const route = { geometry: { segments: [{}], vias: [], pads: [] }, return_path: { status: 'not_requested' }, revision: 'rev' } as unknown as RoutedPathResult
    try {
      await act(async () => { root.render(<InspectorChecks {...props} onOpenStage={onOpenStage} onSelectInPlace={onSelectInPlace} onShowRoute={onShowRoute} groupedFindings={[{ finding: { severity: 'error', code: 'x', message: 'problem', ref: 'R1', routed_path: route }, count: 1 }]} />) })
      page.press('Open Checks')
      page.press('Show route')
      const ref = page.place.all().find(node => node.nodeName === 'BUTTON' && node.text === 'R1')!
      ref.handlers.onClick({ currentTarget: ref })
      expect(onOpenStage).toHaveBeenCalledWith('kicad')
      expect(onShowRoute).toHaveBeenCalledWith(route)
      expect(onSelectInPlace).toHaveBeenCalledWith('R1', ref)
    } finally {
      await act(async () => { root.unmount() })
      vi.unstubAllGlobals()
    }
  })
})
