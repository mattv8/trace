import { isValidElement, type ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ChipStatements, chipTipContent, shouldFocus } from './ChipStatements.tsx'
import { ApiError, NetworkError } from './api'
import { chipsReducer, initialChipsState } from './chips'
import type { CatalogMatch, ChipStatement, ChipsAction, ChipsAnswer, ChipsState, OpenChip, SupplierAnswer } from './chips'
import type { ChipsActions } from './useChips'

type Access = 'write' | 'viewer' | 'older'
interface Options { access?: Access; firmware?: string[]; actions?: ChipsActions }

const datasheet = 'https://www.ti.com/lit/ds/tps2116.pdf'

function chip(ref: string, mpn: string | null, extra: Partial<OpenChip> = {}): OpenChip {
  return { ref, mpn, value: mpn ?? '', can_declare: true, found: null, statement: null, note: null, ...extra }
}

function found(name: string, category: string | null = 'Power_Management', description: string | null = 'Power multiplexer'): CatalogMatch {
  return { name, match: 'exact', category, description, datasheet: null }
}

function statement(reason: string): ChipStatement {
  return { reason, source: datasheet }
}

// Garage example: U3 and U4 prepared (U4 with a note), K1 K2 K3 with one MPN, U6 missing, U7 blocked,
// U2 and U5 accepted from KiCad, C4 stated.
const garageAnswer: ChipsAnswer = {
  revision: 'a1b2c3d4e5f6a7b8',
  catalog: { label: 'KiCad', version: '10.0.9', available: true },
  suppliers: ['Digi-Key', 'Mouser'],
  stated: [{ ref: 'C4', mpn: 'GRM188R71C104', reason: 'Decoupling capacitor, no program.', source: 'https://www.murata.com/grm.pdf' }],
  accepted: [
    { ref: 'U5', mpn: 'CH340G', catalog: 'KiCad', version: '10.0.9', category: 'Interface_USB', entry: 'CH340G', description: 'USB serial converter', source: 'https://www.wch-ic.com/ch340.pdf' },
    { ref: 'U2', mpn: 'FT232RL', catalog: 'KiCad', version: '10.0.9', category: 'Interface_USB', entry: 'FT232RL', description: 'USB UART', source: 'https://ftdichip.com/ft232rl.pdf' },
  ],
  open: [
    chip('U3', 'TPS2116DRLR', { found: found('TPS2116DRLR'), statement: statement('Selects between two supplies. This design loads no program into it.') }),
    chip('U4', 'SN74LVC1G08DBVR', {
      found: found('SN74LVC1G08DBVR', 'Logic_Gate', 'Single AND gate'),
      statement: statement('Two-input AND gate. This design loads no program into it.'),
      note: 'The design statement names another part. Confirm a new one for this part.',
    }),
    chip('K1', 'AQY212SX'), chip('K2', 'AQY212SX'), chip('K3', 'AQY212SX'),
    chip('U6', 'ADUM1201'),
    chip('U7', 'PIC16F877A', { can_declare: false, note: 'KiCad calls this part a processor, so it needs firmware evidence.' }),
  ],
}

function stateWith(answer: ChipsAnswer, ...steps: ChipsAction[]): ChipsState {
  return steps.reduce(chipsReducer, chipsReducer(initialChipsState, { type: 'loaded', answer }))
}

const garage = (...steps: ChipsAction[]) => stateWith(garageAnswer, ...steps)
const toggled = (key: string): ChipsAction => ({ type: 'toggled', key })
const asked = (key: string): ChipsAction => ({ type: 'suppliersAsked', key })
const answered = (key: string, answer: SupplierAnswer): ChipsAction => ({ type: 'suppliersAnswered', key, answer })
const edited = (key: string, field: 'reason' | 'source', value: string): ChipsAction => ({ type: 'edited', key, field, value })
const expanded = (key: string): ChipsAction => ({ type: 'expansionToggled', key })

const mouser = { catalog: 'Mouser', name: 'AQY212SX', match: 'exact' as const, manufacturer: 'Panasonic', category: 'Solid State Relays', description: 'Solid-state relay, 60 V', link: 'https://www.mouser.com/ProductDetail/AQY212SX' }

function supplierAnswer(overrides: Partial<SupplierAnswer> = {}): SupplierAnswer {
  return {
    mpn: 'AQY212SX',
    matches: [mouser],
    sources: [{ label: 'Digi-Key', status: 'ok', message: null }, { label: 'Mouser', status: 'ok', message: null }],
    ...overrides,
  }
}

function fakeActions(): ChipsActions {
  return {
    retry: vi.fn(), toggle: vi.fn(), selectPrepared: vi.fn(), toggleExpanded: vi.fn(), edit: vi.fn(),
    askSuppliers: vi.fn(), useSupplierLink: vi.fn(), confirm: vi.fn(), loadLatest: vi.fn(), focused: vi.fn(),
  }
}

function render(state: ChipsState, options: Options = {}): string {
  return renderToStaticMarkup(<ChipStatements state={state} actions={options.actions ?? fakeActions()}
    access={options.access ?? 'write'} assignedFirmware={options.firmware ?? []} />)
}

