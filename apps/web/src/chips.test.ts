import { expect, test } from 'vitest'
import { bestSupplierMatch, chipElementId, chipKind, chipsReducer, firmwareRefs, groupChips, initialChipsState, reasonError, selectedChipCount, selectionErrors, sourceError, statementsForSelection, supplierButtonLabel } from './chips'
import type { ChipsAnswer, OpenChip, SupplierAnswer } from './chips'
import { ApiError, NetworkError } from './api'
import type { FirmwareQualification } from './firmwareLive'

function chip(ref: string, mpn: string | null, options: Partial<OpenChip> = {}): OpenChip {
  return { ref, mpn, value: mpn ?? '', can_declare: true, found: null, statement: null, note: null, ...options }
}

const prepared = { reason: 'No program.', source: 'https://example.org/data' }
const garage = [
  chip('U6', 'OTHER'), chip('K3', 'RELAY'), chip('U4', 'USB', { statement: prepared }),
  chip('K1', 'RELAY'), chip('U3', 'POWER', { statement: prepared }), chip('K2', 'RELAY'),
  chip('U10', null, { can_declare: false, note: 'Add MPN.' }),
]

test('groups identical chips, sorts kinds and refs naturally, and keeps note differences separate', () => {
  const groups = groupChips([...garage, chip('K10', 'RELAY', { note: 'Different.' })])
  expect(groups.map(group => [group.key, group.kind, group.chips.map(row => row.ref)])).toEqual([
    ['POWER:prepared', 'prepared', ['U3']], ['USB:prepared', 'prepared', ['U4']],
    ['RELAY', 'missing', ['K1', 'K2', 'K3']], ['RELAY:K10', 'missing', ['K10']],
    ['OTHER', 'missing', ['U6']], ['ref:U10', 'blocked', ['U10']],
  ])
  expect(groupChips([...garage].reverse()).map(group => group.key)).toEqual(['POWER:prepared', 'USB:prepared', 'RELAY', 'OTHER', 'ref:U10'])
  expect(chipKind(garage[6])).toBe('blocked')
})

test('keeps chips without an MPN separate and does not merge different kinds', () => {
  const groups = groupChips([
    chip('U10', null, { can_declare: false }), chip('U2', null, { can_declare: false }),
    chip('U3', 'X', { statement: prepared }), chip('U4', 'X'),
  ])
  expect(groups.map(group => [group.key, group.chips.map(row => row.ref)])).toEqual([
    ['X:prepared', ['U3']], ['X', ['U4']], ['ref:U2', ['U2']], ['ref:U10', ['U10']],
  ])
})

test('checks plain single-line reasons and secure source URLs', () => {
  expect(reasonError('  ')).toBe('Write one sentence.')
  expect(reasonError('x'.repeat(257))).toBe('Keep it under 256 characters.')
  expect(reasonError('one\ntwo')).toBe('Use one line of plain text.')
  expect(reasonError('test\u0000')).toBe('Use one line of plain text.')
  expect(reasonError(' One sentence. ')).toBeNull()
  expect(sourceError('http://example.org')).toBe('Enter an https:// link to the datasheet or catalog page.')
  expect(sourceError('https://')).not.toBeNull()
  expect(sourceError('https://example.org/a b')).not.toBeNull()
  expect(sourceError('https://example.org/`')).not.toBeNull()
  expect(sourceError(`https://example.org/${'a'.repeat(1024)}`)).toBe('Use a link of at most 1024 characters.')
  expect(sourceError(' https://example.org/spec ')).toBeNull()
})

test('sends trimmed drafts only for selected groups, one statement per ref', () => {
  const entries = groupChips(garage)
  expect(statementsForSelection(entries, {
    RELAY: { selected: true, reason: ' Relay. ', source: ' https://example.org/relay ' },
    OTHER: { selected: false, reason: '', source: '' },
  })).toEqual({
    K1: { reason: 'Relay.', source: 'https://example.org/relay' },
    K2: { reason: 'Relay.', source: 'https://example.org/relay' },
    K3: { reason: 'Relay.', source: 'https://example.org/relay' },
  })
})

test('names suppliers in the lookup button and selects only the first match', () => {
  expect(supplierButtonLabel(['Mouser'])).toBe('Look up at Mouser')
  expect(supplierButtonLabel(['Digi-Key', 'Mouser'])).toBe('Look up at Digi-Key and Mouser')
  expect(supplierButtonLabel(['A', 'B', 'C'])).toBe('Look up at A, B and C')
  const answer: SupplierAnswer = { mpn: 'X', matches: [{ catalog: 'Mouser', name: 'X', match: 'exact', manufacturer: 'Maker', category: '', description: '', link: null }], sources: [] }
  expect(bestSupplierMatch(answer)).toEqual(answer.matches[0])
  expect(bestSupplierMatch({ ...answer, matches: [] })).toBeNull()
})

