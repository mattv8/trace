import { expect, test, vi } from 'vitest'
import { ApiError } from './api'
import { createNotesStore, formConflict, visibleNotes, lengthHint, writerLabel, statusMessage, accountLabel, countLabel, canSave } from './projectNotes'
import type { NotesApi } from './projectNotes'
import type { ProjectNote } from './types'

test('length hint supports a custom limit and threshold', () => {
  expect(lengthHint('abc', 10, 6)).toBeNull()
  expect(lengthHint('abcd', 10, 6)).toBe('6 characters left')
  expect(lengthHint('😀😀', 1, 2)).toBe('1 character over the limit')
})

const note = (id: string, text = id, version = 1): ProjectNote => ({
  id, text, version, revision: 'revision', created: `2026-01-0${id}T00:00:00Z`, edited: null,
  author: { kind: 'person', client: null, name: 'Dana', mine: false }, editor: null,
})
function fakeApi(): NotesApi {
  return { notes: vi.fn().mockResolvedValue([note('3'), note('2'), note('1')]),
    addNote: vi.fn().mockResolvedValue(note('4')), editNote: vi.fn().mockResolvedValue(note('2', 'changed', 2)),
    removeNote: vi.fn().mockResolvedValue(undefined) }
}

test('keeps draft across reload conflicts and replaces against the latest version', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.openEdit('2')
  store.type('my draft')
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('2', 'theirs', 2), note('1')])
  await store.load()
  expect(formConflict(store.getState())).toBe('changed')
  expect(store.getState().form?.text).toBe('my draft')
  await store.save()
  expect(api.editNote).toHaveBeenCalledWith('board', '2', 'my draft', 2)
  expect(store.getState().focusId).toBe('note-2')
})

test('ignores stale loads after a write and avoids duplicate saves', async () => {
  const api = fakeApi()
  let resolve!: (notes: ProjectNote[]) => void
  vi.mocked(api.notes).mockReturnValue(new Promise(r => { resolve = r }))
  const store = createNotesStore('board', api)
  const load = store.load()
  store.openAdd()
  store.type('draft')
  await Promise.all([store.save(), store.save()])
  resolve([])
  await load
  expect(api.addNote).toHaveBeenCalledTimes(1)
  expect(store.getState().notes?.map(n => n.id)).toEqual(['4'])
})

test('reloads on edit conflict and preserves the text even when reload fails', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.openEdit('2')
  store.type('draft')
  vi.mocked(api.editNote).mockRejectedValue(new ApiError(409, 'Changed', 'note-changed'))
  vi.mocked(api.notes).mockRejectedValue(new Error('offline'))
  await store.save()
  expect(store.getState().form).toMatchObject({ text: 'draft', status: 'open', error: "Couldn't save the note. Changed" })
})

test('keeps removed edits visible and saves them as new', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.openEdit('2')
  store.type('draft')
  store.search('other')
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('1')])
  await store.load()
  expect(formConflict(store.getState())).toBe('removed')
  expect(visibleNotes(store.getState()).map(n => n.id)).toEqual(['2'])
  await store.save()
  expect(api.addNote).toHaveBeenCalledWith('board', 'draft')
  expect(store.getState().search).toBe('')
})

test('removal focuses the next visible note and treats 404 as success', async () => {
  const api = fakeApi()
  vi.mocked(api.removeNote).mockRejectedValue(new ApiError(404, 'missing'))
  const store = createNotesStore('board', api)
  await store.load()
  store.askRemove('2')
  await store.remove()
  expect(store.getState()).toMatchObject({ focusId: 'note-1', message: 'Note removed.' })
})

test('counts Unicode and formats writer and search status', async () => {
  expect(lengthHint('😀'.repeat(7999))).toBe('1 character left')
  expect(lengthHint('a'.repeat(9200))).toBe('1,200 characters over the limit')
  expect(writerLabel({ kind: 'agent', client: null, name: null, mine: false }, 'start')).toBe('An agent')
  const store = createNotesStore('board', fakeApi())
  await store.load()
  store.search('2')
  expect(statusMessage(store.getState())).toBe('1 note matches')
})