const entities: Record<string, string> = { '#x27': "'", quot: '"', amp: '&', lt: '<', gt: '>' }
const decode = (html: string) => html.replace(/&(#x27|quot|amp|lt|gt);/g, (_match: string, name: string) => entities[name] ?? '')
const textOf = (html: string) => decode(html.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ')
const escapeRe = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
/** The opening tag that contains the literal attribute text. */
function tagWith(html: string, fragment: string): string {
  return html.match(new RegExp(`<[^>]*${escapeRe(fragment)}[^>]*>`))?.[0] ?? ''
}
function attr(tag: string, name: string): string {
  return tag.match(new RegExp(`${name}="([^"]*)"`))?.[1] ?? ''
}
/** The markup of one entry, up to the next entry or the next section block. */
function entryOf(html: string, key: string): string {
  const start = html.indexOf(`data-chip-entry="${key}"`)
  const stops = ['data-chip-entry="', 'id="package-chips-actions"', 'id="package-chips-accepted"']
    .map(stop => html.indexOf(stop, start + 1)).filter(index => index > 0)
  return html.slice(start, stops.length ? Math.min(...stops) : undefined)
}
/** The result block of a supplier lookup; it holds no nested div. */
function blockOf(html: string, id: string): string {
  const start = html.indexOf(`id="${id}"`)
  return html.slice(start, html.indexOf('</div>', start))
}
/** The one row of links and Edit inside an entry or an accepted row. */
const linksOf = (markup: string): string => markup.match(/<div class="package-chip-links">[\s\S]*?<\/div>/)?.[0] ?? ''
const confirmLabel = (html: string) => html.match(/id="package-chips-confirm"[^>]*>([^<]*)</)?.[1]
const refsOf = (html: string, first: string) => html.match(new RegExp(`id="package-chip-${first}-refs"[^>]*>([^<]*)<`))?.[1]
const idsIn = (html: string) => [...html.matchAll(/ id="([^"]+)"/g)].map(match => match[1])
const checkboxes = (html: string) => (html.match(/type="checkbox"/g) ?? []).length

type Props = Record<string, unknown>
/** Walks the element tree (expanding components, except the focus effect) and returns the onClick of the matching element. */
function findPress(node: ReactNode, attribute: string, value: string): (() => void) | undefined {
  if (Array.isArray(node)) {
    for (const child of node) {
      const handler = findPress(child, attribute, value)
      if (handler) return handler
    }
    return undefined
  }
  if (!isValidElement<Props>(node)) return undefined
  if (node.props[attribute] === value) return node.props.onClick as (() => void) | undefined
  if (typeof node.type === 'function') {
    if (node.type.name === 'ChipFocus') return undefined
    return findPress((node.type as (props: Props) => ReactNode)(node.props), attribute, value)
  }
  return findPress(node.props.children as ReactNode, attribute, value)
}

/** Presses the button whose attribute has the value, as a click would. */
function press(attribute: string, value: string, state: ChipsState, actions = fakeActions(), options: Options = {}): void {
  const handler = findPress(ChipStatements({ state, actions, access: options.access ?? 'write', assignedFirmware: options.firmware ?? [] }), attribute, value)
  if (!handler) throw new Error(`No button with ${attribute}="${value}"`)
  handler()
}

afterEach(() => { vi.restoreAllMocks() })

it('returns chip guidance only for loaded confirmable or open chips', () => {
  expect(chipTipContent(initialChipsState)).toBeNull()
  expect(chipTipContent(stateWith({ ...garageAnswer, open: [] }))).toBeNull()
  const blocked = stateWith({ ...garageAnswer, open: [chip('U7', 'X', { can_declare: false })] })
  const blockedTip = renderToStaticMarkup(<>{chipTipContent(blocked)}</>)
  expect(blockedTip).toContain('id="package-chips-mcu-note"')
  expect(blockedTip).not.toContain('id="package-chips-intro"')
  const introOnly = { ...garage(), answer: { ...garageAnswer, open: [] } }
  const introTip = renderToStaticMarkup(<>{chipTipContent(introOnly)}</>)
  expect(introTip).toContain('id="package-chips-intro"')
  expect(introTip).not.toContain('id="package-chips-mcu-note"')
})

describe('ChipStatements loading, error and empty states', () => {
  it('shows loading with its hook and text and no controls', () => {
    const html = render(initialChipsState)
    expect(html).toContain('data-chips-state="loading"')
    expect(tagWith(html, 'id="package-chips-loading"')).toContain('empty-state')
    expect(textOf(html)).toContain('Checking chips…')
    expect(html).not.toContain('id="package-chips-confirm"')
    expect(html).not.toContain('id="package-chips-toolbar"')
  })

  it('shows a load error with retry, and retry is pressed once', () => {
    const state = chipsReducer(initialChipsState, { type: 'loadFailed' })
    const actions = fakeActions()
    const html = render(state, { actions })
    expect(html).toContain('data-chips-state="error"')
    expect(attr(tagWith(html, 'id="package-chips-error"'), 'role')).toBe('alert')
    expect(textOf(html)).toContain('Error Could not load the chips.')
    expect(tagWith(html, 'id="package-chips-retry"')).toContain('data-variant="secondary"')
    press('id', 'package-chips-retry', state, actions)
    expect(actions.retry).toHaveBeenCalledTimes(1)
  })

  it('marks an empty section when nothing is open and keeps the accepted list', () => {
    const html = render(stateWith({ ...garageAnswer, open: [] }))
    expect(html).toContain('data-chips-state="empty"')
    expect(html).not.toContain('id="package-chips-none"')
    expect(html).not.toContain('<h5 class="package-panel-title">Accepted')
    expect(html).toContain('id="package-chips-accepted"')
    expect(html).not.toContain('id="package-chips-toolbar"')
  })

  it('says there are no chips besides microcontrollers when nothing is open or accepted', () => {
    const html = render(stateWith({ ...garageAnswer, open: [], accepted: [], stated: [] }))
    expect(textOf(html)).toContain('No chips besides microcontrollers.')
    expect(html).toContain('id="package-chips-none"')
    expect(html).not.toContain('id="package-chips-accepted"')
    expect(html).not.toContain('id="package-chips-about"')
  })

  it('shows only the entries and their notes when every open chip is blocked', () => {
    const html = render(stateWith({ ...garageAnswer, open: [chip('U7', 'PIC16F877A', { can_declare: false, note: 'KiCad calls this part a processor.' })] }))
    expect(html).toContain('data-chips-state="ready"')
    expect(html).not.toContain('id="package-chips-intro"')
    expect(html).not.toContain('id="package-chips-toolbar"')
    expect(html).not.toContain('id="package-chips-confirm"')
    expect(textOf(html)).toContain('KiCad calls this part a processor.')
  })

  it('shows the library banner and short missing text when KiCad is not installed', () => {
    const answer: ChipsAnswer = {
      ...garageAnswer,
      catalog: { label: 'KiCad', version: null, available: false },
      accepted: [], stated: [],
      open: [chip('K1', 'AQY212SX'), chip('K2', 'AQY212SX'), chip('U6', 'ADUM1201')],
    }
    const html = render(stateWith(answer))
    expect(attr(tagWith(html, 'id="package-chips-no-library"'), 'data-tone')).toBe('info')
    expect(textOf(html)).toContain('KiCad\'s library is not installed on this server, so Trace cannot accept or prepare chips by itself. Add a link and a sentence for each chip.')
    expect(html).not.toContain('data-chip-kind="prepared"')
    expect(textOf(html)).toContain('Add the datasheet link and one sentence.')
    expect(textOf(html)).not.toContain('Not in KiCad\'s library')
    expect(html).toContain('data-chip-suppliers="AQY212SX"')
  })
})

describe('ChipStatements garage example', () => {
  it('shows the section, question, guidance and the prepared toolbar', () => {
    const html = render(garage())
    expect(html).toContain('data-chips-state="ready"')
    const tip = renderToStaticMarkup(<>{chipTipContent(garage())}</>)
    expect(tip).toMatch(/id="package-chips-intro"[\s\S]*id="package-chips-mcu-note"/)
    expect(textOf(tip)).toContain('Does the maker deliver this chip ready to use, or do you have to load a program into it?')
    expect(textOf(tip)).toContain('Microcontrollers are not listed here; they need firmware evidence below.')
    expect(textOf(html)).toContain('Select all prepared (2)')
  })

  it('lists the entries in order: prepared, missing, then blocked', () => {
    const html = render(garage())
    const keys = ['TPS2116DRLR:prepared', 'SN74LVC1G08DBVR:U4', 'AQY212SX', 'ADUM1201', 'PIC16F877A:U7']
    const positions = keys.map(key => html.indexOf(`data-chip-entry="${key}"`))
    expect(positions.every(position => position >= 0)).toBe(true)
    expect([...positions].sort((a, b) => a - b)).toEqual(positions)
    expect(entryOf(html, 'TPS2116DRLR:prepared')).toContain('data-chip-kind="prepared"')
    expect(entryOf(html, 'AQY212SX')).toContain('data-chip-kind="missing"')
    expect(entryOf(html, 'PIC16F877A:U7')).toContain('data-chip-kind="blocked"')
  })

  it('groups K1, K2 and K3 into one entry reading "K1, K2, K3"', () => {
    const html = render(garage())
    expect(refsOf(html, 'K1')).toBe('K1, K2, K3')
    expect(entryOf(html, 'AQY212SX')).toContain('aria-labelledby="package-chip-K1-refs"')
    expect(attr(tagWith(entryOf(html, 'AQY212SX'), 'data-chip-select="AQY212SX"'), 'aria-label')).toBe('K1, K2, K3 AQY212SX needs no program')
  })

  it('ticks nothing at first, so the confirm button is disabled and says so', () => {
    const html = render(garage())
    expect(html).not.toMatch(/ checked=""/)
    expect(attr(tagWith(html, 'id="package-chips-confirm"'), 'aria-disabled')).toBe('true')
    expect(confirmLabel(html)).toBe('Confirm chips')
    expect(textOf(html)).toContain('Tick at least one chip.')
  })

  it('counts chips, not entries, on the confirm button', () => {
    expect(confirmLabel(render(garage(toggled('ADUM1201'))))).toBe('Confirm 1 chip')
    expect(confirmLabel(render(garage(toggled('AQY212SX'))))).toBe('Confirm 3 chips')
    const all = garage(toggled('AQY212SX'), toggled('ADUM1201'), { type: 'preparedSelected' })
    expect(confirmLabel(render(all))).toBe('Confirm 6 chips')
    expect(textOf(render(all))).not.toContain('Tick at least one chip.')
    expect(attr(tagWith(render(all), 'id="package-chips-confirm"'), 'aria-disabled')).toBe('false')
  })

  it('ticks only prepared entries with "Select all prepared"', () => {
    const html = render(garage({ type: 'preparedSelected' }))
    expect(checkboxes(html)).toBe(4)
    expect((html.match(/ checked=""/g) ?? []).length).toBe(2)
    expect(tagWith(entryOf(html, 'AQY212SX'), 'data-chip-select')).not.toContain('checked')
  })

  it('shows a note on a confirmable entry and keeps its checkbox, and shows a blocked note without a checkbox', () => {
    const html = render(garage())
    expect(textOf(entryOf(html, 'SN74LVC1G08DBVR:U4'))).toContain('The design statement names another part. Confirm a new one for this part.')
    expect(entryOf(html, 'SN74LVC1G08DBVR:U4')).toContain('data-chip-select="SN74LVC1G08DBVR:U4"')
    const blocked = entryOf(html, 'PIC16F877A:U7')
    expect(blocked).toContain('KiCad calls this part a processor, so it needs firmware evidence.')
    expect(blocked).not.toContain('type="checkbox"')
    expect(blocked).not.toContain('data-chip-edit=')
    expect(checkboxes(html)).toBe(4)
  })

  it('shows the plain consequence when no firmware is assigned, and describes the button with it', () => {
    const html = render(garage())
    expect(textOf(html)).toContain('Confirming saves a new revision. Its pin and PCBWay reviews start again, and firmware assignments and tests do not carry over, so confirm chips before you assign firmware.')
    expect(html).not.toContain('id="package-chips-firmware-warning"')
    expect(attr(tagWith(html, 'id="package-chips-confirm"'), 'aria-describedby')).toContain('package-chips-consequence')
  })

  it('shows the warning with the refs when the revision has firmware assigned', () => {
    const html = render(garage(), { firmware: ['U1', 'U3'] })
    expect(attr(tagWith(html, 'id="package-chips-firmware-warning"'), 'data-tone')).toBe('warning')
    expect(textOf(html)).toContain('This revision has firmware assigned to U1, U3. Confirming starts a new revision without it: you assign the firmware and run the tests again, and the pin and PCBWay reviews reopen.')
    expect(html).not.toContain('id="package-chips-consequence"')
    expect(attr(tagWith(html, 'id="package-chips-confirm"'), 'aria-describedby')).toContain('package-chips-firmware-warning')
  })

  it('shows the accepted list in ref order, with KiCad and stated rows', () => {
    const html = render(garage())
    expect(tagWith(html, 'id="package-chips-accepted"').startsWith('<section')).toBe(true)
    expect(html).toContain('<h5 class="package-panel-title">Accepted <span class="badge" data-status="neutral" data-variant="count">3</span></h5>')
    const order = ['C4', 'U2', 'U5'].map(ref => html.indexOf(`data-chip-accepted="${ref}"`))
    expect(order.every(position => position >= 0)).toBe(true)
    expect([...order].sort((a, b) => a - b)).toEqual(order)
    expect(textOf(html)).toContain('Accepted from KiCad 10.0.9, Interface_USB (entry FT232RL)')
    expect(textOf(html)).toContain('Stated in the design')
  })

  it('shows the KiCad line without a version when none is known', () => {
    const html = render(stateWith({ ...garageAnswer, accepted: [{ ...garageAnswer.accepted[0], version: null }] }))
    expect(textOf(html)).toContain('Accepted from KiCad, Interface_USB (entry CH340G)')
  })
})

describe('ChipStatements entry details and fields', () => {
  it('folds prepared entries with their reason and a link, and edits them on press', () => {
    const actions = fakeActions()
    const html = render(garage(), { actions })
    const prepared = entryOf(html, 'TPS2116DRLR:prepared')
    expect(prepared).toContain('Selects between two supplies. This design loads no program into it.')
    expect(prepared).toContain('data-chip-edit="TPS2116DRLR:prepared"')
    expect(attr(tagWith(prepared, 'data-chip-edit'), 'aria-expanded')).toBe('false')
    expect(prepared).not.toContain('data-chip-fields')
    expect(prepared).not.toContain('Power_Management')
    press('data-chip-edit', 'TPS2116DRLR:prepared', garage(), actions)
    expect(actions.toggleExpanded).toHaveBeenCalledWith('TPS2116DRLR:prepared')
  })

  it('shows KiCad facts as text, escaped, when the part is found', () => {
    const bold = stateWith({
      ...garageAnswer,
      open: [chip('U3', 'TPS2116DRLR', { found: { ...found('TPS2116DRLR'), description: '<b>Power</b> multiplexer' }, statement: statement('Selects. This design loads no program into it.') })],
    }, expanded('TPS2116DRLR:prepared'))
    const html = render(bold)
    const facts = tagWith(html, 'data-chip-facts="TPS2116DRLR:prepared"')
    expect(facts.startsWith('<dl')).toBe(true)
    expect(textOf(html)).toContain('Catalog KiCad 10.0.9')
    expect(textOf(html)).toContain('Category Power_Management')
    expect(textOf(html)).toContain('Entry TPS2116DRLR, exact match')
    expect(html).toContain('&lt;b&gt;Power&lt;/b&gt; multiplexer')
    expect(html).not.toContain('<b>')
  })

  it('shows a missing entry expanded with its text, fields and hint, and no Edit until both fields hold text', () => {
    const html = render(garage())
    const missing = entryOf(html, 'AQY212SX')
    expect(textOf(missing)).toContain('Not in KiCad\'s library. Add the datasheet link and one sentence.')
    expect(missing).toContain('data-chip-fields')
    expect(missing).toContain('id="package-chip-K1-fields"')
    expect(missing).toContain('data-chip-field="reason"')
    expect(missing).toContain('data-chip-field="source"')
    expect(textOf(missing)).toContain('One sentence in your own words.')
    expect(missing).toContain('placeholder="Solid-state relay with no memory."')
    expect(tagWith(missing, 'data-chip-field="reason"')).toContain('rows="3"')
    expect(missing).not.toContain('data-chip-edit=')
    expect(missing).toContain('placeholder="https://"')
    expect(missing).toContain('type="url"')
    expect(missing).toContain('maxLength="256"')
  })

  it('shows Edit for a missing entry once both fields hold text, and folds it on press', () => {
    const state = garage(edited('AQY212SX', 'reason', 'Solid-state relay with no memory.'), edited('AQY212SX', 'source', 'https://www.panasonic.com/aqy.pdf'))
    const actions = fakeActions()
    const html = render(state, { actions })
    expect(entryOf(html, 'AQY212SX')).toContain('data-chip-edit="AQY212SX"')
    press('data-chip-edit', 'AQY212SX', state, actions)
    expect(actions.toggleExpanded).toHaveBeenCalledWith('AQY212SX')
    const folded = render(garage(edited('AQY212SX', 'reason', 'Solid-state relay with no memory.'), edited('AQY212SX', 'source', 'https://www.panasonic.com/aqy.pdf'), expanded('AQY212SX')))
    expect(entryOf(folded, 'AQY212SX')).not.toContain('data-chip-fields')
    expect(entryOf(folded, 'AQY212SX')).toContain('data-chip-source="AQY212SX"')
  })

  it('shows each field error under its own field, and each field names only its own error', () => {
    const html = render(garage({ type: 'invalid', errors: { ADUM1201: { reason: 'Write one sentence.', source: 'Enter an https:// link to the datasheet or catalog page.' } } }))
    const entry = entryOf(html, 'ADUM1201')
    const reason = tagWith(entry, 'data-chip-field="reason"')
    const source = tagWith(entry, 'data-chip-field="source"')
    expect(attr(reason, 'aria-invalid')).toBe('true')
    expect(attr(reason, 'aria-describedby')).toBe('package-chip-U6-reason-hint package-chip-U6-reason-error')
    expect(attr(source, 'aria-invalid')).toBe('true')
    expect(attr(source, 'aria-describedby')).toBe('package-chip-U6-source-error')
    expect(entry.indexOf('id="package-chip-U6-reason-error"')).toBeGreaterThan(entry.indexOf('id="package-chip-U6-reason-hint"'))
    expect(entry.indexOf('id="package-chip-U6-source-error"')).toBeGreaterThan(entry.indexOf('data-chip-field="source"'))
    expect(textOf(entry)).toContain('Error Write one sentence.')
    expect(textOf(entry)).toContain('Error Enter an https:// link to the datasheet or catalog page.')
  })

  it('says "has" for one supplier and "have" for two', () => {
    const one = render(stateWith({ ...garageAnswer, suppliers: ['Mouser'] }, asked('AQY212SX'), answered('AQY212SX', supplierAnswer({ matches: [] }))))
    expect(textOf(blockOf(one, 'package-chip-K1-suppliers'))).toContain('Mouser has no entry for AQY212SX.')
    const two = render(garage(asked('AQY212SX'), answered('AQY212SX', supplierAnswer({ matches: [] }))))
    expect(textOf(blockOf(two, 'package-chip-K1-suppliers'))).toContain('Digi-Key and Mouser have no entry for AQY212SX.')
  })

  it('keeps the datasheet link and Edit in one row, both as buttons of the app', () => {
    const html = render(garage())
    const row = linksOf(entryOf(html, 'TPS2116DRLR:prepared'))
    expect(row).toContain('data-chip-edit="TPS2116DRLR:prepared"')
    const anchor = tagWith(row, 'data-chip-source="TPS2116DRLR:prepared"')
    expect(anchor).toContain('class="btn"')
    expect(anchor).toContain('data-variant="link"')
    expect(textOf(row)).toContain('Datasheet ↗')
    const accepted = html.slice(html.indexOf('data-chip-accepted="U2"'))
    expect(linksOf(accepted)).toContain('Datasheet ↗')
  })

  it('renders a source that is not http or https as text, not as a link', () => {
    const html = render(stateWith({ ...garageAnswer, stated: [{ ref: 'C4', mpn: 'X1', reason: 'Odd.', source: 'javascript:alert(1)' }] }))
    expect(html).not.toContain('href="javascript')
    expect(textOf(html)).toContain('javascript:alert(1)')
  })

  it('opens every datasheet link in a new tab without the opener', () => {
    const html = render(garage(expanded('TPS2116DRLR:prepared')))
    const anchors = html.match(/<a [^>]*>/g) ?? []
    expect(anchors.length).toBeGreaterThan(0)
    for (const anchor of anchors) {
      expect(anchor).toContain('target="_blank"')
      expect(anchor).toContain('rel="noreferrer"')
    }
  })

  it('escapes catalog text and the supplier name', () => {
    const state = garage(answered('AQY212SX', supplierAnswer({ matches: [{ ...mouser, catalog: '<b>Mouser</b>' }] })))
    const html = render(state)
    expect(html).toContain('&lt;b&gt;Mouser&lt;/b&gt;')
    expect(html).not.toContain('<b>')
  })
})

describe('ChipStatements supplier lookup', () => {
  it('offers one lookup button with its label and hint before the first press, and not for prepared or blocked entries', () => {
    const html = render(garage())
    expect(html.match(/data-chip-suppliers="AQY212SX"[^>]*>([^<]*)</)?.[1]).toBe('Look up at Digi-Key and Mouser')
    expect(textOf(html)).toContain('Sends the part number. Counts against your lookup limit.')
    expect(html).not.toContain('data-chip-suppliers="TPS2116DRLR:prepared"')
    expect(html).not.toContain('data-chip-suppliers="PIC16F877A:U7"')
  })

  it('offers no lookup when no supplier is configured', () => {
    expect(render(stateWith({ ...garageAnswer, suppliers: [] }))).not.toContain('data-chip-suppliers')
  })

  it('shows asking and disables the button while the question runs', () => {
    const state = garage(asked('ADUM1201'))
    const html = render(state)
    const button = tagWith(html, 'data-chip-suppliers="ADUM1201"')
    expect(attr(button, 'aria-disabled')).toBe('true')
    expect(html.match(/data-chip-suppliers="ADUM1201"[^>]*>([^<]*)</)?.[1]).toBe('Asking…')
    expect(textOf(blockOf(html, 'package-chip-U6-suppliers'))).toContain('Asking Digi-Key and Mouser…')
    const actions = fakeActions()
    press('data-chip-suppliers', 'ADUM1201', state, actions)
    expect(actions.askSuppliers).not.toHaveBeenCalled()
  })

  it('asks once per press for the first ref of a grouped entry', () => {
    const actions = fakeActions()
    press('data-chip-suppliers', 'AQY212SX', garage(), actions)
    expect(actions.askSuppliers).toHaveBeenCalledTimes(1)
    expect(actions.askSuppliers).toHaveBeenCalledWith('AQY212SX')
  })

  it('fills an empty source with the link and names the supplier in the same block as its text', () => {
    const state = garage(asked('AQY212SX'), answered('AQY212SX', supplierAnswer()))
    const html = render(state)
    const block = textOf(blockOf(html, 'package-chip-K1-suppliers'))
    expect(block).toContain('Supplier Mouser')
    expect(block).toContain('Part Panasonic AQY212SX')
    expect(block).toContain('Text from Mouser, shown for reading only. Write the sentence yourself.')
    expect(block).toContain('Link filled in from Mouser.')
    expect(block).not.toContain('Use Mouser\'s link')
    expect(entryOf(html, 'AQY212SX')).toContain('value="https://www.mouser.com/ProductDetail/AQY212SX"')
    expect(tagWith(entryOf(html, 'AQY212SX'), 'data-chip-select="AQY212SX"')).toContain('checked')
  })

  it('offers "Use the link" instead of overwriting a typed source, and leaves the reason alone', () => {
    const state = garage(edited('ADUM1201', 'source', 'https://www.analog.com/adum1201.pdf'), answered('ADUM1201', supplierAnswer({ mpn: 'ADUM1201' })))
    const html = render(state)
    expect(html).toContain('data-chip-use-link="ADUM1201"')
    expect(textOf(html)).toContain('Use Mouser\'s link')
    expect(html).not.toContain('data-chip-link-filled="ADUM1201"')
    expect(entryOf(html, 'ADUM1201')).toContain('value="https://www.analog.com/adum1201.pdf"')
    expect(state.drafts.ADUM1201.reason).toBe('')
    const actions = fakeActions()
    press('data-chip-use-link', 'ADUM1201', state, actions)
    expect(actions.useSupplierLink).toHaveBeenCalledWith('ADUM1201')
  })

  it('shows nothing found with the supplier names and the part number', () => {
    const html = render(garage(asked('AQY212SX'), answered('AQY212SX', supplierAnswer({ matches: [] }))))
    expect(textOf(blockOf(html, 'package-chip-K1-suppliers'))).toContain('Digi-Key and Mouser have no entry for AQY212SX.')
  })

  it('shows a supplier that failed or hit its limit with its message verbatim, beside any found match', () => {
    const answer = supplierAnswer({
      sources: [{ label: 'Digi-Key', status: 'rate_limited', message: 'Lookup limit reached for today.' }, { label: 'Mouser', status: 'ok', message: null }],
    })
    const html = render(garage(asked('ADUM1201'), answered('ADUM1201', answer)))
    const block = textOf(blockOf(html, 'package-chip-U6-suppliers'))
    expect(block).toContain('Not answered Digi-Key: Lookup limit reached for today.')
    expect(block).toContain('Supplier Mouser')
    expect(block).not.toContain('have no entry')
  })

  it('shows the request failure and offers Ask again', () => {
    const html = render(garage(asked('AQY212SX'), { type: 'suppliersFailed', key: 'AQY212SX' }))
    expect(textOf(blockOf(html, 'package-chip-K1-suppliers'))).toContain('Error Could not ask Digi-Key and Mouser. Try again later.')
    expect(html.match(/data-chip-suppliers="AQY212SX"[^>]*>([^<]*)</)?.[1]).toBe('Ask again')
  })

  it('counts further matches as a plain number', () => {
    const html = render(garage(answered('AQY212SX', supplierAnswer({ matches: [mouser, mouser, mouser] }))))
    expect(textOf(html)).toContain('2 more matches')
  })
})

describe('ChipStatements read-only access', () => {
  it('gives a viewer no checkboxes, fields, supplier button, toolbar or confirm, and the viewer sentence', () => {
    const html = render(garage(), { access: 'viewer' })
    expect(checkboxes(html)).toBe(0)
    expect(html).not.toContain('data-chip-field=')
    expect(html).not.toContain('data-chip-suppliers')
    expect(html).not.toContain('id="package-chips-toolbar"')
    expect(html).not.toContain('id="package-chips-confirm"')
    expect(html).not.toContain('data-chip-edit=')
    expect(textOf(html)).toContain('Viewers cannot confirm statements.')
    expect(textOf(html)).not.toContain('This is an older revision.')
    expect(textOf(html)).toContain('Selects between two supplies. This design loads no program into it.')
    expect(html).toContain('data-chip-entry="AQY212SX"')
  })

  it('gives an older revision the same restriction and its own sentence', () => {
    const html = render(garage(), { access: 'older' })
    expect(checkboxes(html)).toBe(0)
    expect(html).not.toContain('data-chip-suppliers')
    expect(html).not.toContain('id="package-chips-confirm"')
    expect(textOf(html)).toContain('This is an older revision. Statements can only be added to the latest one.')
    expect(textOf(html)).not.toContain('Viewers cannot confirm statements.')
  })
})

describe('ChipStatements saving and its errors', () => {
  it('disables the fields and checkboxes and shows Saving while a save runs', () => {
    const html = render(garage(toggled('ADUM1201'), { type: 'saving' }))
    expect(confirmLabel(html)).toBe('Saving…')
    expect(attr(tagWith(html, 'id="package-chips-confirm"'), 'aria-disabled')).toBe('true')
    expect(tagWith(html, 'data-chip-select="ADUM1201"')).toContain('disabled=""')
    expect(tagWith(html, 'data-chip-select="AQY212SX"')).toContain('disabled=""')
  })

  it('shows the four save errors with their texts and nothing is lost', () => {
    const cases: [unknown, string][] = [
      [new ApiError(400, 'bad'), 'The server did not accept these statements. Check each link and sentence, or reload the page: a chip may have changed.'],
      [new ApiError(403, 'no'), 'You cannot change this project.'],
      [new NetworkError('offline'), 'Trace could not be reached. Try again.'],
    ]
    for (const [error, text] of cases) {
      const state = garage(toggled('ADUM1201'), { type: 'saveFailed', error })
      const html = render(state)
      expect(attr(tagWith(html, 'id="package-chips-save-error"'), 'role')).toBe('alert')
      expect(textOf(html)).toContain(text)
      expect(html).not.toContain('id="package-chips-reload"')
      expect(textOf(html)).toContain('Not saved')
      expect(html).toContain('data-chip-select="ADUM1201"')
    }
  })

  it('offers the reload on a conflict and keeps the entries', () => {
    const actions = fakeActions()
    const state = garage(toggled('ADUM1201'), { type: 'saveFailed', error: new ApiError(409, 'changed') })
    const html = render(state, { actions })
    expect(textOf(html)).toContain('Someone saved a new revision while you were working.')
    expect(tagWith(html, 'id="package-chips-reload"')).toContain('data-variant="link"')
    expect(textOf(html)).toContain('Load latest and keep my entries')
    press('id', 'package-chips-reload', state, actions)
    expect(actions.loadLatest).toHaveBeenCalledTimes(1)
  })

  it('validates the ticked entries and shows the field error next to them', () => {
    const html = render(garage(toggled('ADUM1201'), { type: 'invalid', errors: { ADUM1201: { reason: null, source: 'Enter an https:// link to the datasheet or catalog page.' } } }))
    expect(textOf(entryOf(html, 'ADUM1201'))).toContain('Error Enter an https:// link to the datasheet or catalog page.')
    expect(attr(tagWith(entryOf(html, 'ADUM1201'), 'data-chip-field="source"'), 'aria-invalid')).toBe('true')
    expect(entryOf(html, 'ADUM1201')).toContain('id="package-chip-U6-source-error"')
  })

})

describe('ChipStatements presses', () => {
  it('ticks nothing and does not confirm when no chip is ticked', () => {
    const actions = fakeActions()
    press('id', 'package-chips-confirm', garage(), actions)
    expect(actions.confirm).not.toHaveBeenCalled()
  })

  it('confirms once when chips are ticked, and not while saving', () => {
    const actions = fakeActions()
    press('id', 'package-chips-confirm', garage(toggled('ADUM1201')), actions)
    expect(actions.confirm).toHaveBeenCalledTimes(1)
    const saving = fakeActions()
    press('id', 'package-chips-confirm', garage(toggled('ADUM1201'), { type: 'saving' }), saving)
    expect(saving.confirm).not.toHaveBeenCalled()
  })

  it('selects every prepared entry from the toolbar button', () => {
    const actions = fakeActions()
    press('id', 'package-chips-select-prepared', garage(), actions)
    expect(actions.selectPrepared).toHaveBeenCalledTimes(1)
  })
})

describe('ChipStatements states and hooks', () => {
  it('covers every hook of the section and repeats no id in any render', () => {
    const errors = vi.spyOn(console, 'error')
    const states: { html: string }[] = [
      { html: render(initialChipsState) },
      { html: render(chipsReducer(initialChipsState, { type: 'loadFailed' })) },
      { html: render(garage(), { firmware: ['U1'] }) },
      { html: render(garage(toggled('AQY212SX'), { type: 'preparedSelected' }), { firmware: ['U1'] }) },
      { html: render(garage(expanded('TPS2116DRLR:prepared'))) },
      { html: render(garage(expanded('TPS2116DRLR:prepared')), { access: 'viewer' }) },
      { html: render(garage(), { access: 'older' }) },
      { html: render(garage(asked('ADUM1201'))) },
      { html: render(garage(asked('AQY212SX'), answered('AQY212SX', supplierAnswer()))) },
      { html: render(garage(asked('AQY212SX'), answered('AQY212SX', supplierAnswer({ matches: [] })))) },
      { html: render(garage(asked('ADUM1201'), answered('ADUM1201', supplierAnswer({ sources: [{ label: 'Digi-Key', status: 'rate_limited', message: 'Limit.' }] })))) },
      { html: render(garage(asked('AQY212SX'), { type: 'suppliersFailed', key: 'AQY212SX' })) },
      { html: render(garage(edited('ADUM1201', 'source', 'https://x.example/a.pdf'), answered('ADUM1201', supplierAnswer({ mpn: 'ADUM1201' })))) },
      { html: render(garage(toggled('ADUM1201'), { type: 'invalid', errors: { ADUM1201: { reason: 'Write one sentence.', source: 'Enter an https:// link to the datasheet or catalog page.' } } })) },
      { html: render(garage(toggled('ADUM1201'), { type: 'saving' })) },
      { html: render(garage(toggled('ADUM1201'), { type: 'saveFailed', error: new ApiError(409, 'x') })) },
      { html: render(stateWith({ ...garageAnswer, open: [] })) },
      { html: render(stateWith({ ...garageAnswer, open: [], accepted: [], stated: [] })) },
      { html: render(stateWith({ ...garageAnswer, catalog: { label: 'KiCad', version: null, available: false }, open: [chip('K1', 'AQY212SX')] })) },
    ]
    const all = states.map(item => item.html).join('\n') + renderToStaticMarkup(<>{chipTipContent(garage())}</>)
    const hooks = [
      'data-chips-state="loading"', 'data-chips-state="error"', 'data-chips-state="empty"', 'data-chips-state="ready"',
      'id="package-chips-intro"', 'id="package-chips-mcu-note"', 'id="package-chips-loading"',
      'id="package-chips-error"', 'id="package-chips-retry"', 'id="package-chips-no-library"', 'id="package-chips-read-only"',
      'id="package-chips-toolbar"', 'id="package-chips-select-prepared"', 'id="package-chips-open"',
      'data-chip-kind="prepared"', 'data-chip-kind="missing"', 'data-chip-kind="blocked"', 'data-chip-select="AQY212SX"',
      'id="package-chip-U3-refs"', 'data-chip-note="SN74LVC1G08DBVR:U4"', 'data-chip-source="TPS2116DRLR:prepared"',
      'data-chip-missing="AQY212SX"', 'data-chip-edit="TPS2116DRLR:prepared"', 'id="package-chip-K1-fields"', 'data-chip-facts="TPS2116DRLR:prepared"',
      'data-chip-suppliers="AQY212SX"', 'id="package-chip-K1-suppliers-hint"', 'id="package-chip-K1-suppliers"',
      'data-chip-suppliers-result', 'data-chip-link-filled="AQY212SX"', 'data-chip-use-link="ADUM1201"',
      'data-chip-field="reason"', 'id="package-chip-U6-reason-hint"', 'data-chip-field="source"', 'id="package-chip-U6-reason-error"', 'id="package-chip-U6-source-error"', 'package-chip-links',
      'id="package-chips-actions"', 'id="package-chips-consequence"', 'id="package-chips-firmware-warning"',
      'id="package-chips-confirm"', 'id="package-chips-confirm-hint"', 'id="package-chips-save-error"', 'id="package-chips-reload"',
      'id="package-chips-none"', 'id="package-chips-accepted"', 'id="package-chips-accepted-list"',
      'data-chip-accepted="C4"',
    ]
    for (const hook of hooks) expect(all, hook).toContain(hook)
    for (const { html } of states) {
      const ids = idsIn(html)
      expect(new Set(ids).size).toBe(ids.length)
    }
    expect(errors).not.toHaveBeenCalled()
  })
})

describe('focus on mount', () => {
  it('does not take the focus for a request that was made before the section opened', () => {
    expect(shouldFocus(null, false)).toBe(false)
    expect(shouldFocus('package-chips-title', true)).toBe(false)
    expect(shouldFocus('package-chips-title', false)).toBe(true)
  })
})
