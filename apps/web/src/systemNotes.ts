import { ApiError } from './api'
import type { createApi } from './api'
import { relativeTime } from './labRuns'
import { formatTime, messageOf } from './accounts/shared'
import { writerLabel } from './projectNotes'
import type { SystemNotes, SystemNotesText, SystemNotesTopic, SystemNotesWriter } from './types'
import { within } from './within'

export type SystemNotesApi = Pick<ReturnType<typeof createApi>, 'systemNotes' | 'systemNotesVersion' | 'saveSystemNotes'>
export const MAX_SYSTEM_NOTES_LENGTH = 32_000
const MS_PER_DAY = 86_400_000
const ANSWER_TIMEOUT_MS = 15_000
const RELOAD_FAILED = "The notes changed again, but the new version couldn't be loaded. Nothing was saved. Try again in a moment."

export interface SystemNotesDraft {
  /** The saved version that this draft replaces. */
  base: { version: number; text: string }
  /** What the field held when it opened: the saved text or the outline. */
  start: string
  text: string
  status: 'open' | 'saving' | 'discarding'
  error: string | null
}
export interface SystemNotesViewing {
  version: number
  /** Null until it has arrived. */
  shown: SystemNotesText | null
  status: 'open' | 'saving'
  error: string | null
}
export interface SystemNotesState {
  notes: SystemNotes | null
  loadFailed: boolean
  draft: SystemNotesDraft | null
  viewing: SystemNotesViewing | null
  /** What the live region says. */
  message: string
  focusId: string | null
}
export interface SystemNotesStore {
  getState(): SystemNotesState
  subscribe(listener: () => void): () => void
  load(): Promise<void>
  retry(): Promise<void>
  edit(): void
  startOutline(): void
  type(text: string): void
  save(): Promise<void>
  close(): void
  keepEditing(): void
  discard(): void
  dismissError(): void
  view(version: number): Promise<void>
  useViewed(): Promise<void>
  backToCurrent(): void
  /** The page is shown again after it was closed. */
  reopened(): void
  focused(): void
}
export function hasNotes(state: SystemNotesState): boolean { return !!state.notes?.text }
export function isDirty(state: SystemNotesState): boolean { return !!state.draft && state.draft.text.trim() !== state.draft.start.trim() }
export function hasConflict(state: SystemNotesState): boolean { return !!state.draft && !!state.notes && state.draft.base.version !== state.notes.version }
export function canSave(state: SystemNotesState): boolean { return !!state.draft && state.draft.status === 'open' && Array.from(state.draft.text.trim()).length <= MAX_SYSTEM_NOTES_LENGTH && (isDirty(state) || hasConflict(state)) }
export function outlineText(topics: SystemNotesTopic[]): string { return topics.map(topic => `## ${topic.title}`).join('\n\n') + (topics.length ? '\n' : '') }
export function savedByLabel(writer: SystemNotesWriter, place: 'start' | 'middle'): string { return writerLabel({ ...writer, mine: true, name: null }, place) }
export function savedTimeLabel(saved: string, now: Date): string { return now.getTime() - Date.parse(saved) < MS_PER_DAY ? relativeTime(saved, now) : formatTime(Date.parse(saved) / 1000) }
export function versionTimeLabel(saved: string, now: Date): string {
  const date = new Date(saved)
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)
  const day = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
  if (day !== today.getTime() && day !== yesterday.getTime()) return formatTime(date.getTime() / 1000)
  const time = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' }).format(date)
  return `${day === today.getTime() ? 'today' : 'yesterday'} ${time}`
}
export function createSystemNotesStore(api: SystemNotesApi): SystemNotesStore {
  let state: SystemNotesState = { notes: null, loadFailed: false, draft: null, viewing: null, message: '', focusId: null }
  const listeners = new Set<() => void>()
  let sequence = 0
  let viewSequence = 0
  let loading = false
  function update(changes: Partial<SystemNotesState>) {
    state = { ...state, ...changes }
    listeners.forEach(listener => listener())
  }
  function saving() {
    return state.draft?.status === 'saving' || state.viewing?.status === 'saving'
  }
  /** While a save is on its way its answer is the news, so only the save itself may load, after it was refused. */
  async function refresh(afterRefusal = false) {
    const blocked = () => !afterRefusal && saving()
    if (blocked() || (!afterRefusal && loading)) return false
    if (!afterRefusal) loading = true
    const request = ++sequence
    try {
      const notes = await within(ANSWER_TIMEOUT_MS, signal => api.systemNotes(signal))
      if (request !== sequence || blocked()) return false
      if (state.notes?.version === notes.version) {
        if (state.loadFailed) update({ loadFailed: false })
        return true
      }
      const dirty = isDirty(state)
      let draft = state.draft
      if (draft && draft.status !== 'saving') {
        draft = dirty ? { ...draft, error: null } : { ...draft, base: { version: notes.version, text: notes.text }, start: notes.text, text: notes.text, error: null }
      }
      let message = state.message
      if (state.notes && notes.version > state.notes.version && !dirty && notes.writer) {
        message = notes.writer.kind === 'agent'
          ? `${savedByLabel(notes.writer, 'start')} saved version ${notes.version}.`
          : `Version ${notes.version} was saved in another window.`
      }
      update({ notes, draft, loadFailed: false, message })
      return true
    } catch {
      if (request === sequence && !state.notes) update({ loadFailed: true })
      return false
    } finally {
      if (!afterRefusal) loading = false
    }
  }
  async function load() { await refresh() }
  function open(outline: boolean) {
    if (!state.notes || state.draft) return
    const text = outline ? outlineText(state.notes.guide.topics) : state.notes.text
    ++viewSequence
    update({ draft: { base: { version: state.notes.version, text: state.notes.text }, start: text, text, status: 'open', error: null }, viewing: null, message: '', focusId: 'system-notes-text' })
  }
  async function save() {
    if (!canSave(state) || !state.draft || !state.notes) return
    const draft = state.draft
    const version = state.notes.version
    update({ draft: { ...draft, status: 'saving', error: null } })
    try {
      const notes = await api.saveSystemNotes(draft.text, version)
      ++sequence
      update({ notes, draft: null, message: notes.text ? 'System notes saved.' : 'System notes cleared.', focusId: notes.text ? 'system-notes-edit' : 'system-notes-title' })
    } catch (error) {
      if (error instanceof ApiError && error.status === 409 && error.code === 'system-notes-changed') {
        const reloaded = await refresh(true)
        if (!reloaded) {
          if (state.draft) update({ draft: { ...state.draft, status: 'open', error: RELOAD_FAILED }, focusId: 'system-notes-text' })
          return
        }
        if (state.draft) update({ draft: { ...state.draft, status: 'open' }, focusId: 'system-notes-text' })
        if (hasConflict(state)) return
      }
      if (state.draft) update({ draft: { ...state.draft, status: 'open', error: `Couldn't save. ${messageOf(error)}` }, focusId: 'system-notes-text' })
    }
  }
  async function view(version: number) {
    if (state.draft || state.viewing?.status === 'saving') return
    const request = ++viewSequence
    update({ viewing: { version, shown: null, status: 'open', error: null }, message: '', focusId: 'system-notes-viewing' })
    try {
      const shown = await api.systemNotesVersion(version)
      if (request === viewSequence && state.viewing?.version === version) update({ viewing: { ...state.viewing, shown }, message: `Showing version ${shown.version} from ${versionTimeLabel(shown.saved, new Date())}.` })
    } catch (error) {
      if (request === viewSequence && state.viewing?.version === version) update({ viewing: { ...state.viewing, error: error instanceof ApiError && error.status === 404 ? 'This version is no longer kept.' : `Couldn't load this version. ${messageOf(error)}` } })
    }
  }
  async function useViewed() {
    const viewing = state.viewing
    if (!viewing?.shown || viewing.status !== 'open' || !state.notes) return
    update({ viewing: { ...viewing, status: 'saving', error: null } })
    try {
      const notes = await api.saveSystemNotes(viewing.shown.text, state.notes.version)
      ++sequence
      ++viewSequence
      update({ notes, viewing: null, message: `Version ${viewing.shown.version} is back, saved as version ${notes.version}.`, focusId: 'system-notes-title' })
    } catch (error) {
      if (error instanceof ApiError && error.status === 409 && error.code === 'system-notes-changed') {
        const reloaded = await refresh(true)
        if (state.viewing) update({ viewing: { ...state.viewing, status: 'open', error: reloaded ? 'The notes changed in the meantime. Look at the lines again before you use this version.' : RELOAD_FAILED }, focusId: 'system-notes-viewing' })
      } else if (state.viewing) update({ viewing: { ...state.viewing, status: 'open', error: `Couldn't save. ${messageOf(error)}` }, focusId: 'system-notes-viewing' })
    }
  }
  function subscribe(listener: () => void) {
    listeners.add(listener)
    return () => { listeners.delete(listener) }
  }
  function type(text: string) {
    if (state.draft && state.draft.status !== 'saving') update({ draft: { ...state.draft, text, status: 'open', error: null } })
  }
  function close() {
    if (!state.draft || state.draft.status === 'saving') return
    if (isDirty(state)) update({ draft: { ...state.draft, status: 'discarding' } })
    else update({ draft: null, focusId: hasNotes(state) ? 'system-notes-edit' : 'system-notes-outline' })
  }
  function keepEditing() {
    if (state.draft?.status === 'discarding') update({ draft: { ...state.draft, status: 'open' }, focusId: 'system-notes-text' })
  }
  function discard() {
    if (state.draft && state.draft.status !== 'saving') update({ draft: null, message: 'Changes discarded.', focusId: hasNotes(state) ? 'system-notes-edit' : 'system-notes-outline' })
  }
  function dismissError() {
    if (state.draft?.error) update({ draft: { ...state.draft, error: null } })
    else if (state.viewing?.error) update({ viewing: { ...state.viewing, error: null } })
  }
  function backToCurrent() {
    if (!state.viewing || state.viewing.status === 'saving') return
    const version = state.viewing.version
    ++viewSequence
    update({ viewing: null, focusId: `system-notes-version-${version}` })
  }
  function reopened() {
    if (isDirty(state)) update({ message: 'Your unsaved changes are still here.' })
  }
  function focused() {
    if (state.focusId) update({ focusId: null })
  }
  return {
    getState: () => state,
    subscribe,
    load, retry: load, edit: () => open(false), startOutline: () => open(true),
    type, save, close, keepEditing, discard, dismissError, view, useViewed, backToCurrent, reopened, focused,
  }
}
