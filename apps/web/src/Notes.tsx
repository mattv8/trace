import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import type { FormEvent, KeyboardEvent, ReactElement } from 'react'
import { ErrorBanner, InlineConfirm } from './accounts/shared'
import { relativeTime } from './labRuns'
import { NoteText } from './noteText'
import { accountLabel, canSave, countLabel, createNotesStore, formConflict, latestVersion, lengthHint, statusMessage, visibleNotes, writerLabel } from './projectNotes'
import type { NotesApi, NotesState, NotesStore } from './projectNotes'
import type { ProjectNote } from './types'
import './Notes.css'

interface NotesProps {
  name: string
  change: number | undefined
  history: string[]
  canWrite: boolean
  api: NotesApi
  onRevision: (revision: string) => void
}

interface ViewProps {
  state: NotesState
  store: NotesStore
  history: string[]
  canWrite: boolean
  onRevision: (revision: string) => void
  now: Date
}

export function Notes({ name, change, history, canWrite, api, onRevision }: NotesProps): ReactElement {
  const store = useMemo(() => createNotesStore(name, api), [name, api])
  const state = useSyncExternalStore(store.subscribe, store.getState, store.getState)
  const loaded = useRef<{ store: NotesStore; change: number | undefined } | null>(null)
  useEffect(() => {
    if (loaded.current?.store !== store) {
      loaded.current = { store, change }
      void store.load()
    } else if (change !== undefined && change !== loaded.current.change) {
      loaded.current.change = change
      void store.load()
    }
  }, [store, change])
  useEffect(() => {
    if (!state.focusId) return
    let target = document.getElementById(state.focusId)
    if (!target && state.focusId === 'notes-add') target = document.getElementById('notes-title')
    if (target && target.offsetParent !== null) target.focus()
    store.focused()
  }, [state.focusId, store])
  return <NotesView state={state} store={store} history={history} canWrite={canWrite} onRevision={onRevision} now={new Date()} />
}