const answer: ChipsAnswer = {
  revision: 'r1', catalog: { label: 'KiCad', version: null, available: true },
  suppliers: ['Mouser'], stated: [], accepted: [], open: garage,
}
const load = () => chipsReducer(initialChipsState, { type: 'loaded', answer })
const supplier: SupplierAnswer = {
  mpn: 'RELAY', matches: [{ catalog: 'Mouser', name: 'R', match: 'exact', manufacturer: null, category: null, description: 'Text', link: 'https://example.org/r' }], sources: [],
}

test('loading preserves drafts but clears supplier results, errors and failed saves', () => {
  const state = { ...load(), lookups: { RELAY: { status: 'failed' as const } }, errors: { RELAY: { reason: 'bad', source: null } }, save: { status: 'failed' as const, message: 'bad', conflict: true } }
  const next = chipsReducer(state, { type: 'loading' })
  expect(next.load).toBe('loading')
  expect(next.drafts).toEqual(state.drafts)
  expect(next.lookups).toEqual({})
  expect(next.errors).toEqual({})
  expect(next.save).toEqual({ status: 'idle' })
  expect(chipsReducer(next, { type: 'loadFailed' }).load).toBe('error')
})

test('loaded creates unticked drafts, default expansion and a chip-count announcement', () => {
  const state = load()
  expect(state.drafts['POWER:prepared']).toEqual({ ...prepared, selected: false })
  expect(state.drafts.RELAY).toEqual({ reason: '', source: '', selected: false })
  expect(state.drafts['ref:U10']).toBeUndefined()
  expect(state.expanded).toMatchObject({ 'POWER:prepared': false, RELAY: true, 'ref:U10': false })
  expect(state.announcement).toBe('Chips loaded: 6 to confirm.')
  expect(chipsReducer(initialChipsState, { type: 'loaded', answer: { ...answer, open: [] } }).announcement).toBe('Chips loaded: none to confirm.')
})

test('reload reapplies drafts by key and keeps the drafts of entries that left the answer', () => {
  const state = chipsReducer(load(), { type: 'edited', key: 'RELAY', field: 'reason', value: 'My relay' })
  const reloaded = chipsReducer(state, { type: 'loaded', answer: { ...answer, open: [garage[1], chip('U6', 'OTHER', { can_declare: false })] } })
  expect(reloaded.drafts.RELAY).toEqual({ selected: true, reason: 'My relay', source: '' })
  expect(reloaded.drafts.USB).toEqual(state.drafts.USB)
})

test('editing turns line breaks into spaces, selects and clears only the edited field error', () => {
  const start = { ...load(), errors: { RELAY: { reason: 'bad reason', source: 'bad source' } } }
  const state = chipsReducer(start, { type: 'edited', key: 'RELAY', field: 'reason', value: 'one\r\ntwo\nthree' })
  expect(state.drafts.RELAY).toEqual({ selected: true, reason: 'one two three', source: '' })
  expect(state.errors.RELAY).toEqual({ reason: null, source: 'bad source' })
  expect(chipsReducer(state, { type: 'toggled', key: 'RELAY' }).drafts.RELAY.selected).toBe(false)
  expect(chipsReducer(state, { type: 'expansionToggled', key: 'RELAY' }).expanded.RELAY).toBe(false)
})

test('select prepared leaves other selections intact and counts each ref', () => {
  const state = chipsReducer(chipsReducer(load(), { type: 'toggled', key: 'RELAY' }), { type: 'preparedSelected' })
  expect(Object.entries(state.drafts).filter(([, draft]) => draft.selected).map(([key]) => key)).toEqual(['POWER:prepared', 'USB:prepared', 'RELAY'])
  expect(selectedChipCount(state)).toBe(5)
})

test('supplier answer fills only an empty source, never the reason, and explicit use replaces a source', () => {
  let state = chipsReducer(load(), { type: 'edited', key: 'RELAY', field: 'reason', value: 'My words' })
  state = chipsReducer(state, { type: 'toggled', key: 'RELAY' })
  state = chipsReducer(state, { type: 'suppliersAsked', key: 'RELAY' })
  expect(state.lookups.RELAY).toEqual({ status: 'asking' })
  state = chipsReducer(state, { type: 'suppliersAnswered', key: 'RELAY', answer: supplier })
  expect(state.drafts.RELAY).toEqual({ reason: 'My words', source: 'https://example.org/r', selected: true })
  expect(state.lookups.RELAY).toEqual({ status: 'answered', answer: supplier, linkFilled: true })
  state = chipsReducer(state, { type: 'edited', key: 'RELAY', field: 'source', value: 'https://other.test' })
  state = chipsReducer(state, { type: 'suppliersAnswered', key: 'RELAY', answer: supplier })
  expect(state.drafts.RELAY.source).toBe('https://other.test')
  expect(state.lookups.RELAY).toEqual({ status: 'answered', answer: supplier, linkFilled: false })
  state = chipsReducer(state, { type: 'supplierLinkUsed', key: 'RELAY' })
  expect(state.drafts.RELAY).toEqual({ reason: 'My words', source: 'https://example.org/r', selected: true })
  expect(chipsReducer(state, { type: 'suppliersFailed', key: 'RELAY' }).lookups.RELAY).toEqual({ status: 'failed' })
})