test('drops out of order loads and reports only initial load failure', async () => {
  const api = fakeApi()
  let first!: (notes: ProjectNote[]) => void
  vi.mocked(api.notes).mockReturnValueOnce(new Promise(resolve => { first = resolve })).mockResolvedValueOnce([note('1')])
  const store = createNotesStore('board', api)
  const pending = store.load()
  await store.load()
  const current = store.getState()
  first([note('2')])
  await pending
  expect(store.getState()).toBe(current)
  vi.mocked(api.notes).mockRejectedValue(new Error('offline'))
  await store.load()
  expect(store.getState()).toBe(current)
  const empty = createNotesStore('board', api)
  await empty.load()
  expect(empty.getState().loadFailed).toBe(true)
  vi.mocked(api.notes).mockResolvedValue([])
  await empty.retry()
  expect(empty.getState()).toMatchObject({ notes: [], loadFailed: false })
})

test('handles conflict reloads and 404 on edit without losing the draft', async () => {
  for (const error of [new ApiError(409, 'Changed', 'note-changed'), new ApiError(404, 'Gone')]) {
    const api = fakeApi()
    const store = createNotesStore('board', api)
    await store.load()
    store.openEdit('2')
    store.type('draft')
    vi.mocked(api.editNote).mockRejectedValue(error)
    vi.mocked(api.notes).mockResolvedValue(error.status === 404 ? [note('1')] : [note('2', 'new', 2)])
    await store.save()
    expect(api.editNote).toHaveBeenCalledWith('board', '2', 'draft', 1)
    expect(api.notes).toHaveBeenCalledTimes(2)
    expect(formConflict(store.getState())).toBe(error.status === 404 ? 'removed' : 'changed')
    expect(store.getState().form).toMatchObject({ text: 'draft', status: 'open', error: null })
  }
})

test('discard confirmation, single form, listeners, and removal focus', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  const listener = vi.fn()
  const unsubscribe = store.subscribe(listener)
  await store.load()
  store.openEdit('2')
  store.openAdd()
  expect(store.getState().form?.note?.id).toBe('2')
  store.askRemove('2')
  expect(store.getState().removal).toBeNull()
  store.type('draft')
  store.close()
  expect(store.getState().form?.status).toBe('discarding')
  store.keepWriting()
  store.close()
  store.discard()
  expect(store.getState().focusId).toBe('note-edit-2')
  for (const [id, focus] of [['3', 'note-2'], ['2', 'note-1'], ['1', 'notes-add']]) {
    store.askRemove(id)
    await store.remove()
    expect(store.getState().focusId).toBe(focus)
  }
  expect(listener).toHaveBeenCalled()
  unsubscribe()
})

test('reports removal conflicts and focuses when a pending removal disappears', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.askRemove('2')
  vi.mocked(api.removeNote).mockRejectedValue(new ApiError(409, 'changed'))
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('2', 'new', 2), note('1')])
  await store.remove()
  expect(store.getState().removal).toMatchObject({ status: 'failed', error: "This note changed, so it wasn't removed. Read the new version first." })
  store.keepNote()
  expect(store.getState().focusId).toBe('note-remove-2')
  store.askRemove('2')
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('1')])
  await store.load()
  expect(store.getState()).toMatchObject({ removal: null, focusId: 'note-remove-2' })
})

test('validates trimmed input, labels writers, and matches author names', async () => {
  const validation = createNotesStore('board', fakeApi())
  validation.openAdd()
  validation.type('  ')
  expect(canSave(validation.getState())).toBe(false)
  validation.type('😀'.repeat(8001))
  expect(canSave(validation.getState())).toBe(false)
  expect(lengthHint('a'.repeat(7499))).toBeNull()
  const person = { kind: 'person' as const, name: null, client: null, mine: false }
  expect(writerLabel(person, 'middle')).toBe('someone')
  expect(writerLabel({ ...person, mine: true }, 'middle')).toBe('you')
  expect(writerLabel({ ...person, name: 'Dana' }, 'start')).toBe('Dana')
  const agent = { ...person, kind: 'agent' as const, client: 'OpenCode', name: 'Dana' }
  expect(writerLabel(agent, 'title')).toBe('OpenCode')
  expect(accountLabel(agent)).toBe('for Dana')
  expect(accountLabel({ ...agent, mine: true })).toBeNull()
  const store = createNotesStore('board', fakeApi())
  await store.load()
  store.search('DANA')
  expect(countLabel(store.getState())).toBe('3 of 3 notes')
  store.search('missing')
  expect(statusMessage(store.getState())).toBe('No notes match')
})

test('failed save and remove keep the relevant text and show errors', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.openAdd()
  store.type('draft')
  vi.mocked(api.addNote).mockRejectedValue(new Error('offline'))
  await store.save()
  expect(store.getState().form).toMatchObject({ text: 'draft', error: "Couldn't save the note. offline" })
  store.discard()
  store.askRemove('1')
  vi.mocked(api.removeNote).mockRejectedValue(new Error('offline'))
  await store.remove()
  expect(store.getState().removal).toMatchObject({ status: 'failed', error: "Couldn't remove the note. offline" })
})