function NoteBody({ note }: { note: ProjectNote }) {
  const body = useRef<HTMLDivElement>(null)
  const [long, setLong] = useState(false)
  const [expanded, setExpanded] = useState(false)
  useEffect(() => {
    const element = body.current
    if (!element) return
    const measure = () => {
      const line = parseFloat(getComputedStyle(element).lineHeight)
      if (element.scrollHeight && line) setLong(element.scrollHeight > line * 12)
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [note.text])
  return <div className="notes-body-wrap">
    <div id={`note-body-${note.id}`} ref={body} className="notes-body" data-collapsed={long && !expanded || undefined}
      onFocusCapture={() => { if (long) setExpanded(true) }}><NoteText text={note.text} /></div>
    {long && <button type="button" className="btn" data-variant="link" aria-expanded={expanded}
      aria-controls={`note-body-${note.id}`} onClick={() => setExpanded(!expanded)}>{expanded ? 'Show less' : 'Show more'}</button>}
  </div>
}

function saveLabel(conflict: 'changed' | 'removed' | null, editing: boolean, saving: boolean): string {
  if (saving) return 'Saving…'
  if (conflict === 'changed') return 'Replace with mine'
  if (conflict === 'removed') return 'Save as new note'
  return editing ? 'Save' : 'Save note'
}

function cancelLabel(conflict: 'changed' | 'removed' | null): string {
  if (conflict === 'changed') return 'Keep theirs'
  if (conflict === 'removed') return 'Discard'
  return 'Cancel'
}

function NoteFormView({ state, store }: Pick<ViewProps, 'state' | 'store'>) {
  const form = state.form!
  const conflict = formConflict(state)
  const latest = latestVersion(state)
  const id = form.note ? `note-text-${form.note.id}` : 'notes-new'
  const hint = lengthHint(form.text)
  const errorId = form.note ? `note-error-${form.note.id}` : 'notes-composer-error'
  const hintId = `${id}-hint`
  const lengthId = `${id}-length`
  const describedBy = [!form.note && hintId, hint && lengthId, form.error && errorId].filter(Boolean).join(' ') || undefined
  function submit(event: FormEvent) {
    event.preventDefault()
    if (canSave(state)) void store.save()
  }
  function onKeyDown(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing) return
    if (event.key === 'Escape') { event.stopPropagation(); store.close() }
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !conflict) {
      event.preventDefault()
      if (canSave(state)) void store.save()
    }
  }
  return <form id={form.note ? `note-form-${form.note.id}` : 'notes-composer'} className={form.note ? 'notes-form' : 'panel notes-form'} onSubmit={submit} onKeyDown={onKeyDown}>
    {conflict === 'changed' && latest && <div className="banner notes-conflict" data-tone="warning">
      <p role="alert">{writerLabel(latest.editor ?? latest.author, 'start')} changed this note while you were editing.</p>
      <p>Their version:</p><div className="notes-their-version" tabIndex={0} role="region" aria-label="Their version"><NoteText text={latest.text} /></div>
    </div>}
    {conflict === 'removed' && <div className="banner" data-tone="warning"><span role="alert">This note was removed while you were editing.</span></div>}
    <label htmlFor={id} className={form.note ? 'sr-only' : undefined}>Note</label>
    <textarea id={id} className="field-control" data-multiline value={form.text} aria-describedby={describedBy} readOnly={form.status === 'saving'} onChange={event => store.type(event.target.value)} />
    {!form.note && <p id={hintId} className="muted">Everyone with access to this project can read this, including agents. It doesn't change the design.</p>}
    {hint && <p id={lengthId} className="muted">{hint}</p>}
    <ErrorBanner id={errorId} message={form.error} onDismiss={() => store.type(form.text)} />
    {form.status === 'discarding' ? <InlineConfirm confirmLabel="Discard" consequence="Discard this note? Your text will be lost." disabled={false} onConfirm={store.discard} onCancel={store.keepWriting} /> :
      <div className="notes-form-actions">
        <button className="btn" data-variant="primary" type="submit" disabled={!canSave(state)}>{saveLabel(conflict, !!form.note, form.status === 'saving')}</button>
        <button className="btn" data-variant="ghost" type="button" disabled={form.status === 'saving'} onClick={conflict ? store.discard : store.close}>{cancelLabel(conflict)}</button>
      </div>}
  </form>
}

function NoteRecord({ note, state, store, history, canWrite, onRevision, now }: ViewProps & { note: ProjectNote }) {
  const author = writerLabel(note.author, 'title')
  const elapsed = relativeTime(note.created, now)
  const displayTime = elapsed === 'just now' ? 'Just now' : elapsed
  const editing = state.form?.note?.id === note.id
  const removal = state.removal?.id === note.id ? state.removal : null
  const revision = note.revision.slice(0, 12)
  return <li className="record notes-record" id={`note-${note.id}`} data-note-id={note.id} data-author-kind={note.author.kind} tabIndex={-1}>
    <div className="notes-meta">
      <span className="notes-writer"><strong>{author}</strong>
      {note.author.kind === 'agent' && note.author.client && <span className="badge" data-status="neutral" data-variant="tag">Agent</span>}</span>
      {accountLabel(note.author) && <span>{accountLabel(note.author)}</span>}
      <time dateTime={note.created} title={new Date(note.created).toLocaleString()}>{displayTime}</time>
      {note.edited && <span>Edited <time dateTime={note.edited} title={new Date(note.edited).toLocaleString()}>{relativeTime(note.edited, now)}</time>{note.editor && ` by ${writerLabel(note.editor, 'middle')}`}</span>}
      <span>on {history.length && !history.includes(note.revision) ? <span className="mono">{revision}</span> : <button type="button" className="btn mono" data-variant="link" aria-label={`View revision ${revision}`} onClick={() => onRevision(note.revision)}>{revision}</button>}</span>
    </div>
    {canWrite && !editing && <div className="record-actions notes-record-actions">
      {removal && removal.status !== 'failed' ? <InlineConfirm confirmLabel="Remove note" consequence="Remove this note for everyone, including agents?" disabled={removal.status === 'removing'} onConfirm={() => { void store.remove() }} onCancel={store.keepNote} /> : <>
      <button id={`note-edit-${note.id}`} type="button" className="btn" data-variant="ghost" aria-label={`Edit note by ${author}, ${elapsed}`} aria-disabled={!!state.form} aria-describedby={state.form ? 'notes-form-description' : undefined} onClick={() => { if (!state.form) store.openEdit(note.id) }}>Edit</button>
      <button id={`note-remove-${note.id}`} type="button" className="btn" data-variant="ghost" aria-label={`Remove note by ${author}, ${elapsed}`} onClick={() => store.askRemove(note.id)}>Remove</button>
      </>}
    </div>}
    {removal?.status === 'failed' && <div className="notes-removal-error"><ErrorBanner message={removal.error} onDismiss={store.keepNote} /></div>}
    <div className="notes-record-content">
      {editing ? <NoteFormView state={state} store={store} /> : <NoteBody note={note} />}
    </div>
  </li>
}

function NotesList(props: ViewProps & { add: ReactElement }) {
  const { state, store, canWrite, add } = props
  if (state.notes === null) {
    if (state.loadFailed) return <div className="empty-state" data-inline><strong className="empty-state-title">Couldn't load notes</strong><p>Check the connection and try again.</p><button className="btn" data-variant="secondary" type="button" onClick={() => { void store.retry() }}>Retry</button></div>
    return <div className="empty-state" data-inline><span className="spinner" aria-hidden="true" />Loading notes…</div>
  }
  if (!state.notes.length && !state.form?.note) return <div id="notes-empty" className="empty-state" data-inline><strong className="empty-state-title">No notes yet</strong><p>Agents and people leave notes here: what was tried, why something was chosen, and what comes next. Notes don't change the design.</p>{canWrite && !state.form && add}{!canWrite && <p id="notes-read-only" className="muted">Viewers cannot add or change notes.</p>}</div>
  const notes = visibleNotes(state)
  if (!notes.length) return <div className="empty-state" data-inline>No notes match "{state.search}". <button className="btn" data-variant="link" type="button" onClick={() => { store.search(''); document.getElementById('notes-search')?.focus() }}>Clear search</button></div>
  return <ol id="notes-list" className="record-list notes-list">{notes.map(note => <NoteRecord key={note.id} {...props} note={note} />)}</ol>
}

export function NotesView(props: ViewProps): ReactElement {
  const { state, store, canWrite } = props
  const hasNotes = !!state.notes?.length
  const add = <button id="notes-add" type="button" className="btn" data-variant="secondary" aria-disabled={!!state.form} aria-describedby={state.form ? 'notes-form-description' : undefined} onClick={() => { if (!state.form) store.openAdd() }}>Add note</button>
  return <section id="notes-panel" className="page notes-page" data-ground="desk" aria-labelledby="notes-title">
    <h2 id="notes-title" className="page-title sr-only" tabIndex={-1}>Project notes</h2>
    <span id="notes-status" className="sr-only" role="status">{statusMessage(state)}</span>
    {state.form && <span id="notes-form-description" className="sr-only">Finish the open note first.</span>}
    {hasNotes && <div id="notes-toolbar" className="panel notes-toolbar">
      <input id="notes-search" className="field-control" type="search" aria-label="Search notes" placeholder="Search notes…" value={state.search} onChange={event => store.search(event.target.value)} />
      <span id="notes-count" className="muted num">{countLabel(state)}</span>
      {canWrite ? add : <p id="notes-read-only" className="muted">Viewers cannot add or change notes.</p>}
    </div>}
    {state.form && !state.form.note && <NoteFormView state={state} store={store} />}
    <div id="notes-list-panel" className="panel">
      <NotesList {...props} add={add} />
    </div>
  </section>
}
