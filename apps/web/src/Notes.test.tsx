import { describe, expect, it, vi } from 'vitest'
import { isValidElement } from 'react'
import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { NotesView } from './Notes'
import { createNotesStore } from './projectNotes'
import type { NotesApi, NotesState, NotesStore } from './projectNotes'
import type { NoteWriter, ProjectNote } from './types'

const note: ProjectNote = {
  id: 'abc', text: 'A note', revision: '1234567890123456', version: 1,
  created: '2026-12-23T12:00:00Z', edited: null,
  author: { kind: 'agent', client: 'OpenCode', name: 'Dana', mine: false }, editor: null,
}
const now = new Date('2026-12-23T12:12:00Z')
function setup(notes: ProjectNote[] = [note]) {
  const api = { notes: async () => notes } as unknown as NotesApi
  const store = createNotesStore('board', api)
  const html = (canWrite = true, history: string[] = []) => renderToStaticMarkup(
    <NotesView state={store.getState()} store={store} history={history} canWrite={canWrite} onRevision={() => {}} now={now} />,
  )
  return { store, html }
}

type Props = Record<string, unknown>
function find(node: ReactNode, predicate: (props: Props, type: unknown) => boolean): Props | undefined {
  if (Array.isArray(node)) {
    for (const child of node) {
      const result = find(child, predicate)
      if (result) return result
    }
    return undefined
  }
  if (!isValidElement<Props>(node)) return undefined
  if (predicate(node.props, node.type)) return node.props
  if (typeof node.type === 'function') {
    if (['NoteBody', 'InlineConfirm'].includes(node.type.name)) return undefined
    return find((node.type as (props: Props) => ReactNode)(node.props), predicate)
  }
  return find(node.props.children as ReactNode, predicate)
}
function fakeStore(): NotesStore {
  return {
    getState: vi.fn(), subscribe: vi.fn(), load: vi.fn(), retry: vi.fn(), search: vi.fn(),
    openAdd: vi.fn(), openEdit: vi.fn(), type: vi.fn(), close: vi.fn(), keepWriting: vi.fn(),
    discard: vi.fn(), save: vi.fn(), askRemove: vi.fn(), keepNote: vi.fn(), remove: vi.fn(), focused: vi.fn(),
  } as unknown as NotesStore
}
function state(overrides: Partial<NotesState> = {}): NotesState {
  return { notes: [note], loadFailed: false, search: '', form: null, removal: null, message: '', focusId: null, ...overrides }
}
function tree(current: NotesState, store: NotesStore, onRevision = vi.fn(), canWrite = true) {
  return NotesView({ state: current, store, history: [], canWrite, onRevision, now })
}
function byId(node: ReactNode, id: string): Props {
  const result = find(node, props => props.id === id)
  if (!result) throw new Error(`Missing ${id}`)
  return result
}
function byText(node: ReactNode, text: string): Props {
  const result = find(node, (props, type) => type === 'button' && props.children === text)
  if (!result) throw new Error(`Missing button ${text}`)
  return result
}
function keyEvent(key: string, options: { ctrlKey?: boolean; metaKey?: boolean; composing?: boolean } = {}) {
  return { key, ctrlKey: !!options.ctrlKey, metaKey: !!options.metaKey, nativeEvent: { isComposing: !!options.composing }, stopPropagation: vi.fn(), preventDefault: vi.fn() }
}

