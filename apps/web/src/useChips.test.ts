import { describe, expect, it, vi } from 'vitest'
import { ApiError } from './api'
import type { ChipsAction, ChipsState, ChipDraft, ChipEntry, ChipsAnswer, OpenChip, SupplierAnswer, DeclareChipsAnswer } from './chips'
import { askChipSuppliers, chipsLoadKey, confirmChips, loadChips, reduceScoped, requestLatest, supplierQuestionAllowed } from './useChips'

type Api = Parameters<typeof loadChips>[0]

function chip(ref: string, mpn: string | null, overrides: Partial<OpenChip> = {}): OpenChip {
  return { ref, mpn, value: mpn, can_declare: true, found: null, statement: null, note: null, ...overrides }
}

function entry(key: string, kind: ChipEntry['kind'], chips: OpenChip[]): ChipEntry {
  return { key, kind, chips }
}

function draft(overrides: Partial<ChipDraft> = {}): ChipDraft {
  return { reason: 'USB to UART bridge', source: 'https://example.com/datasheet.pdf', selected: true, ...overrides }
}

function stateWith(overrides: Partial<ChipsState>): ChipsState {
  return {
    load: 'ready', answer: null, entries: [], drafts: {}, expanded: {}, lookups: {}, errors: {},
    save: { status: 'idle' }, announcement: '', focusId: null, ...overrides,
  }
}

const answer: ChipsAnswer = {
  revision: 'rev1',
  catalog: { label: 'KiCad', version: null, available: true },
  suppliers: ['Mouser'], stated: [], accepted: [], open: [],
}

const supplierAnswer: SupplierAnswer = { mpn: 'CP2102N', matches: [], sources: [] }

const declared: DeclareChipsAnswer = { revision: 'rev2', findings: [] }

function fakeApi(overrides: Partial<Record<keyof Api, unknown>> = {}) {
  const api = {
    firmwareChips: vi.fn((_name: string, _revision: string) => Promise.resolve(answer)),
    firmwareDeclare: vi.fn((_name: string, _body: unknown) => Promise.resolve(declared)),
    firmwareChipSuppliers: vi.fn((_name: string, _ref: string, _revision: string) => Promise.resolve(supplierAnswer)),
    ...overrides,
  }
  return api as unknown as Api & typeof api
}

function recorder() {
  const actions: ChipsAction[] = []
  return { actions, dispatch: (action: ChipsAction) => { actions.push(action) } }
}

const always = () => true

describe('loadChips', () => {
  it('dispatches loading and then the loaded answer', async () => {
    const { actions, dispatch } = recorder()
    await loadChips(fakeApi(), 'board', 'rev1', always, dispatch)
    expect(actions).toEqual([{ type: 'loading' }, { type: 'loaded', answer }])
  })

  it('dispatches loadFailed when the request fails', async () => {
    const { actions, dispatch } = recorder()
    const api = fakeApi({ firmwareChips: () => Promise.reject(new ApiError(500, 'boom')) })
    await loadChips(api, 'board', 'rev1', always, dispatch)
    expect(actions).toEqual([{ type: 'loading' }, { type: 'loadFailed' }])
  })

  it('drops an answer that is no longer current', async () => {
    const { actions, dispatch } = recorder()
    await loadChips(fakeApi(), 'board', 'rev1', () => false, dispatch)
    expect(actions).toEqual([{ type: 'loading' }])
  })
})

describe('askChipSuppliers', () => {
  const missing = entry('NX', 'missing', [chip('U1', 'NX'), chip('U2', 'NX')])

  it('asks for the first ref of a missing entry, once', async () => {
    const api = fakeApi()
    const { actions, dispatch } = recorder()
    await askChipSuppliers(api, 'board', 'rev1', missing, always, dispatch)
    expect(api.firmwareChipSuppliers).toHaveBeenCalledTimes(1)
    expect(api.firmwareChipSuppliers).toHaveBeenCalledWith('board', 'U1', 'rev1')
    expect(actions).toEqual([{ type: 'suppliersAsked', key: 'NX' }, { type: 'suppliersAnswered', key: 'NX', answer: supplierAnswer }])
  })

  it('does not ask for prepared or blocked entries', async () => {
    const api = fakeApi()
    const { actions, dispatch } = recorder()
    await askChipSuppliers(api, 'board', 'rev1', entry('NX', 'prepared', [chip('U1', 'NX')]), always, dispatch)
    await askChipSuppliers(api, 'board', 'rev1', entry('NX', 'blocked', [chip('U1', null)]), always, dispatch)
    expect(api.firmwareChipSuppliers).not.toHaveBeenCalled()
    expect(actions).toEqual([])
  })

  it('drops an answer that is no longer current', async () => {
    const { actions, dispatch } = recorder()
    await askChipSuppliers(fakeApi(), 'board', 'rev1', missing, () => false, dispatch)
    expect(actions).toEqual([{ type: 'suppliersAsked', key: 'NX' }])
  })

  it('dispatches suppliersFailed on an HTTP error', async () => {
    const { actions, dispatch } = recorder()
    const api = fakeApi({ firmwareChipSuppliers: () => Promise.reject(new ApiError(502, 'down')) })
    await askChipSuppliers(api, 'board', 'rev1', missing, always, dispatch)
    expect(actions).toEqual([{ type: 'suppliersAsked', key: 'NX' }, { type: 'suppliersFailed', key: 'NX' }])
  })
})