test('supplier results without a link do not change or select the draft', () => {
  const state = load()
  for (const result of [{ ...supplier, matches: [] }, { ...supplier, matches: [{ ...supplier.matches[0], link: null }] }]) {
    const next = chipsReducer(state, { type: 'suppliersAnswered', key: 'RELAY', answer: result })
    expect(next.drafts.RELAY).toEqual(state.drafts.RELAY)
    expect(next.lookups.RELAY).toEqual({ status: 'answered', answer: result, linkFilled: false })
  }
})

test('validates only selected entries, expands invalid groups and focuses the first invalid field', () => {
  let state = chipsReducer(load(), { type: 'toggled', key: 'RELAY' })
  const errors = selectionErrors(state)
  expect(errors).toEqual({ RELAY: { reason: 'Write one sentence.', source: 'Enter an https:// link to the datasheet or catalog page.' } })
  state = chipsReducer({ ...state, expanded: { ...state.expanded, RELAY: false } }, { type: 'invalid', errors })
  expect(state.expanded.RELAY).toBe(true)
  expect(state.focusId).toBe('package-chip-K1-reason')
  expect(chipElementId(state.entries[2], 'source')).toBe('package-chip-K1-source')
  expect(chipElementId(state.entries[2], 'reason-error')).toBe('package-chip-K1-reason-error')
  expect(chipElementId(state.entries[2], 'source-error')).toBe('package-chip-K1-source-error')
  expect(chipsReducer(state, { type: 'focused' }).focusId).toBeNull()
  state = chipsReducer(state, { type: 'edited', key: 'RELAY', field: 'reason', value: 'Relay.' })
  state = chipsReducer(state, { type: 'invalid', errors: selectionErrors(state) })
  expect(state.focusId).toBe('package-chip-K1-source')
})

test('saving and saved discard only selected drafts and retain the success announcement through loading', () => {
  let state = chipsReducer(load(), { type: 'toggled', key: 'RELAY' })
  state = chipsReducer(state, { type: 'saving' })
  expect(state.save.status).toBe('saving')
  state = chipsReducer(state, { type: 'saved', revision: 'abcdefghijklmnop', count: 3 })
  expect(state.drafts.RELAY).toBeUndefined()
  expect(state.drafts['POWER:prepared']).toBeDefined()
  expect(state.announcement).toBe('Saved statements for 3 chips in revision abcdefghijkl.')
  expect(state.focusId).toBe('package-chips-title')
  state = chipsReducer(chipsReducer(state, { type: 'loading' }), { type: 'loaded', answer })
  expect(state.announcement).toBe('Saved statements for 3 chips in revision abcdefghijkl.')
  expect(state.save.status).toBe('idle')
  expect(chipsReducer(state, { type: 'saved', revision: 'r2', count: 1 }).announcement).toBe('Saved statements for 1 chip in revision r2.')
})

test('save failures retain drafts and distinguish response status and network errors', () => {
  const state = load()
  const cases: [unknown, string, boolean][] = [
    [new ApiError(400, ''), 'The server did not accept these statements. Check each link and sentence, or reload the page: a chip may have changed.', false],
    [new ApiError(403, ''), 'You cannot change this project.', false],
    [new ApiError(409, ''), 'Someone saved a new revision while you were working.', true],
    [new NetworkError('down'), 'Trace could not be reached. Try again.', false],
    [new Error('other'), 'The server did not accept these statements. Check each link and sentence, or reload the page: a chip may have changed.', false],
  ]
  for (const [error, message, conflict] of cases) {
    const failed = chipsReducer(state, { type: 'saveFailed', error })
    expect(failed.save).toEqual({ status: 'failed', message, conflict })
    expect(failed.drafts).toEqual(state.drafts)
  }
})

test('finds distinct assigned firmware refs in natural order', () => {
  const qualification = { rows: [
    { ref: 'U10', image: 'a' }, { ref: 'U2', image: 'b' }, { ref: 'U2', image: 'c' },
    { ref: 'U1', image: '' }, { ref: 'U3', image: ' ' },
  ] } as FirmwareQualification
  expect(firmwareRefs(qualification)).toEqual(['U2', 'U10'])
  expect(firmwareRefs(null)).toEqual([])
})

