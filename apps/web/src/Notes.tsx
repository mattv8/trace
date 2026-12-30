import { memo, useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import type { CSSProperties, FormEvent, KeyboardEvent, ReactElement } from 'react'
import { ErrorBanner, InlineConfirm } from './accounts/shared'
import { relativeTime } from './labRuns'
import { NoteText } from './noteText'
import { notesComposerBounds } from './panelSizes'
import { accountLabel, canSave, countLabel, createNotesStore, formConflict, latestVersion, lengthHint, statusMessage, visibleNotes, writerLabel } from './projectNotes'
import type { NoteRemoval, NotesApi, NotesState, NotesStore } from './projectNotes'
import { ResizeHandle } from './ResizeHandle'
import { formatRevision, RevisionText, type RevisionMeta } from './RevisionSelect'
import type { ProjectNote } from './types'
import { useResizablePane } from './useResizablePane'
import './Notes.css'

interface NotesProps {
  name: string
  change: number | undefined
  history: string[]
  revisionCreatedAt?: Readonly<Record<string, string | null>>
  viewed?: string
  canWrite: boolean
  api: NotesApi
  onRevision: (revision: string) => void
  onSystemNotes: () => void
}

interface ViewProps {
  state: NotesState
  store: NotesStore
  history: string[]
  revisionCreatedAt?: Readonly<Record<string, string | null>>
  viewed?: string
  canWrite: boolean
  onRevision: (revision: string) => void
  onSystemNotes: () => void
  now: Date
}

export function Notes({ name, change, history, revisionCreatedAt, viewed, canWrite, api, onRevision, onSystemNotes }: NotesProps): ReactElement {
  const revisionHandler = useRef(onRevision)
  revisionHandler.current = onRevision
  const openRevision = useCallback((revision: string) => revisionHandler.current(revision), [])
  const [entry, setEntry] = useState(() => ({ name, api, store: createNotesStore(name, api) }))
  let current = entry
  if (entry.name !== name || entry.api !== api) {
    current = { name, api, store: createNotesStore(name, api) }
    setEntry(current)
  }
  const store = current.store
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
  return <NotesView state={state} store={store} history={history} revisionCreatedAt={revisionCreatedAt} viewed={viewed} canWrite={canWrite} onRevision={openRevision} onSystemNotes={onSystemNotes} now={new Date()} />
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
    <div id={`note-body-${note.id}`} ref={body} className="notes-body note-text" data-collapsed={long && !expanded || undefined}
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

function NoteFormView({ state, store, history, revisionCreatedAt, viewed }: Pick<ViewProps, 'state' | 'store' | 'history' | 'revisionCreatedAt' | 'viewed'>) {
  const form = state.form!
  const conflict = formConflict(state)
  const latest = latestVersion(state)
  const id = form.note ? `note-text-${form.note.id}` : 'notes-new'
  const hint = lengthHint(form.text)
  const errorId = form.note ? `note-error-${form.note.id}` : 'notes-composer-error'
  const hintId = `${id}-hint`
  const lengthId = `${id}-length`
  const olderId = `${id}-older`
  const older = !form.note && viewed && history[0] && viewed !== history[0]
  const describedBy = [!form.note && hintId, older && olderId, hint && lengthId, form.error && errorId].filter(Boolean).join(' ') || undefined
  function submit(event: FormEvent) {
    event.preventDefault()
    if (canSave(state)) void store.save()
  }
  function onKeyDown(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return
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
    <textarea id={id} className="field-control" data-multiline rows={form.note ? Math.min(12, Math.max(4, form.note.text.split(/\r?\n/).length + 2)) : 4} value={form.text} aria-describedby={describedBy} readOnly={form.status === 'saving'} onChange={event => store.type(event.target.value)} />
    {!form.note && <p id={hintId} className="muted">Everyone with access to this project can read this, including agents. It doesn't change the design.</p>}
    {older && <p id={olderId} className="muted">You're viewing an older revision. This note is saved with the latest one, <RevisionText meta={{ history, revision_created_at: revisionCreatedAt }} revision={history[0]} />.</p>}
    {hint && <p id={lengthId} className="muted">{hint}</p>}
    <ErrorBanner id={errorId} message={form.error} onDismiss={store.dismissError} />
    {form.status === 'discarding' ? <InlineConfirm confirmLabel="Discard" cancelLabel="Keep writing" consequence="Discard this note? Your text will be lost." disabled={false} onConfirm={store.discard} onCancel={store.keepWriting} /> :
      <div className="notes-form-actions">
        <button className="btn" data-variant="primary" type="submit" disabled={!canSave(state)}>{saveLabel(conflict, !!form.note, form.status === 'saving')}</button>
        <button className="btn" data-variant="ghost" type="button" disabled={form.status === 'saving'} onClick={store.close}>{cancelLabel(conflict)}</button>
      </div>}
  </form>
}

interface RecordProps {
  note: ProjectNote
  editState: NotesState | null
  removal: NoteRemoval | null
  formOpen: boolean
  store: NotesStore
  revisionAvailable: boolean
  canWrite: boolean
  onRevision: (revision: string) => void
  minute: number
  revision: string
  revisionNumber: number | null
  revisionCreatedAt?: string | null
}

const NoteRecord = memo(function NoteRecord({ note, editState, removal, formOpen, store, revisionAvailable, canWrite, onRevision, minute, revision, revisionNumber, revisionCreatedAt }: RecordProps) {
  const now = new Date(minute * 60_000)
  const author = writerLabel(note.author, 'title')
  const elapsed = relativeTime(note.created, now)
  const displayTime = elapsed === 'just now' ? 'Just now' : elapsed
  const editing = editState !== null
  const revisionText = <RevisionText meta={{ revision_created_at: revisionCreatedAt === undefined ? undefined : { [note.revision]: revisionCreatedAt } }} revision={note.revision} number={revisionNumber} />
  const editedTime = relativeTime(note.edited, now)
  const removalState = removal ? (removal.status === 'failed' ? 'failed' : 'asking') : undefined
  return <li className="record notes-record" id={`note-${note.id}`} data-note-id={note.id} data-author-kind={note.author.kind} data-removal={removalState} tabIndex={-1}>
    <div className="notes-meta">
      <span className="notes-writer"><strong>{author}</strong>
      {note.author.kind === 'agent' && note.author.client && <span className="badge" data-status="neutral" data-variant="tag">Agent</span>}</span>
      {accountLabel(note.author) && <span>{accountLabel(note.author)}</span>}
      <time dateTime={note.created} title={new Date(note.created).toLocaleString()}>{displayTime}</time>
      {note.edited && <span>Edited <time dateTime={note.edited} title={new Date(note.edited).toLocaleString()}>{editedTime === 'Yesterday' ? 'yesterday' : editedTime}</time>{note.editor && ` by ${writerLabel(note.editor, 'middle')}`}</span>}
      <span>on {!revisionAvailable ? revisionText : <button type="button" className="btn" data-variant="link" aria-label={`View ${revision}`} onClick={() => onRevision(note.revision)}>{revisionText}</button>}</span>
    </div>
    <div className="notes-record-content">
      {editState ? <NoteFormView state={editState} store={store} history={[]} /> : <NoteBody note={note} />}
    </div>
    {canWrite && !editing && <div className="record-actions notes-record-actions">
      {removal && removal.status !== 'failed' ? <InlineConfirm confirmLabel="Remove note" consequence="Remove this note for everyone, including agents? This can't be undone." disabled={removal.status === 'removing'} onConfirm={() => { void store.remove() }} onCancel={store.keepNote} /> : <>
      <button id={`note-edit-${note.id}`} type="button" className="btn" data-variant="ghost" aria-label={`Edit note by ${author}, ${elapsed}`} aria-disabled={formOpen} title={formOpen ? 'Finish the open note first.' : undefined} aria-describedby={formOpen ? 'notes-form-description' : undefined} onClick={() => { if (!formOpen) store.openEdit(note.id) }}>Edit</button>
      <button id={`note-remove-${note.id}`} type="button" className="btn" data-variant="ghost" aria-label={`Remove note by ${author}, ${elapsed}`} aria-disabled={formOpen} title={formOpen ? 'Finish the open note first.' : undefined} aria-describedby={formOpen ? 'notes-form-description' : undefined} onClick={() => { if (!formOpen) store.askRemove(note.id) }}>Remove</button>
      </>}
    </div>}
    {removal?.status === 'failed' && <div className="notes-removal-error"><ErrorBanner message={removal.error} onDismiss={store.keepNote} /></div>}
  </li>
})

function NotesList(props: ViewProps & { add: ReactElement }) {
  const { state, store, canWrite, add } = props
  if (state.notes === null) {
    if (state.loadFailed) return <div id="notes-load-error" className="empty-state" data-inline><strong className="empty-state-title">Couldn't load notes</strong><p>Check the connection and try again.</p><button className="btn" data-variant="secondary" type="button" onClick={() => { void store.retry() }}>Retry</button></div>
    return <div id="notes-loading" className="empty-state" data-inline><span className="spinner" aria-hidden="true" />Loading notes…</div>
  }
  if (!state.notes.length && !state.form?.note) return <div id="notes-empty" className="empty-state" data-inline><strong className="empty-state-title">No notes yet</strong><p>Agents and people leave notes here: what was tried, why something was chosen, and what comes next. Notes don't change the design.</p>{canWrite && !state.form && add}{!canWrite && <p id="notes-read-only" className="muted">Viewers cannot add or change notes.</p>}<p>Parts and preferences for all projects are in System notes. <button id="notes-open-system-notes" className="btn" data-variant="link" type="button" onClick={props.onSystemNotes}>Open System notes</button></p></div>
  const notes = visibleNotes(state)
  if (!notes.length) return <div id="notes-no-match" className="empty-state" data-inline>No notes match "{state.search}". <button className="btn" data-variant="link" type="button" onClick={() => { store.search(''); document.getElementById('notes-search')?.focus() }}>Clear search</button></div>
  const meta: RevisionMeta = { history: props.history, revision_created_at: props.revisionCreatedAt }
  return <ol id="notes-list" className="record-list notes-list">{notes.map(note => {
    const index = props.history.indexOf(note.revision)
    return <NoteRecord key={note.id} note={note} editState={state.form?.note?.id === note.id ? state : null} removal={state.removal?.id === note.id ? state.removal : null} formOpen={!!state.form} store={store} revision={formatRevision(meta, note.revision)} revisionNumber={index < 0 ? null : props.history.length - index} revisionCreatedAt={props.revisionCreatedAt?.[note.revision]} revisionAvailable={!props.history.length || index >= 0} canWrite={canWrite} onRevision={props.onRevision} minute={Math.floor(props.now.getTime() / 60_000)} />
  })}</ol>
}

export function NotesView(props: ViewProps): ReactElement {
  const { state, store, canWrite } = props
  const hasNotes = !!state.notes?.length
  const panelRef = useRef<HTMLElement>(null)
  const toolbarRef = useRef<HTMLDivElement>(null)
  const composerOpen = Boolean(state.form && !state.form.note)
  const composerSplit = useResizablePane({
    id: 'notes-composer-resize',
    unit: 'pixels',
    enabled: composerOpen,
    containerRef: panelRef,
    observeRef: toolbarRef,
    measureKey: `${composerOpen}:${hasNotes}`,
    measureCurrent: () => panelRef.current?.querySelector('#notes-composer')?.getBoundingClientRect().height ?? 0,
    measureBounds: () => notesComposerBounds({
      panelHeight: panelRef.current?.clientHeight ?? 0,
      toolbarHeight: toolbarRef.current?.offsetHeight ?? 0,
      viewportWidth: window.innerWidth,
    }),
  })
  const add = <button id="notes-add" type="button" className="btn" data-variant="secondary" aria-disabled={!!state.form} title={state.form ? 'Finish the open note first.' : undefined} aria-describedby={state.form ? 'notes-form-description' : undefined} onClick={() => { if (!state.form) store.openAdd() }}>Add note</button>
  return <section id="notes-panel" ref={panelRef} className="page notes-page" data-ground="desk" aria-labelledby="notes-title"
    data-composer-resized={composerOpen && composerSplit.hasCustomSize ? 'true' : undefined}
    style={composerOpen && composerSplit.hasCustomSize ? { '--notes-composer-height': `${composerSplit.value}px` } as CSSProperties : undefined}>
    <h2 id="notes-title" className="page-title sr-only" tabIndex={-1}>Project notes</h2>
    <span id="notes-status" className="sr-only" role="status">{statusMessage(state)}</span>
    {state.form && <span id="notes-form-description" className="sr-only">Finish the open note first.</span>}
    {hasNotes && <div id="notes-toolbar" ref={toolbarRef} className="panel notes-toolbar">
      <input id="notes-search" className="field-control" type="search" aria-label="Search notes" placeholder="Search notes…" value={state.search} onChange={event => store.search(event.target.value)} />
      <span id="notes-count" className="muted num">{countLabel(state)}</span>
      {canWrite ? add : <p id="notes-read-only" className="muted">Viewers cannot add or change notes.</p>}
    </div>}
    {state.form && !state.form.note && <NoteFormView state={state} store={store} history={props.history} revisionCreatedAt={props.revisionCreatedAt} viewed={props.viewed} />}
    {composerOpen && composerSplit.active && <ResizeHandle id="notes-composer-resize" controls="notes-composer" direction="vertical" ariaLabel="Resize note composer and notes list" value={composerSplit.value} defaultValue={composerSplit.defaultValue} min={composerSplit.min} max={composerSplit.max} valueUnit="pixels" onResize={composerSplit.onResize} onResizeTo={composerSplit.onResizeTo} onResizeEnd={composerSplit.onResizeEnd} onResizeCancel={composerSplit.onResizeCancel} onResizeReset={composerSplit.onResizeReset} flexGutter />}
    <div id="notes-list-panel" className="panel">
      <NotesList {...props} add={add} />
    </div>
  </section>
}