describe('NotesView', () => {
  it('shows the loading state', () => {
    const store = createNotesStore('board', {} as NotesApi)
    const html = renderToStaticMarkup(<NotesView state={store.getState()} store={store} history={[]} canWrite onRevision={() => {}} now={new Date()} />)
    expect(html).toContain('Loading notes…')
    expect(html).toContain('id="notes-status"')
  })
  it('renders empty and viewer states', async () => {
    const { store, html } = setup([])
    await store.load()
    expect(html()).toContain('No notes yet')
    expect(html()).toContain("Notes don&#x27;t change the design.")
    expect(html()).toContain('id="notes-add"')
    expect(html(false)).toContain('Viewers cannot add or change notes.')
    expect(html(false)).not.toContain('id="notes-add"')
  })
  it('renders notes, metadata, revision, and viewer permissions', async () => {
    const { store, html } = setup()
    await store.load()
    expect(html()).toContain('Edit note by OpenCode, 12 min ago')
    expect(html()).toContain('for Dana')
    expect(html()).toContain('View revision 123456789012')
    expect(html()).toContain('dateTime="2026-12-23T12:00:00Z"')
    expect(html(true, ['different'])).not.toContain('View revision')
    expect(html(false)).not.toContain('note-edit-abc')
    expect(html(false)).not.toContain('note-remove-abc')
  })
  it('renders search, composer, and one-form restriction', async () => {
    const { store, html } = setup()
    await store.load()
    store.search('unmatched')
    expect(html()).toContain('No notes match &quot;unmatched&quot;.')
    expect(html()).toContain('Clear search')
    store.search('')
    store.openAdd()
    expect(html()).toContain('Everyone with access to this project')
    expect(html()).toContain('aria-disabled="true"')
    expect(html()).toContain('Finish the open note first.')
    store.type('Hello')
    store.close()
    expect(html()).toContain('Discard this note? Your text will be lost.')
  })
  it('renders removal confirmation and loading failure', async () => {
    const { store, html } = setup()
    await store.load()
    store.askRemove('abc')
    expect(html()).toContain('Remove this note for everyone, including agents?')
    const failed = createNotesStore('board', { notes: async () => { throw new Error('offline') } } as unknown as NotesApi)
    await failed.load()
    const output = renderToStaticMarkup(<NotesView state={failed.getState()} store={failed} history={[]} canWrite onRevision={() => {}} now={now} />)
    expect(output).toContain('Couldn&#x27;t load notes')
    expect(output).toContain('Retry')
  })
  it('renders changed and removed conflicts without losing the draft', async () => {
    let current = [note]
    const store = createNotesStore('board', { notes: async () => current } as unknown as NotesApi)
    const render = () => renderToStaticMarkup(<NotesView state={store.getState()} store={store} history={[]} canWrite onRevision={() => {}} now={now} />)
    await store.load()
    store.openEdit('abc')
    store.type('My draft')
    current = [{ ...note, version: 2, text: 'Their text' }]
    await store.load()
    expect(render()).toContain('OpenCode changed this note while you were editing.')
    expect(render()).toContain('Their version:')
    expect(render()).toContain('Replace with mine')
    expect(render()).toContain('Keep theirs')
    expect(render()).toContain('My draft')
    current = []
    await store.load()
    expect(render()).toContain('This note was removed while you were editing.')
    expect(render()).toContain('Save as new note')
    expect(render()).toContain('My draft')
  })
  it('places confirmation instead of actions and exposes conflict and field descriptions', async () => {
    let current = [note]
    const store = createNotesStore('board', { notes: async () => current } as unknown as NotesApi)
    const render = () => renderToStaticMarkup(<NotesView state={store.getState()} store={store} history={[]} canWrite onRevision={() => {}} now={now} />)
    await store.load()
    store.askRemove('abc')
    expect(render()).not.toContain('id="note-remove-abc"')
    expect(render()).toMatch(/record-actions[^]*Remove this note for everyone/)
    store.keepNote()
    store.openEdit('abc')
    store.type('Mine')
    current = [{ ...note, version: 2, text: 'Theirs' }]
    await store.load()
    expect(render()).toContain('aria-label="Their version"')
    expect(render()).toContain('role="alert"')
    expect(render()).toContain('class="sr-only"')
  })
})

