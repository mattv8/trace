import { renderToStaticMarkup } from 'react-dom/server'
import { type ReactElement, type ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { createBoardHintStore, hintForConnection, hintForPin, hintForPlace } from './boardHint'
import type { FieldOptions, ImpedanceVia } from './fieldApi'
import type { FieldData, FieldImpedance } from './fieldData'
import { FieldConnections } from './FieldConnections.tsx'
import { FieldDetails } from './FieldDetails.tsx'
import { crosstalkNote, impedanceQuality, segmentRows, viaRows } from './FieldImpedance.tsx'
import { FieldPlaces } from './FieldPlaces.tsx'
import { FieldStatus } from './FieldStatus.tsx'
import { findElement as findTestElement } from './reactTestPage'
import { testShown, testSummary, testView, type TestView } from './fieldTestView'
import { detailNote, meshText, otherNotes, stackAsked, validityValue } from './FieldValidity.tsx'
import type { InspectorFolds } from './inspectorSections'
import type { FieldRun, FieldRunState } from './useFieldView'

const hooks = vi.hoisted(() => ({ active: false, choosing: false, cleanups: [] as (() => void)[] }))
vi.mock('react', async importOriginal => {
  const actual = await importOriginal<typeof import('react')>()
  return {
    ...actual,
    useId: () => hooks.active ? 'test-id' : actual.useId(),
    useRef: (value: unknown) => hooks.active ? { current: value } : actual.useRef(value),
    useEffect: (effect: () => void | (() => void), deps: unknown[]) => {
      if (!hooks.active) return actual.useEffect(effect, deps)
      const cleanup = effect()
      if (cleanup) hooks.cleanups.push(cleanup)
    },
    useState: (initial: unknown) => hooks.active
      ? [typeof initial === 'boolean' ? hooks.choosing : typeof initial === 'function' ? initial() : initial, () => {}]
      : actual.useState(initial),
  }
})

type ElementProps = Record<string, unknown> & {
  children: ReactNode[]
  row: typeof testSummary.connections[number]
  onPointerEnter: (event: unknown) => void
  onPointerLeave: (event: unknown) => void
  onFocus: (event: unknown) => void
  onBlur: (event: unknown) => void
  onClick: () => void
  onChange: () => void
  onCancel: () => void
}
const findElement = (node: ReactNode, predicate: (element: ReactElement<ElementProps>) => boolean) => findTestElement<ElementProps>(node, predicate)

function withHooks<T>(run: () => T, choosing = false): T {
  hooks.active = true
  hooks.choosing = choosing
  hooks.cleanups = []
  try { return run() } finally { hooks.active = false }
}

const text = (html: string) => html.replace(/<[^>]+>/g, '').replace(/\u00a0/g, ' ')
const places = (more: TestView = {}, net = '') => renderToStaticMarkup(<FieldPlaces field={testView(more)} selectedNet={net} onNet={() => {}} />)
const connections = (more: TestView = {}, canRun = true) => renderToStaticMarkup(<FieldConnections field={testView(more)} canRun={canRun} />)
const openFolds: InspectorFolds = { isOpen: () => true, setOpen: () => {} }
const details = (canRun = true, more: TestView = {}, folds: InspectorFolds = openFolds) => renderToStaticMarkup(
  <FieldDetails field={testView(more)} tab="PCB" revision="v1" hasKicad={false} canRun={canRun} selectedNet="V5" folds={folds} onPlaceNet={() => {}} onOpenLab={() => {}} onChangeLimit={() => {}} />)
const listed = (fields: FieldRunState): FieldRun => ({ id: 'r1', revision: 'v1', created: '2026-01-01T12:00:00Z', settings: { bench: 'same' }, checks: { pass: 0, fail: 0, unknown: 0 }, fields })
/** The sections of the inspector, in order, as they stand in the markup. */
const sections = (more: TestView = {}, canRun = true, folds: InspectorFolds = openFolds) => [...details(canRun, more, folds).matchAll(/<details id="([^"]+)"/g)].map(match => match[1])

describe('FieldStatus', () => {
  it('offers the action to members only', () => {
    const none = testView({ state: 'none', code: 'NOT_CALCULATED' })
    expect(renderToStaticMarkup(<FieldStatus field={none} canRun />)).toMatch(/<button[^>]*>Calculate fields<\/button>/)
    expect(renderToStaticMarkup(<FieldStatus field={none} canRun={false} />)).not.toContain('<button')
  })
  it('has a bar once progress is known, a spinner before', () => {
    const at = (progress: number) => renderToStaticMarkup(<FieldStatus field={testView({ state: 'calculating', progress })} canRun />)
    expect(at(0)).toContain('spinner')
    expect(at(0)).not.toContain('<progress')
    expect(at(0.4)).toContain('value="0.4"')
    expect(at(0.4)).not.toContain('spinner')
    expect(text(at(0.429))).toBe('Fields: calculating… 0:05, limit 10 minutes42 %Stop')
  })
  it('has a warning dot for fields that the limit cut short', () => {
    const limits = { ...testSummary.limits, mesh: { limited_by: 'time', error_pct: null } }
    const line = (more: TestView) => renderToStaticMarkup(<FieldStatus field={testView(more)} canRun />)
    expect(line({ summary: { ...testSummary, limits } })).toContain('<span class="badge" data-status="warning">')
    expect(line({})).not.toMatch(/badge|data-status/)
  })
  it('keeps Stop, without effect, until the calculation has ended', () => {
    const stopping = renderToStaticMarkup(<FieldStatus field={testView({ state: 'calculating', progress: 0.4, isStopping: true })} canRun />)
    expect(stopping).toMatch(/<button[^>]*data-field-action="stop" aria-disabled="true"[^>]*>Stop<\/button>/)
    expect(stopping).not.toMatch(/<progress| disabled=/)
  })
})

describe('FieldPlaces', () => {
  it('hints on mouse, pen and visible focus, and clears only its own hint', () => withHooks(() => {
    vi.useFakeTimers()
    try {
      const hint = createBoardHintStore()
      const field = testView({ hint })
      const tree = FieldPlaces({ field, selectedNet: '', onNet: () => {} })
      const button = findElement(tree, element => element.props['data-field-place'] === testSummary.places[0].id)!
      const expected = hintForPlace(testSummary.places[0], { impedance: testSummary.impedance, pads: [] })
      const currentTarget = { matches: () => true }
      button.props.onPointerEnter({ pointerType: 'touch', currentTarget })
      expect(hint.get()).toBeNull()
      for (const pointerType of ['mouse', 'pen']) {
        button.props.onPointerEnter({ pointerType, currentTarget })
        expect(hint.get()).toEqual(expected)
        button.props.onPointerLeave({ pointerType, currentTarget })
        vi.runAllTimers()
        expect(hint.get()).toBeNull()
      }
      button.props.onFocus({ currentTarget: { matches: () => false } })
      expect(hint.get()).toBeNull()
      button.props.onFocus({ currentTarget })
      expect(hint.get()).toEqual(expected)
      button.props.onBlur({ currentTarget })
      vi.runAllTimers()
      expect(hint.get()).toBeNull()
      button.props.onPointerEnter({ pointerType: 'mouse', currentTarget })
      const other = hintForPin(['X', '1'])
      hint.set(other)
      hooks.cleanups.forEach(cleanup => cleanup())
      expect(hint.get()).toBe(other)
    } finally { vi.useRealTimers() }
  }))
  it('lists five as full sentences and offers the rest', () => {
    const html = places()
    expect(html.match(/data-field-place=/g)).toHaveLength(5)
    expect(html).toContain('aria-label="V5 from J1.1 to J2.1: 203 mV at 550 ns."')
    expect(text(html)).toContain('Show 2 more')
  })
  it('adds the chosen place when it is further down', () => {
    const html = places({ place: 'drop-7' })
    expect(html.match(/data-field-place=/g)).toHaveLength(6)
    expect(text(html)).toContain('Show 1 more')
    expect(html).toMatch(/data-field-place="drop-7"[^>]*aria-current="true"/)
  })
  it('marks approximate nets and gives the reason of the selected one', () => {
    const explained = (reason?: string) => {
      const nets = { ...testSummary.nets, GND: { state: 'approximate' as const, reason } }
      return text(places({ summary: { ...testSummary, nets } }, 'GND'))
    }
    expect(places().match(/>Approximate</g)).toHaveLength(4)
    expect(places()).not.toContain('data-field-approximate')
    expect(explained('U1 is an ideal block.')).toMatch(/GND is approximate\. U1 is an ideal block\.$/)
    expect(explained()).toMatch(/GND is approximate\.$/)
  })
  it('says when there are none, and stays away before there is an answer', () => {
    expect(text(places({ summary: { ...testSummary, places: [] } }))).toContain('No places to show.')
    expect(places({ summary: null })).toBe('')
  })
})

describe('FieldConnections', () => {
  it('hints the row and keyboard focus, and gives the chooser priority', () => withHooks(() => {
    vi.useFakeTimers()
    try {
      const hint = createBoardHintStore()
      const field = testView({ hint })
      const list = FieldConnections({ field, canRun: true })
      const connection = findElement(list, element => typeof element.type === 'function' && element.props.row?.id === testSummary.connections[0].id)!
      hooks.choosing = false
      const row = (connection.type as (props: typeof connection.props) => ReactNode)(connection.props)
      const li = findElement(row, element => element.type === 'li')!
      const button = findElement(row, element => element.type === 'button')!
      const rowTarget = {}
      const buttonTarget = { matches: () => true }
      li.props.onPointerEnter({ pointerType: 'mouse', currentTarget: rowTarget })
      expect(hint.get()).toEqual(hintForConnection(connection.props.row))
      button.props.onClick()
      expect(hint.get()).toBeNull()
      button.props.onFocus({ currentTarget: buttonTarget })
      expect(hint.get()).toEqual(hintForConnection(connection.props.row))
      button.props.onBlur({ currentTarget: buttonTarget })
      vi.runAllTimers()
      expect(hint.get()).toBeNull()
      hooks.choosing = true
      const open = (connection.type as (props: typeof connection.props) => ReactNode)(connection.props)
      const chooser = findElement(open, element => typeof element.type === 'function' && element.props.hintStore === hint)!
      const chooserTree = (chooser.type as (props: typeof chooser.props) => ReactNode)(chooser.props)
      const label = findElement(chooserTree, element => element.type === 'label')!
      const radio = findElement(label, element => element.type === 'input')!
      const pin = connection.props.row.candidates[0]
      const labelTarget = {}
      const radioTarget = { matches: () => true }
      expect(hint.get()).toEqual(hintForPin(pin, pin.join('.')))
      label.props.onPointerEnter({ pointerType: 'touch', currentTarget: labelTarget })
      expect(hint.get()).toEqual(hintForPin(pin, pin.join('.')))
      label.props.onPointerEnter({ pointerType: 'pen', currentTarget: labelTarget })
      expect(hint.get()).toEqual(hintForPin(pin, pin.join('.')))
      findElement(open, element => element.type === 'li')!.props.onPointerEnter({ pointerType: 'mouse', currentTarget: rowTarget })
      expect(hint.get()).toEqual(hintForPin(pin, pin.join('.')))
      label.props.onPointerLeave({ pointerType: 'pen', currentTarget: labelTarget })
      vi.runAllTimers()
      expect(hint.get()).toBeNull()
      radio.props.onFocus({ currentTarget: radioTarget })
      expect(hint.get()).toEqual(hintForPin(pin, pin.join('.')))
      radio.props.onBlur({ currentTarget: radioTarget })
      vi.runAllTimers()
      expect(hint.get()).toBeNull()
      const labels = findElement(chooserTree, element => element.props.className === 'field-connection-pads')!.props.children
      const secondRadio = findElement(labels[1], element => element.type === 'input')!
      const secondPin = connection.props.row.candidates[1]
      secondRadio.props.onChange()
      expect(hint.get()).toEqual(hintForPin(secondPin, secondPin.join('.')))
      label.props.onPointerEnter({ pointerType: 'mouse', currentTarget: labelTarget })
      chooser.props.onCancel()
      expect(hint.get()).toBeNull()
      label.props.onPointerEnter({ pointerType: 'mouse', currentTarget: labelTarget })
      hooks.cleanups.forEach(cleanup => cleanup())
      expect(hint.get()).toBeNull()
    } finally { vi.useRealTimers() }
  }, true))
  it('has the sentence of the approved page', () => {
    expect(text(connections())).toBe('Current enters at J1.1 (chosen automatically) and leaves at J2.1 (set by the bench). Change connections')
  })
  it('names a single connection', () => {
    const source = { ...testSummary.connections[0], chosen: 'only' as const, candidates: [] }
    expect(text(connections({ summary: { ...testSummary, connections: [source] } }))).toBe('Current enters at J1.1 (the only pad that fits).')
  })
  it('counts more than one way in', () => {
    const [supply, device] = testSummary.connections
    const html = connections({ summary: { ...testSummary, connections: [supply, { ...supply, id: 'source:usb' }, device] } })
    expect(text(html)).toContain('Connections: 3, 2 with several possible pads.')
  })
  it('has no link when nothing can be changed', () => {
    const fixed = testSummary.connections.map(connection => ({ ...connection, chosen: 'bench' as const }))
    expect(connections({ summary: { ...testSummary, connections: fixed } })).not.toContain('<button')
  })
  it('opens the list where the sentence does not name them all, also when nothing can be changed', () => {
    const [supply, device] = testSummary.connections.map(connection => ({ ...connection, chosen: 'bench' as const }))
    const html = connections({ summary: { ...testSummary, connections: [supply, { ...supply, id: 'source:usb' }, device] } })
    expect(text(html)).toBe('Connections: 3. Show connections')
  })
  it('tells the pads of the shown fields, and in the list the choice that is being calculated', () => {
    const placement = { 'source:supply': ['C1', '1'] as [string, string] }
    const during = { state: 'calculating', options: { placement }, shown: testShown({ isEarlier: true }) } as const
    expect(text(connections(during))).toContain('Current enters at J1.1 (chosen automatically)')
    expect(text(connections({ options: { placement }, shown: testShown({ options: { placement } }) }))).toContain('Current enters at C1.1 (chosen by you)')
  })
  it('lets viewers look only', () => {
    expect(text(connections({}, false))).toContain('Show connections')
  })
})

describe('FieldDetails', () => {
  it('states limits, notes, stack, mesh and nets without a value', () => {
    const shown = text(details())
    for (const part of [
      'load-step, nominal', 'Show in Lab', 'Not release evidence. No radiation and no antenna effects.', 'Valid up to 132 MHz on this board.', 'The fields repeat the circuit simulation within 1.3 %. A real board can differ more: models, layer stack and temperature are not measured.',
      'Parts count as flat connections between their pads.', 'LOST: U1 has no model.', 'Assumed', '1.53 mm, εr 4.4', '0.125 mm on copper, automatic, reached 3 %.', 'These fields already use Standard.',
    ]) expect(shown).toContain(part)
  })
  it('gives viewers the reason in place of each action', () => {
    const html = details(false)
    expect(text(html)).toContain('Viewers cannot change the stack.')
    expect(text(html)).toContain('Viewers cannot recalculate the fields.')
    expect(html).not.toMatch(/Change stack|>Recalculate</)
  })
  it('says each limit once', () => {
    const assumed = 'The layer stack is assumed: whatever was used.'
    const [parts, meshes] = ['Parts count as flat connections between their pads.', 'Two meshes still differ by 7 % where refinement stopped.']
    expect(otherNotes([parts, parts, assumed, meshes, 'Above 132 MHz the board is too large for these fields.', 'The stored patterns miss up to 5 % at the worst moment.'])).toEqual([parts, meshes])
    expect(meshText({ pitch_mm: 0.2, error_pct: 7, limited_by: 'time', automatic: true }).replace(/\u00a0/g, ' ')).toBe('0.2 mm on copper, automatic, ended by the time limit.')
    expect(meshText({ pitch_mm: 0.2, error_pct: 7, limited_by: 'memory', automatic: true }).replace(/\u00a0/g, ' ')).toBe('0.2 mm on copper, automatic.')
  })
  it('says in the simulation what is wrong with the shown fields, above Places', () => {
    const limits = { ...testSummary.limits, mesh: { limited_by: 'time', error_pct: 7.94 } }
    const limited = { summary: { ...testSummary, limits } }
    expect(details()).not.toContain('id="simulation-status"')
    expect(text(details(true, limited))).toMatch(/Fields cut short by the 10 minute limit, up to 7.94 % off\. Calculated, not measured\.Recalculate with 20 minutes.*Places/)
    expect(details(true, limited)).toContain('id="simulation-status"')
    expect(text(details(false, limited))).toContain('Viewers cannot recalculate the fields.')
    const stopped = details(true, { code: 'STOPPED' })
    expect(stopped).toContain('id="simulation-status"')
    expect(text(stopped)).toContain('The last recalculation was stopped.')
  })
  it('keeps the impedance of the shown fields while others are calculated or ready', () => {
    const limits = { ...testSummary.limits, mesh: { limited_by: 'time', error_pct: null } }
    const shown = testShown({ summary: { ...testSummary, limits }, isEarlier: true })
    for (const state of ['calculating', 'ready'] as const) {
      expect(details(true, { shown, state, quantity: 'impedance' })).toContain('id="field-precise"')
    }
  })
  it('folds the validity into its value, with the problems first', () => {
    const limits = { ...testSummary.limits, mesh: { limited_by: 'time', error_pct: 7.94 } }
    const value = (summary: typeof testSummary) => text(renderToStaticMarkup(<>{validityValue(summary)}</>))
    expect(value(testSummary)).toBe('1 net without a value, Stack assumed')
    expect(value({ ...testSummary, limits })).toBe('1 net without a value, Up to 7.94 % off, Stack assumed')
    expect(value({ ...testSummary, nets: { V5: { state: 'ok' } }, stack: { ...testSummary.stack, assumed: false } })).toBe('Stack declared')
    expect(text(details(true, {}, { isOpen: () => false, setOpen: () => {} }))).toContain('1 net without a value, Stack assumed')
  })
  it('names the time limit of the project and leads members to it', () => {
    expect(text(details(true, { limitS: 60, projectLimitS: 900 }))).toContain('Time limit: 15 minutes for this project. Change in Lab, time limit')
    expect(details(false)).not.toContain('field-limit-change')
    expect(text(details(false))).toContain('Time limit: 10 minutes for this project.')
  })
  it('says that insulation between layers is not ranked', () => {
    expect(text(details())).toContain('Electric stress ranks copper on the same layer only. The insulation between layers is not ranked.')
  })
  it('says all about the shown fields while others are calculated, and apart from that what is calculated', () => {
    const calculating = { state: 'calculating', options: { detail: 'fine' }, shown: testShown({ isEarlier: true }) } as const
    const during = text(details(true, calculating))
    for (const part of ['0.125 mm on copper, automatic, reached 3 %.', 'repeat the circuit simulation within 1.3 %', 'Valid up to 132 MHz', 'LOST: U1 has no model.', 'Calculating with Fine.']) expect(during).toContain(part)
    expect(during).not.toContain('These fields already use')
    expect(during).not.toContain('last recalculation')
    expect(text(details(true, { options: { detail: 'fine' } }))).toContain('These fields already use Fine.')
  })
  it('changes the stack asked for last, not the one of the shown fields', () => {
    const { assumed: _, ...own } = testSummary.stack
    expect(stackAsked(testSummary.stack, { stack: { ...own, temperature_c: 85 } })).toMatchObject({ temperature_c: 85, assumed: false })
    for (const options of [null, {}, { stack: {} }]) expect(stackAsked(testSummary.stack, options)).toBe(testSummary.stack)
  })
  it('names another stack while the table still has the one of the shown fields', () => {
    const { assumed: _, ...own } = testSummary.stack
    const during = (options: FieldOptions, shown: FieldOptions = {}) => text(details(true, { state: 'waiting', options, shown: testShown({ options: shown, isEarlier: true }) }))
    expect(during({ stack: own })).toContain('The fields are being calculated with another stack.')
    expect(during({ stack: {} }, { stack: own })).toContain('The fields are being calculated with the automatic stack.')
    expect(during({ stack: {}, detail: 'fine' })).not.toContain('being calculated with')
    expect(text(details(true, { options: { stack: own } }))).not.toContain('being calculated with')
  })
  it('compares the two meshes without promising a time', () => {
    expect(detailNote('fine', 'standard')).toBe('Fine uses a finer mesh and takes longer, within the time limit.')
    expect(detailNote('standard', 'fine')).toBe('Standard uses a coarser mesh and is usually quicker.')
    expect(detailNote('fine', 'fine')).toBe('These fields already use Fine.')
  })
  it('names what is known about the mesh only', () => {
    expect(meshText({ pitch_mm: 0.2, error_pct: null, automatic: false }).replace(/\u00a0/g, ' ')).toBe('0.2 mm on copper.')
    expect(meshText({})).toBe('')
  })
})

describe('the sections of the field results', () => {
  it('stand in order, with Places and Connections where there are some', () => {
    expect(sections()).toEqual(['inspector-simulation', 'inspector-visualization', 'inspector-places', 'inspector-connections', 'field-validity'])
  })
  it('keep the picture, and leave out what needs the results on, with them off', () => {
    expect(sections({ shownIn: () => false })).toEqual(['inspector-simulation', 'inspector-visualization'])
  })
  it('show no picture for a run that has no fields and is not to be calculated', () => {
    expect(sections({ state: null, runs: [listed('failed')] })).not.toContain('inspector-visualization')
    expect(sections({ state: null, runs: [listed('none')] }, false)).not.toContain('inspector-visualization')
    expect(sections({ state: null, runs: [listed('none')] }, true)).toContain('inspector-visualization')
    expect(sections({ state: null, runs: [listed('ready')] }, false)).toContain('inspector-visualization')
  })
  it('stand the simulation only with a run on display, or one that is not refused', () => {
    expect(sections({ result: null, summary: null, runs: [listed('refused')] })).toEqual([])
    expect(sections({ result: null, summary: null, runs: [listed('none')] })).toEqual(['inspector-simulation'])
  })
  it('say that Places appear when the fields are calculated', () => {
    const html = details(true, { summary: null })
    expect(sections({ summary: null })).toEqual(['inspector-simulation', 'inspector-visualization', 'inspector-places'])
    expect(text(html)).toContain('They appear when the fields are calculated.')
  })
  it('mount the impedance only while its section is open', () => {
    const impedance = { quantity: 'impedance' as const }
    expect(sections(impedance)).toContain('inspector-impedance')
    expect(details(true, impedance, { isOpen: name => name !== 'impedance', setOpen: () => {} })).not.toContain('id="field-precise"')
    expect(details(true, impedance)).toContain('id="field-precise"')
  })
  it('leaves the heading of Places to the section', () => {
    expect(places({}, '')).toContain('<h3')
    expect(renderToStaticMarkup(<FieldPlaces field={testView()} selectedNet="" onNet={() => {}} withHeading={false} />)).not.toContain('<h3')
  })
})

describe('impedance of a net', () => {
  const segment = (layer: string, ohm: number, to: number, uncertainty = 2): FieldImpedance => ({
    net: 'V5', layer, from_mm: [0, 0], to_mm: [to, 0], width_mm: 0.3, ohm, source: 'kisi', uncertainty_pct: uncertainty,
  })
  it('adds up pieces that read the same, longest first', () => {
    expect(segmentRows([segment('B.Cu', 118.2, 8), segment('F.Cu', 54.81, 7), segment('F.Cu', 54.79, 10, 15)])).toEqual([
      { layer: 'F.Cu', ohm: '54.8\u00a0Ω', lengthMm: 17, uncertainty: 15 }, { layer: 'B.Cu', ohm: '118.2\u00a0Ω', lengthMm: 8, uncertainty: 2 },
    ])
  })
  it('says how good the values are', () => {
    const quality = (fromKisi?: 'quick' | 'precise') => impedanceQuality([segment('F.Cu', 54.8, 1), segment('F.Cu', 54.8, 1, 5)], fromKisi).replace(/\u00a0/g, ' ')
    expect([quality(), quality('quick'), quality('precise')]).toEqual(['Formula, typically within 5 %', 'Quick estimate, typically within 5 %', 'Calculated precisely'])
  })
  it('lists the pieces that the board shows, before kisi has answered', () => {
    const impedance = [segment('F.Cu', 54.8, 20, 5), { ...segment('F.Cu', 90, 5), net: 'CLK' }]
    const data = { header: { ...testSummary, impedance }, copper: [] } as unknown as FieldData
    const shown = text(details(true, { quantity: 'impedance', data }))
    expect(shown).toContain('Formula, typically within 5 %F.Cu, 20 mm54.8 Ω')
    expect(shown).not.toContain('90 Ω')
    expect(text(details(true, { quantity: 'impedance', data, kisiNets: { V5: 'precise' } }))).toContain('Calculated preciselyF.Cu, 20 mm54.8 Ω')
  })
  it('names the edge the crosstalk is calculated for', () => {
    const neighbour = { net: 'USB_DM', near_pct: 4.2, far_pct: 1.6, parallel_mm: 18.4, gap_mm: 0.2, edge_ps: 35 }
    expect(crosstalkNote([neighbour]).replace(/\u00a0/g, ' ')).toBe("Share of the other net's swing for an edge of 35 ps. Slower edges couple less.")
  })
  it('counts vias that read the same', () => {
    const via: ImpedanceVia = { from: 'F.Cu', to: 'B.Cu', drill_mm: 0.3, ohm: 46.2, differential: false, stub_mm: 0, return_path: '', uncertainty_pct: 5.1 }
    expect(viaRows([via, via, { ...via, stub_mm: 0.5 }]).map(row => [row.text.replace(/\u00a0/g, ' '), row.count])).toEqual([
      ['F.Cu to B.Cu, 0.3 mm drill, within 5.1 %', 2], ['F.Cu to B.Cu, 0.3 mm drill, 0.5 mm stub, within 5.1 %', 1],
    ])
  })
})

describe('expired pictures and memory-limited fields', () => {
  const memory = (error_pct: number | null, more: Partial<typeof testSummary.limits> = {}) =>
    ({ ...testSummary, limits: { ...testSummary.limits, mesh: { limited_by: 'memory', error_pct }, ...more } })
  const electricOmitted = { availability: { electric_field: { state: 'omitted' as const, reason: 'memory' } } }
  const refineButton = (html: string) => html.match(/<button[^>]*data-field-action="refine"[^>]*>/)![0]
  const recovery = (fits: boolean) => [{ id: 'v5', label: 'Only V5', options: { nets: ['V5'] }, estimated_mib: 120, budget_mib: 256, estimated_s: 40, fits_memory: fits, omits: ['GND'] }]
  const withRecovery = (options: ReturnType<typeof recovery>) => ({ ...testSummary, limits: { ...testSummary.limits, recovery_options: options } })

  it('keeps the summary of expired pictures, and lets writers calculate them again', () => {
    const html = renderToStaticMarkup(<FieldStatus field={testView({ state: 'evicted', code: 'EVICTED' })} canRun />)
    expect(html).toContain('data-field-retained="summary"')
    expect(text(html)).toContain('Field pictures expired. Summary kept.')
    expect(html).toMatch(/<button[^>]*data-field-action="calculate"[^>]*>Calculate fields<\/button>/)
    const viewer = renderToStaticMarkup(<FieldStatus field={testView({ state: 'evicted', code: 'EVICTED' })} canRun={false} />)
    expect(text(viewer)).toBe('Field pictures expired. Viewers cannot calculate them.')
    expect(viewer).not.toContain('<button')
  })
  it('keeps the places and the validity of expired fields, without a picture', () => {
    const html = details(true, { state: 'evicted', code: 'EVICTED', summary: testSummary })
    expect(html).toContain('id="inspector-places"')
    expect(html).toContain('id="field-validity"')
    expect(html).not.toContain('id="inspector-visualization"')
  })
  it('reads memory-limited fields in one line, and never shows an unknown accuracy as a number', () => {
    const unknown = renderToStaticMarkup(<FieldStatus field={testView({ summary: memory(null) })} canRun />)
    expect(text(unknown)).toBe('Fields ready, accuracy unknown (memory). Calculated, not measured.')
    expect(unknown).toContain('data-status="warning"')
    expect(unknown).not.toContain('data-field-action')
    const known = renderToStaticMarkup(<FieldStatus field={testView({ summary: memory(4.2) })} canRun />)
    expect(text(known)).toBe('Fields ready, up to 4.2 % error (memory). Calculated, not measured.')
  })
  it('names an omitted electric stress as an extra, which narrow lines leave out', () => {
    const html = renderToStaticMarkup(<FieldStatus field={testView({ summary: memory(null, electricOmitted) })} canRun />)
    expect(html).toMatch(/<span class="field-status-extra"> Electric stress omitted\.<\/span>/)
  })
  it('folds unknown accuracy and omitted electric stress into the validity line', () => {
    expect(text(renderToStaticMarkup(<>{validityValue(memory(null, electricOmitted))}</>))).toBe('1 net without a value, Accuracy unknown (memory), electric stress omitted, Stack assumed')
    expect(text(renderToStaticMarkup(<>{validityValue(memory(4.2))}</>))).toBe('1 net without a value, Up to 4.2 % error (memory), Stack assumed')
  })
  it('shows availability only where memory ended the refinement or a quantity is less than full', () => {
    expect(details()).not.toContain('field-availability')
    const unknownOnly = { ...testSummary, limits: { ...testSummary.limits, mesh: { error_pct: null } } }
    expect(details(true, { summary: unknownOnly })).not.toContain('field-availability')
    const html = details(true, { summary: memory(null, electricOmitted) })
    expect(html).toContain('id="field-availability"')
    expect(html).toMatch(/<dd data-field-quality="omitted">/)
    expect(html).toMatch(/data-mesh-error="unknown"/)
    expect(html).toContain('<dt>Mesh</dt>')
    expect(html).not.toContain('<div><dt>')
  })
  it('shows only less-than-full quantities with the server note, and sums up the full ones in one row', () => {
    const availability = {
      voltage_drop: { state: 'full' as const },
      current_density: { state: 'reduced' as const, reason: 'memory', note: 'Coarser mesh in memory' },
      return_path: { state: 'full' as const },
    }
    const html = details(true, { summary: memory(4.2, { availability }) })
    expect(html).toContain('<dd data-field-quality="reduced">Coarser mesh in memory</dd>')
    expect(html).not.toContain('<dt>Voltage drop</dt>')
    expect(html).toContain('<dt>Other quantities</dt><dd data-field-quality="full">Calculated</dd>')
    expect(html).toMatch(/<dd data-mesh-error="bounded">Up to 4\.2\u00a0% error<\/dd>/)
  })
  it('offers one compact row to check convergence in another scope, when memory allows it', () => {
    const html = details(true, { summary: withRecovery(recovery(true)) })
    expect(html).toContain('id="field-refine"')
    expect(html).toContain('aria-label="Scope for convergence check"')
    expect(html).toContain('>Only V5</option>')
    expect(refineButton(html)).not.toContain('disabled')
    expect(html).toContain('data-refine-fit="fits"')
    expect(text(html)).toContain('About 120 of 256 MiB, about 40 s.')
    expect(details(true, { summary: testSummary })).not.toContain('field-refine')
  })
  it('disables the check for a scope too large for the budget, and for viewers', () => {
    const large = details(true, { summary: withRecovery(recovery(false)) })
    expect(refineButton(large)).toContain('disabled')
    expect(large).toContain('data-refine-fit="too-large"')
    expect(text(large)).toContain('Does not fit in memory budget.')
    const viewer = details(false, { summary: withRecovery(recovery(true)) })
    expect(refineButton(viewer)).toContain('disabled')
    expect(text(viewer)).toContain('Viewers cannot refine the fields.')
  })
})