describe('supplierQuestionAllowed', () => {
  const missing = entry('NX', 'missing', [chip('U1', 'NX')])

  it('allows a question for a missing entry that is not running', () => {
    expect(supplierQuestionAllowed(stateWith({}), missing)).toBe(true)
  })

  it('refuses while a question for the same entry is running', () => {
    const state = stateWith({ lookups: { NX: { status: 'asking' } } })
    expect(supplierQuestionAllowed(state, missing)).toBe(false)
  })

  it('refuses for prepared entries', () => {
    expect(supplierQuestionAllowed(stateWith({}), entry('NX', 'prepared', [chip('U1', 'NX')]))).toBe(false)
  })
})

describe('confirmChips', () => {
  const grouped = entry('NX', 'missing', [chip('U1', 'NX'), chip('U2', 'NX')])
  const other = entry('CX', 'missing', [chip('U3', 'CX')])
  const unticked = entry('RX', 'missing', [chip('R9', 'RX')])

  it('sends nothing when nothing is ticked', async () => {
    const api = fakeApi()
    const { actions, dispatch } = recorder()
    const state = stateWith({ entries: [grouped], drafts: { NX: draft({ selected: false }) } })
    await confirmChips(api, 'board', 'rev1', state, always, dispatch, vi.fn())
    expect(api.firmwareDeclare).not.toHaveBeenCalled()
    expect(actions).toEqual([])
  })

  it('dispatches invalid and sends nothing when a ticked link is bad', async () => {
    const api = fakeApi()
    const { actions, dispatch } = recorder()
    const state = stateWith({ entries: [grouped], drafts: { NX: draft({ source: 'http://example.com' }) } })
    await confirmChips(api, 'board', 'rev1', state, always, dispatch, vi.fn())
    expect(api.firmwareDeclare).not.toHaveBeenCalled()
    expect(actions).toHaveLength(1)
    expect(actions[0].type).toBe('invalid')
  })

  it('sends one statement per ref of a grouped entry and leaves unticked entries out', async () => {
    const api = fakeApi()
    const { dispatch } = recorder()
    const state = stateWith({
      entries: [grouped, other, unticked],
      drafts: { NX: draft({ reason: ' USB bridge ' }), CX: draft({ source: 'https://example.com/cx.pdf' }), RX: draft({ selected: false }) },
    })
    await confirmChips(api, 'board', 'rev1', state, always, dispatch, vi.fn())
    expect(api.firmwareDeclare).toHaveBeenCalledTimes(1)
    expect(api.firmwareDeclare).toHaveBeenCalledWith('board', {
      expected: 'rev1',
      statements: {
        U1: { reason: 'USB bridge', source: 'https://example.com/datasheet.pdf' },
        U2: { reason: 'USB bridge', source: 'https://example.com/datasheet.pdf' },
        U3: { reason: 'USB to UART bridge', source: 'https://example.com/cx.pdf' },
      },
    })
  })

  it('dispatches saving, saved and passes the new revision on success', async () => {
    const api = fakeApi()
    const { actions, dispatch } = recorder()
    const onRevision = vi.fn()
    const state = stateWith({ entries: [grouped], drafts: { NX: draft() } })
    await confirmChips(api, 'board', 'rev1', state, always, dispatch, onRevision)
    expect(actions).toEqual([{ type: 'saving' }, { type: 'saved', revision: 'rev2', count: 2 }])
    expect(onRevision).toHaveBeenCalledWith('rev2')
  })

  it('dispatches saveFailed and keeps the revision when the request fails', async () => {
    const error = new ApiError(409, 'conflict')
    const api = fakeApi({ firmwareDeclare: () => Promise.reject(error) })
    const { actions, dispatch } = recorder()
    const onRevision = vi.fn()
    const state = stateWith({ entries: [grouped], drafts: { NX: draft() } })
    await confirmChips(api, 'board', 'rev1', state, always, dispatch, onRevision)
    expect(actions).toEqual([{ type: 'saving' }, { type: 'saveFailed', error }])
    expect(onRevision).not.toHaveBeenCalled()
  })

  it('calls onRevision when the same project is still open', async () => {
    const api = fakeApi()
    const { dispatch } = recorder()
    const onRevision = vi.fn()
    const state = stateWith({ entries: [grouped], drafts: { NX: draft() } })
    await confirmChips(api, 'board', 'rev1', state, always, dispatch, onRevision)
    expect(onRevision).toHaveBeenCalledWith('rev2')
  })

  it('does not call onRevision when another project is open', async () => {
    const api = fakeApi()
    const { dispatch } = recorder()
    const onRevision = vi.fn()
    const state = stateWith({ entries: [grouped], drafts: { NX: draft() } })
    await confirmChips(api, 'board', 'rev1', state, () => false, dispatch, onRevision)
    expect(api.firmwareDeclare).toHaveBeenCalledTimes(1)
    expect(onRevision).not.toHaveBeenCalled()
  })

  it('sends nothing while a save is already running', async () => {
    const api = fakeApi()
    const { actions, dispatch } = recorder()
    const state = stateWith({ entries: [grouped], drafts: { NX: draft() }, save: { status: 'saving' } })
    await confirmChips(api, 'board', 'rev1', state, always, dispatch, vi.fn())
    expect(api.firmwareDeclare).not.toHaveBeenCalled()
    expect(actions).toEqual([])
  })
})