describe('Notes interactions', () => {
  const form = { note: null, text: 'Draft', status: 'open' as const, error: null }
  it.each([{ ctrlKey: true }, { metaKey: true }])('saves on modifier Enter: %o', options => {
    const store = fakeStore()
    const handler = byId(tree(state({ form }), store), 'notes-composer').onKeyDown as (event: ReturnType<typeof keyEvent>) => void
    const event = keyEvent('Enter', options)
    handler(event)
    expect(store.save).toHaveBeenCalledTimes(1)
    expect(event.preventDefault).toHaveBeenCalledOnce()
  })
  it('ignores plain Enter, composition, and conflict shortcuts', () => {
    const store = fakeStore()
    const handler = byId(tree(state({ form }), store), 'notes-composer').onKeyDown as (event: ReturnType<typeof keyEvent>) => void
    handler(keyEvent('Enter'))
    handler(keyEvent('Enter', { ctrlKey: true, composing: true }))
    handler(keyEvent('Enter', { metaKey: true, composing: true }))
    const conflict = state({ notes: [{ ...note, version: 2 }], form: { ...form, note } })
    const conflictHandler = byId(tree(conflict, store), 'note-form-abc').onKeyDown as typeof handler
    conflictHandler(keyEvent('Enter', { ctrlKey: true }))
    conflictHandler(keyEvent('Enter', { metaKey: true }))
    expect(store.save).not.toHaveBeenCalled()
  })
  it('stops Escape and closes or asks, except in composition', async () => {
    const { store } = setup()
    await store.load()
    store.openAdd()
    let handler = byId(tree(store.getState(), store), 'notes-composer').onKeyDown as (event: ReturnType<typeof keyEvent>) => void
    const composed = keyEvent('Escape', { composing: true })
    handler(composed)
    expect(composed.stopPropagation).not.toHaveBeenCalled()
    expect(store.getState().form).not.toBeNull()
    const escape = keyEvent('Escape')
    handler(escape)
    expect(escape.stopPropagation).toHaveBeenCalledOnce()
    expect(store.getState().form).toBeNull()
    store.openAdd()
    store.type('draft')
    handler = byId(tree(store.getState(), store), 'notes-composer').onKeyDown as typeof handler
    handler(keyEvent('Escape'))
    expect(store.getState().form?.status).toBe('discarding')
  })
  it('keeps Add and Edit disabled but focusable while a form is open', () => {
    const store = fakeStore()
    const view = tree(state({ form }), store)
    for (const id of ['notes-add', 'note-edit-abc']) {
      const button = byId(view, id)
      expect(button['aria-disabled']).toBe(true)
      expect(button['aria-describedby']).toBe('notes-form-description')
      expect(button.disabled).toBeUndefined()
      ;(button.onClick as () => void)()
    }
    expect(store.openAdd).not.toHaveBeenCalled()
    expect(store.openEdit).not.toHaveBeenCalled()
  })
  it('renders saving and error states with descriptions and dismiss', () => {
    const store = fakeStore()
    const saving = tree(state({ form: { ...form, status: 'saving' } }), store)
    expect(byId(saving, 'notes-new').readOnly).toBe(true)
    expect(byText(saving, 'Saving…').disabled).toBe(true)
    expect(byText(saving, 'Cancel').disabled).toBe(true)
    const error = tree(state({ form: { ...form, error: "Couldn't save the note. Offline" } }), store)
    expect(byId(error, 'notes-new')['aria-describedby']).toContain('notes-composer-error')
    const banner = find(error, props => props.id === 'notes-composer-error')!
    ;(banner.onDismiss as () => void)()
    expect(store.type).toHaveBeenCalledWith('Draft')
    const html = renderToStaticMarkup(error)
    expect(html).toContain("Couldn&#x27;t save the note. Offline")
    expect(html).toContain('Dismiss')
    const failed = tree(state({ removal: { id: 'abc', status: 'failed', error: "Couldn't remove the note. Offline" } }), store)
    expect(renderToStaticMarkup(failed)).toContain("Couldn&#x27;t remove the note. Offline")
    expect(renderToStaticMarkup(failed)).toContain('Dismiss')
  })
  it('replaces removal buttons with confirmation and wires both actions', () => {
    const store = fakeStore()
    const view = tree(state({ removal: { id: 'abc', status: 'asking', error: null } }), store)
    expect(find(view, props => props.id === 'note-remove-abc')).toBeUndefined()
    const confirm = find(view, props => props.confirmLabel === 'Remove note')!
    ;(confirm.onConfirm as () => void)()
    ;(confirm.onCancel as () => void)()
    expect(store.remove).toHaveBeenCalledOnce()
    expect(store.keepNote).toHaveBeenCalledOnce()
  })
  it('wires conflict actions and prevents saving too-long text', () => {
    const store = fakeStore()
    for (const [notes, cancel, save] of [
      [[{ ...note, version: 2 }], 'Keep theirs', 'Replace with mine'],
      [[], 'Discard', 'Save as new note'],
    ] as const) {
      const view = tree(state({ notes: [...notes], form: { ...form, note } }), store)
      ;(byText(view, cancel).onClick as () => void)()
      expect(byText(view, save).disabled).toBe(false)
      ;(byId(view, 'note-form-abc').onSubmit as (event: { preventDefault: () => void }) => void)({ preventDefault: vi.fn() })
    }
    expect(store.discard).toHaveBeenCalledTimes(2)
    expect(store.save).toHaveBeenCalledTimes(2)
    const near = tree(state({ form: { ...form, text: 'x'.repeat(7880) } }), store)
    expect(renderToStaticMarkup(near)).toContain('120 characters left')
    expect(byId(near, 'notes-new')['aria-describedby']).toContain('notes-new-length')
    const over = tree(state({ form: { ...form, text: 'x'.repeat(8035) } }), store)
    expect(renderToStaticMarkup(over)).toContain('35 characters over the limit')
    expect(byText(over, 'Save note').disabled).toBe(true)
  })
  it('wires retry and full revision and exposes both dates', () => {
    const store = fakeStore()
    const retry = tree(state({ notes: null, loadFailed: true }), store)
    ;(byText(retry, 'Retry').onClick as () => void)()
    expect(store.retry).toHaveBeenCalledOnce()
    const onRevision = vi.fn()
    const edited = { ...note, edited: '2026-12-23T12:10:00Z' }
    const view = tree(state({ notes: [edited] }), store, onRevision)
    const revision = find(view, props => props['aria-label'] === 'View revision 123456789012')!
    ;(revision.onClick as () => void)()
    expect(onRevision).toHaveBeenCalledWith(note.revision)
    const html = renderToStaticMarkup(view)
    for (const date of [edited.created, edited.edited]) {
      expect(html).toContain(`dateTime="${date}"`)
      expect(html).toContain(`title="${new Date(date).toLocaleString()}"`)
    }
  })
  it('clears search and returns focus to the search field', () => {
    const store = fakeStore()
    const focus = vi.fn()
    vi.stubGlobal('document', { getElementById: vi.fn(() => ({ focus })) })
    try {
      const view = tree(state({ search: 'missing' }), store)
      ;(byText(view, 'Clear search').onClick as () => void)()
      expect(store.search).toHaveBeenCalledWith('')
      expect(document.getElementById).toHaveBeenCalledWith('notes-search')
      expect(focus).toHaveBeenCalledOnce()
    } finally {
      vi.unstubAllGlobals()
    }
  })
  it('connects only rendered field descriptions and alerts conflicts', () => {
    const store = fakeStore()
    const composer = tree(state({ form: { ...form, error: 'Oops', text: 'x'.repeat(7880) } }), store)
    expect(byId(composer, 'notes-new')['aria-describedby']).toBe('notes-new-hint notes-new-length notes-composer-error')
    const edit = tree(state({ form: { ...form, note } }), store)
    expect(byId(edit, 'note-text-abc')['aria-describedby']).toBeUndefined()
    expect(renderToStaticMarkup(edit)).toContain('<label for="note-text-abc" class="sr-only">Note</label>')
    for (const notes of [[{ ...note, version: 2 }], []]) {
      const html = renderToStaticMarkup(tree(state({ notes, form: { ...form, note } }), store))
      expect(html).toContain('role="alert"')
      if (notes.length) expect(html).toContain('role="region" aria-label="Their version"')
    }
  })
  it.each([
    [{ kind: 'person', client: null, name: null, mine: true }, 'You', false, ''],
    [{ kind: 'person', client: null, name: 'Dana', mine: false }, 'Dana', false, ''],
    [{ kind: 'person', client: null, name: null, mine: false }, 'Someone', false, ''],
    [{ kind: 'agent', client: 'OpenCode', name: 'Dana', mine: true }, 'OpenCode', true, ''],
    [{ kind: 'agent', client: 'OpenCode', name: 'Dana', mine: false }, 'OpenCode', true, 'for Dana'],
    [{ kind: 'agent', client: null, name: null, mine: false }, 'Agent', false, ''],
  ] satisfies [NoteWriter, string, boolean, string][])('renders writer %o', (author, label, tag, account) => {
    const html = renderToStaticMarkup(tree(state({ notes: [{ ...note, author }] }), fakeStore()))
    expect(html).toContain(`<strong>${label}</strong>`)
    expect(html.includes('data-variant="tag">Agent')).toBe(tag)
    if (account) expect(html).toContain(account)
    else expect(html).not.toContain('for Dana')
  })
  it.each([
    [null, ''], [{ kind: 'person', client: null, name: null, mine: true }, ' by you'],
    [{ kind: 'person', client: null, name: 'Dana', mine: false }, ' by Dana'],
    [{ kind: 'agent', client: 'OpenCode', name: null, mine: false }, ' by OpenCode'],
    [{ kind: 'agent', client: null, name: null, mine: false }, ' by an agent'],
  ] satisfies [NoteWriter | null, string][])('renders edited writer %o', (editor, suffix) => {
    const html = renderToStaticMarkup(tree(state({ notes: [{ ...note, edited: '2026-12-23T12:10:00Z', editor }] }), fakeStore()))
    expect(html).toContain(`2 min ago</time>${suffix}</span>`)
  })
  it('shows no viewer actions in loading, empty, list, and filtered states', () => {
    for (const current of [state({ notes: null }), state({ notes: [] }), state(), state({ search: 'missing' })]) {
      const html = renderToStaticMarkup(tree(current, fakeStore(), vi.fn(), false))
      expect(html).not.toContain('id="notes-add"')
      expect(html).not.toContain('id="note-edit-abc"')
      expect(html).not.toContain('id="note-remove-abc"')
    }
  })
})
