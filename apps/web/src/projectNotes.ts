import { ApiError } from './api'
import type { createApi } from './api'
import type { NoteWriter, ProjectNote } from './types'

export type NotesApi = Pick<ReturnType<typeof createApi>, 'notes' | 'addNote' | 'editNote' | 'removeNote'>

export const MAX_NOTE_LENGTH = 8000

export interface NoteForm {
  note: ProjectNote | null
  text: string
  status: 'open' | 'saving' | 'discarding'
  error: string | null
}

export interface NoteRemoval {
  id: string
  version: number
  status: 'asking' | 'removing' | 'failed'
  error: string | null
}

export interface NotesState {
  notes: ProjectNote[] | null
  loadFailed: boolean
  search: string
  form: NoteForm | null
  removal: NoteRemoval | null
  message: string
  focusId: string | null
}

export interface NotesStore {
  getState(): NotesState
  subscribe(listener: () => void): () => void
  load(): Promise<void>
  retry(): Promise<void>
  search(text: string): void
  openAdd(): void
  openEdit(id: string): void
  type(text: string): void
  dismissError(): void
  close(): void
  keepWriting(): void
  discard(): void
  save(): Promise<void>
  askRemove(id: string): void
  keepNote(): void
  remove(): Promise<void>
  focused(): void
}

export function latestVersion(state: NotesState): ProjectNote | null {
  const id = state.form?.note?.id
  return state.notes?.find(note => note.id === id) ?? null
}

export function formConflict(state: NotesState): 'changed' | 'removed' | null {
  const original = state.form?.note
  if (!original || state.notes === null) return null
  const latest = latestVersion(state)
  return !latest ? 'removed' : latest.version !== original.version ? 'changed' : null
}

export function writerLabel(writer: NoteWriter, place: 'title' | 'start' | 'middle'): string {
  if (writer.kind === 'agent') return writer.client || (place === 'title' ? 'Agent' : place === 'start' ? 'An agent' : 'an agent')
  if (writer.mine) return place === 'middle' ? 'you' : 'You'
  return writer.name || (place === 'middle' ? 'someone' : 'Someone')
}

export function accountLabel(writer: NoteWriter): string | null {
  return writer.kind === 'agent' && !writer.mine && writer.name ? `for ${writer.name}` : null
}

function matcher(search: string): (note: ProjectNote) => boolean {
  const query = search.trim().toLowerCase()
  return note => !query || [note.text, writerLabel(note.author, 'title'), note.author.client, note.author.name]
    .some(value => value?.toLowerCase().includes(query))
}

function matches(note: ProjectNote, search: string): boolean {
  return matcher(search)(note)
}

interface SearchResult {
  count: number
  visible: ProjectNote[]
}

let searched: { notes: ProjectNote[] | null; search: string; edited: ProjectNote | null | undefined; result: SearchResult } | null = null

/** One pass over the notes per change of notes, search or open note. The toolbar, live region and list share it. */
function searchResult(state: NotesState): SearchResult {
  const edited = state.form?.note
  if (searched?.notes === state.notes && searched.search === state.search && searched.edited === edited) return searched.result
  const matching = matcher(state.search)
  const base = state.notes ?? []
  const hits = new Set<ProjectNote>()
  for (const note of base) if (matching(note)) hits.add(note)
  const notes = [...base]
  if (edited && !base.some(note => note.id === edited.id)) {
    const index = notes.findIndex(note => note.created < edited.created)
    notes.splice(index < 0 ? notes.length : index, 0, edited)
  }
  const result = { count: hits.size, visible: notes.filter(note => note.id === edited?.id || hits.has(note)) }
  searched = { notes: state.notes, search: state.search, edited, result }
  return result
}

export function visibleNotes(state: NotesState): readonly ProjectNote[] {
  return searchResult(state).visible
}