test('focuses the newer note after removing the last visible record', async () => {
  const store = createNotesStore('board', fakeApi())
  await store.load()
  store.askRemove('1')
  await store.remove()
  expect(store.getState().focusId).toBe('note-2')
})

test('unchanged conflicted text can be saved, and unchanged comparisons trim whitespace', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.openEdit('2')
  store.type(' 2 ')
  expect(canSave(store.getState())).toBe(false)
  store.type('2')
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('1')])
  await store.load()
  expect(canSave(store.getState())).toBe(true)
  await store.save()
  expect(api.addNote).toHaveBeenCalledWith('board', '2')
})

test('an untouched form follows a newer version but keeps a touched draft', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.openEdit('2')
  vi.mocked(api.notes).mockResolvedValue([note('2', 'new version', 2)])
  await store.load()
  expect(store.getState().form).toMatchObject({ note: { version: 2 }, text: 'new version' })
  expect(formConflict(store.getState())).toBeNull()
  store.type('draft')
  vi.mocked(api.notes).mockResolvedValue([note('2', 'newer', 3)])
  await store.load()
  expect(store.getState().form?.text).toBe('draft')
  expect(formConflict(store.getState())).toBe('changed')
})

test('typing in a discard question resumes editing', () => {
  const store = createNotesStore('board', fakeApi())
  store.openAdd()
  store.type('draft')
  store.close()
  store.type('draft extended')
  expect(store.getState().form).toMatchObject({ status: 'open', text: 'draft extended' })
})

test('keep writing returns focus to the active field', async () => {
  const store = createNotesStore('board', fakeApi())
  await store.load()
  store.openEdit('2')
  store.focused()
  store.type('draft')
  store.close()
  store.keepWriting()
  expect(store.getState().focusId).toBe('note-text-2')
})

test('loads close missing removal questions without focusing or interrupting a running removal', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.askRemove('2')
  store.focused()
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('1')])
  await store.load()
  expect(store.getState()).toMatchObject({ removal: null, focusId: null })
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('2'), note('1')])
  await store.load()
  let finish!: () => void
  vi.mocked(api.removeNote).mockReturnValue(new Promise(resolve => { finish = resolve }))
  store.askRemove('2')
  const removing = store.remove()
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('1')])
  await store.load()
  expect(store.getState().removal?.status).toBe('removing')
  expect(store.getState().focusId).toBeNull()
  finish()
  await removing
})

test('removal uses original focus target and 409 with a missing note succeeds', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.askRemove('2')
  let reject!: (error: Error) => void
  vi.mocked(api.removeNote).mockReturnValue(new Promise((_, fail) => { reject = fail }))
  const removing = store.remove()
  store.search('3')
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('1')])
  reject(new ApiError(409, 'changed'))
  await removing
  expect(store.getState()).toMatchObject({ removal: null, message: 'Note removed.', focusId: 'note-1' })
})

test('a later load revealing conflict clears an earlier save error', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.openEdit('2')
  store.type('draft')
  vi.mocked(api.editNote).mockRejectedValue(new Error('offline'))
  await store.save()
  expect(store.getState().form?.error).toBe("Couldn't save the note. offline")
  vi.mocked(api.notes).mockResolvedValue([note('2', 'theirs', 2)])
  await store.load()
  expect(store.getState().form).toMatchObject({ text: 'draft', error: null })
})

test('preserves server order and inserts only a removed edit by plain created order', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  vi.mocked(api.notes).mockResolvedValue([note('1'), note('3'), note('2')])
  await store.load()
  expect(visibleNotes(store.getState()).map(item => item.id)).toEqual(['1', '3', '2'])
  store.openEdit('2')
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('1')])
  await store.load()
  expect(visibleNotes(store.getState()).map(item => item.id)).toEqual(['3', '2', '1'])
})

test('forms and removal questions cannot be open together', async () => {
  const store = createNotesStore('board', fakeApi())
  await store.load()
  store.openAdd()
  store.askRemove('1')
  expect(store.getState().removal).toBeNull()
  store.close()
  store.askRemove('1')
  store.openEdit('2')
  expect(store.getState().removal).toBeNull()
  store.close()
  store.askRemove('1')
  store.openAdd()
  expect(store.getState().removal).toBeNull()
})