test.each(['https://user@example.org/x', 'https://user:pw@example.org/x', 'https:///x', 'https://example.org/\u200b'])(
  'refuses the link %s like the server', link => { expect(sourceError(link)).not.toBeNull() })

test.each(['https://example.org:8443/x?a=b#p=3', 'https://example.org/a@b'])(
  'accepts the link %s like the server', link => { expect(sourceError(link)).toBeNull() })

test('turns the special spaces of copied text into plain ones, because the server refuses them', () => {
  const state = chipsReducer(load(), { type: 'edited', key: 'RELAY', field: 'reason', value: '5\u00a0V\u2009relay\twithout memory' })
  expect(state.drafts.RELAY.reason).toBe('5 V relay without memory')
})

function answerWith(open: OpenChip[]): ChipsAnswer {
  return { revision: 'rev', catalog: { label: 'KiCad', version: null, available: true }, suppliers: [], stated: [], accepted: [], open }
}

function loadedWith(state: ReturnType<typeof chipsReducer>, open: OpenChip[]) {
  return chipsReducer(state, { type: 'loaded', answer: answerWith(open) })
}

test('keys depend on the entry alone: MPN, MPN with its first ref when there is a note, ref without MPN', () => {
  const groups = groupChips([chip('U1', 'X', { note: 'Other.' }), chip('U3', 'X'), chip('K1', null), chip('U9', null, { note: 'Note.' })])
  expect(groups.map(group => group.key)).toEqual(['ref:K1', 'X:U1', 'X', 'ref:U9'])
})

test('a tick of one chip never passes to another chip with the same MPN when the first one leaves', () => {
  let state = loadedWith(initialChipsState, [chip('U1', 'X', { note: 'Other.' }), chip('U3', 'X')])
  const u1 = state.entries.find(entry => entry.chips[0].ref === 'U1')?.key ?? ''
  state = chipsReducer(state, { type: 'toggled', key: u1 })
  expect(state.drafts[u1].selected).toBe(true)
  state = loadedWith(state, [chip('U3', 'X')])
  expect(state.drafts.X.selected).toBe(false)
  expect(state.drafts.X.reason).toBe('')
})

test('keeps the typed text of an entry that leaves the answer, and applies it when the entry comes back', () => {
  const both = [chip('U3', 'TPS'), chip('U6', 'ADUM')]
  let state = loadedWith(initialChipsState, both)
  state = chipsReducer(state, { type: 'edited', key: 'ADUM', field: 'reason', value: 'Isolator.' })
  state = loadedWith(state, [chip('U3', 'TPS')])
  expect(state.entries.map(entry => entry.key)).toEqual(['TPS'])
  expect(state.drafts.ADUM.reason).toBe('Isolator.')
  state = loadedWith(state, both)
  expect(state.drafts.ADUM).toMatchObject({ reason: 'Isolator.', selected: true })
})

test('saved drops the drafts it sent and keeps a ticked draft of an entry that is not in the answer', () => {
  let state = loadedWith(initialChipsState, [chip('U3', 'TPS'), chip('U6', 'ADUM')])
  state = chipsReducer(state, { type: 'toggled', key: 'TPS' })
  state = chipsReducer(state, { type: 'toggled', key: 'ADUM' })
  state = loadedWith(state, [chip('U6', 'ADUM')])
  state = chipsReducer(state, { type: 'saved', revision: 'rev2', count: 1 })
  expect(state.drafts.ADUM).toBeUndefined()
  expect(state.drafts.TPS.selected).toBe(true)
})

test('counts and checks only the entries of the current answer, and a blocked entry never counts', () => {
  let state = loadedWith(initialChipsState, [chip('U6', 'ADUM')])
  state = chipsReducer(state, { type: 'toggled', key: 'ADUM' })
  state = loadedWith(state, [chip('U6', 'ADUM', { can_declare: false })])
  expect(selectedChipCount(state)).toBe(0)
  expect(selectionErrors(state)).toEqual({})
  expect(statementsForSelection(state.entries, state.drafts)).toEqual({})
})

test('a conflict goes away when the list loads again, and the drafts stay', () => {
  let state = loadedWith(initialChipsState, [chip('U6', 'ADUM')])
  state = chipsReducer(state, { type: 'edited', key: 'ADUM', field: 'reason', value: 'Isolator.' })
  state = chipsReducer(state, { type: 'saveFailed', error: new ApiError(409, 'changed') })
  state = chipsReducer(state, { type: 'loading' })
  state = loadedWith(state, [chip('U6', 'ADUM')])
  expect(state.save.status).toBe('idle')
  expect(state.drafts.ADUM.reason).toBe('Isolator.')
})