describe('reduceScoped', () => {
  const store = (name: string, drafts: ChipsState['drafts'] = {}) => ({ name, state: stateWith({ load: 'ready', drafts }) })
  const late: ChipsAction[] = [
    { type: 'saved', revision: 'rev2', count: 1 },
    { type: 'saveFailed', error: new ApiError(409, 'conflict') },
    { type: 'loaded', answer },
    { type: 'suppliersAnswered', key: 'NX', answer: supplierAnswer },
  ]

  it.each(late)('ignores a late $type of a project that no longer owns the store', action => {
    const owned = store('B', { NX: draft() })
    expect(reduceScoped(owned, 'A', action)).toBe(owned)
  })

  it('hands the store to a loading project and starts without the other drafts', () => {
    const next = reduceScoped(store('A', { NX: draft() }), 'B', { type: 'loading' })
    expect(next.name).toBe('B')
    expect(next.state.load).toBe('loading')
    expect(next.state.drafts).toEqual({})
  })

  it('keeps the drafts when the same project loads again', () => {
    const next = reduceScoped(store('A', { NX: draft() }), 'A', { type: 'loading' })
    expect(next.state.drafts).toEqual({ NX: draft() })
  })
})

describe('chipsLoadKey', () => {
  const project = { name: 'board', revision: 'rev1', jobs: [] as { id: string }[] }

  it('does not change when only the jobs change', () => {
    const withJobs = { ...project, jobs: [{ id: 'job1' }] }
    expect(chipsLoadKey(withJobs, 0)).toBe(chipsLoadKey(project, 0))
  })

  it('changes with the name, the revision and the retries', () => {
    const key = chipsLoadKey(project, 0)
    expect(chipsLoadKey({ ...project, name: 'other' }, 0)).not.toBe(key)
    expect(chipsLoadKey({ ...project, revision: 'rev2' }, 0)).not.toBe(key)
    expect(chipsLoadKey(project, 1)).not.toBe(key)
  })

  it('is stable without a project', () => {
    expect(chipsLoadKey(null, 0)).toBe(chipsLoadKey(null, 0))
  })
})

describe('requestLatest', () => {
  it('shows the latest revision and asks for the list again, even when the latest is already shown', () => {
    const showLatest = vi.fn()
    const reload = vi.fn()
    requestLatest(showLatest, reload)
    expect(showLatest).toHaveBeenCalledWith(null)
    expect(reload).toHaveBeenCalledTimes(1)
  })
})