export function canSave(state: NotesState): boolean {
  const form = state.form
  if (!form || form.status !== 'open') return false
  const text = form.text.trim()
  const length = Array.from(text).length
  return length > 0 && length <= MAX_NOTE_LENGTH && (!form.note || formConflict(state) !== null || text !== form.note.text.trim())
}

export function lengthHint(text: string, limit = MAX_NOTE_LENGTH, from = 500): string | null {
  const remaining = limit - Array.from(text.trim()).length
  if (remaining > from) return null
  const count = Math.abs(remaining).toLocaleString('en-US')
  const unit = Math.abs(remaining) === 1 ? 'character' : 'characters'
  return remaining < 0 ? `${count} ${unit} over the limit` : `${count} ${unit} left`
}

export function countLabel(state: NotesState): string {
  const total = state.notes?.length ?? 0
  const count = state.search.trim() ? `${searchResult(state).count} of ${total}` : `${total}`
  return `${count} ${total === 1 ? 'note' : 'notes'}`
}

export function statusMessage(state: NotesState): string {
  if (state.message) return state.message
  if (!state.search.trim()) return ''
  const count = searchResult(state).count
  return count === 0 ? 'No notes match' : count === 1 ? '1 note matches' : `${count} notes match`
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function removalFocus(state: NotesState, id: string): string {
  const visible = visibleNotes(state)
  const index = visible.findIndex(note => note.id === id)
  const next = index < 0 ? undefined : visible[index + 1] ?? visible[index - 1]
  return next ? `note-${next.id}` : 'notes-add'
}

export function createNotesStore(name: string, api: NotesApi): NotesStore {
  let state: NotesState = { notes: null, loadFailed: false, search: '', form: null, removal: null, message: '', focusId: null }
  let loadSequence = 0
  let writeSequence = 0
  const listeners = new Set<() => void>()
  function update(value: Partial<NotesState>) {
    if (Object.entries(value).every(([key, item]) => state[key as keyof NotesState] === item)) return
    state = { ...state, ...value }
    listeners.forEach(listener => listener())
  }
  async function load(): Promise<boolean> {
    const sequence = ++loadSequence
    const writes = writeSequence
    try {
      const notes = await api.notes(name)
      if (sequence !== loadSequence || writes !== writeSequence) return false
      const removal = state.removal
      const removed = removal && removal.status !== 'removing' && !notes.some(note => note.id === removal.id)
      let form = state.form
      if (form?.note) {
        const latest = notes.find(note => note.id === form!.note!.id)
        if (latest && latest.version !== form.note.version && form.status !== 'saving' && form.text === form.note.text) {
          form = { ...form, note: latest, text: latest.text, error: null }
        } else if ((!latest || latest.version !== form.note.version) && form.error) {
          form = { ...form, error: null }
        }
      }
      update({ notes, loadFailed: false, form, ...(removed ? { removal: null } : {}) })
      return true
    } catch {
      if (sequence === loadSequence && writes === writeSequence && state.notes === null) update({ loadFailed: true })
      return false
    }
  }
  function withoutSettledRemoval(): Partial<NotesState> {
    return state.removal && state.removal.status !== 'removing' ? { removal: null } : {}
  }
  // The person may have opened a form while the request ran; the focus then stays there.
  function removalFocusTarget(focusId: string): Partial<NotesState> {
    return state.form ? {} : { focusId }
  }
  function discard() {
    const form = state.form
    if (!form || form.status === 'saving') return
    const id = form.note && formConflict(state) !== 'removed' ? `note-edit-${form.note.id}` : 'notes-add'
    update({ form: null, focusId: id })
  }
  async function save() {
    const form = state.form
    if (!form || !canSave(state)) return
    const conflict = formConflict(state)
    const latest = latestVersion(state)
    update({ form: { ...form, status: 'saving', error: null } })
    try {
      const note = !form.note || conflict === 'removed'
        ? await api.addNote(name, form.text)
        : await api.editNote(name, form.note.id, form.text, latest?.version ?? form.note.version)
      writeSequence++
      const notes = state.notes ?? []
      const exists = notes.some(item => item.id === note.id)
      update({ notes: exists ? notes.map(item => item.id === note.id ? note : item) : [note, ...notes],
        form: null, message: 'Note saved.', focusId: `note-${note.id}`,
        search: matches(note, state.search) ? state.search : '' })
    } catch (error) {
      const reload = form.note && error instanceof ApiError && ((error.status === 409 && error.code === 'note-changed') || error.status === 404)
      if (reload) await load()
      const conflictFound = !!reload && formConflict(state) !== null
      update({ form: { ...form, status: 'open', error: conflictFound ? null : `Couldn't save the note. ${errorText(error)}` },
        focusId: form.note ? `note-text-${form.note.id}` : 'notes-new' })
    }
  }
  async function remove() {
    const removal = state.removal
    if (!removal || removal.status !== 'asking') return
    const note = state.notes?.find(item => item.id === removal.id)
    if (!note) return
    const focusId = removalFocus(state, note.id)
    update({ removal: { ...removal, status: 'removing', error: null } })
    try {
      await api.removeNote(name, note.id, removal.version)
    } catch (error) {
      const missing = error instanceof ApiError && error.status === 404
      const changed = error instanceof ApiError && error.status === 409
      if (changed) {
        const loaded = await load()
        if (!loaded || state.notes?.some(item => item.id === note.id)) {
          update({ removal: { ...removal, status: 'failed', error: "This note changed, so it wasn't removed. Read the new version first." },
            ...removalFocusTarget(`note-remove-${note.id}`) })
          return
        }
      } else if (!missing) {
        update({ removal: { ...removal, status: 'failed', error: `Couldn't remove the note. ${errorText(error)}` },
          ...removalFocusTarget(`note-remove-${note.id}`) })
        return
      }
    }
    writeSequence++
    update({ notes: (state.notes ?? []).filter(item => item.id !== note.id), removal: null,
      message: 'Note removed.', ...removalFocusTarget(focusId) })
  }
  return {
    getState: () => state,
    subscribe: listener => { listeners.add(listener); return () => { listeners.delete(listener) } },
    load: async () => { await load() },
    retry: async () => { update({ loadFailed: false }); await load() },
    search: search => update({ search, message: '' }),
    openAdd: () => { if (!state.form) update({ form: { note: null, text: '', status: 'open', error: null }, focusId: 'notes-new', message: '', ...withoutSettledRemoval() }) },
    openEdit: id => {
      const note = state.notes?.find(item => item.id === id)
      if (!state.form && note) update({ form: { note, text: note.text, status: 'open', error: null }, focusId: `note-text-${id}`, message: '', ...withoutSettledRemoval() })
    },
    type: text => { if (state.form && state.form.status !== 'saving') update({ form: { ...state.form, status: 'open', text, error: null } }) },
    dismissError: () => { if (state.form?.error) update({ form: { ...state.form, error: null } }) },
    close: () => {
      const form = state.form
      if (!form || form.status !== 'open') return
      if (form.note ? form.text.trim() === form.note.text.trim() : !form.text.trim()) discard()
      else update({ form: { ...form, status: 'discarding' } })
    },
    keepWriting: () => {
      const form = state.form
      if (form?.status === 'discarding') update({ form: { ...form, status: 'open' }, focusId: form.note ? `note-text-${form.note.id}` : 'notes-new' })
    },
    discard,
    save,
    askRemove: id => {
      const note = state.notes?.find(item => item.id === id)
      if (state.form || state.removal?.status === 'removing' || !note) return
      update({ removal: { id, version: note.version, status: 'asking', error: null }, message: '' })
    },
    keepNote: () => { if (state.removal && state.removal.status !== 'removing') update({ focusId: `note-remove-${state.removal.id}`, removal: null }) },
    remove,
    focused: () => update({ focusId: null }),
  }
}