test('search counts exclude forced visible and removed edit records', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.openEdit('2')
  store.type('draft')
  store.search('zzz')
  expect(visibleNotes(store.getState())).toHaveLength(1)
  expect(countLabel(store.getState())).toBe('0 of 3 notes')
  expect(statusMessage(store.getState())).toBe('No notes match')
  vi.mocked(api.notes).mockResolvedValue([note('3'), note('1')])
  await store.load()
  expect(countLabel(store.getState())).toBe('0 of 2 notes')
  expect(statusMessage(store.getState())).toBe('No notes match')
})

test('failed saves and removals focus their action targets', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.openEdit('2')
  store.type('draft')
  store.focused()
  vi.mocked(api.editNote).mockRejectedValue(new Error('offline'))
  await store.save()
  expect(store.getState().focusId).toBe('note-text-2')
  store.discard()
  store.askRemove('1')
  store.focused()
  vi.mocked(api.removeNote).mockRejectedValue(new Error('offline'))
  await store.remove()
  expect(store.getState().focusId).toBe('note-remove-1')
})

test('removal uses the version seen when the question opened', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.askRemove('2')
  expect(store.getState().removal).toMatchObject({ version: 1 })
  vi.mocked(api.notes).mockResolvedValue([note('2', 'new', 2)])
  await store.load()
  await store.remove()
  expect(api.removeNote).toHaveBeenCalledWith('board', '2', 1)
})

test('close ignores whitespace-only changes to an edit', async () => {
  const store = createNotesStore('board', fakeApi())
  await store.load()
  store.openEdit('2')
  store.type(' 2 ')
  store.close()
  expect(store.getState()).toMatchObject({ form: null, focusId: 'note-edit-2' })
})

test('dismissError clears the error without changing a discarding draft', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  store.openAdd()
  store.type('draft')
  vi.mocked(api.addNote).mockRejectedValue(new Error('offline'))
  await store.save()
  store.close()
  expect(store.getState().form?.error).toBe("Couldn't save the note. offline")
  store.dismissError()
  expect(store.getState().form).toMatchObject({ text: 'draft', status: 'discarding', error: null })
})

test('opening a form does not cancel a running removal', async () => {
  const api = fakeApi()
  let finish!: () => void
  vi.mocked(api.removeNote).mockReturnValue(new Promise(resolve => { finish = resolve }))
  const store = createNotesStore('board', api)
  await store.load()
  store.askRemove('1')
  const removing = store.remove()
  store.openAdd()
  expect(store.getState().removal?.status).toBe('removing')
  finish()
  await removing
  expect(store.getState().form).toMatchObject({ text: '' })
})

test('conflict removal and new-note save failures focus their controls', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  store.askRemove('1')
  store.focused()
  vi.mocked(api.removeNote).mockRejectedValue(new ApiError(409, 'changed'))
  await store.remove()
  expect(store.getState().focusId).toBe('note-remove-1')
  store.keepNote()
  store.openAdd()
  store.type('draft')
  store.focused()
  vi.mocked(api.addNote).mockRejectedValue(new Error('offline'))
  await store.save()
  expect(store.getState().focusId).toBe('notes-new')
})

test('opening a form clears a failed removal but not a running one', async () => {
  const api = fakeApi()
  const store = createNotesStore('board', api)
  await store.load()
  vi.mocked(api.removeNote).mockRejectedValueOnce(new Error('offline'))
  store.askRemove('2')
  await store.remove()
  expect(store.getState().removal?.status).toBe('failed')
  store.openEdit('2')
  expect(store.getState().removal).toBeNull()
  store.close()
  let finish!: () => void
  vi.mocked(api.removeNote).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  store.askRemove('2')
  const removing = store.remove()
  store.openAdd()
  expect(store.getState().removal?.status).toBe('removing')
  finish()
  await removing
})

test('a removal that ends while a form is open leaves the focus in the form', async () => {
  for (const outcome of ['removed', 'failed'] as const) {
    const api = fakeApi()
    const store = createNotesStore('board', api)
    await store.load()
    let settle!: () => void
    vi.mocked(api.removeNote).mockReturnValueOnce(new Promise((resolve, reject) => {
      settle = outcome === 'removed' ? resolve : () => reject(new Error('offline'))
    }))
    store.askRemove('2')
    const removing = store.remove()
    store.openAdd()
    store.type('typing on')
    store.focused()
    settle()
    await removing
    expect(store.getState(), outcome).toMatchObject({ focusId: null, form: { text: 'typing on', status: 'open' } })
    expect(store.getState().notes?.some(item => item.id === '2'), outcome).toBe(outcome === 'failed')
  }
})
