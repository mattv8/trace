import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type ComponentPropsWithoutRef, type FormEvent, type KeyboardEvent, type ReactNode, type RefObject } from 'react'
import { CopyButton } from './CopyButton'
import { CopyButton as CopyTextButton, ErrorBanner, InlineConfirm, Panel } from './accounts/shared'
import { changedLines, type LineChange } from './lineChanges'
import { NoteText } from './noteText'
import { MetaRow } from './MetaRow'
import { lengthHint } from './projectNotes'
import { canSave, createSystemNotesStore, hasConflict, isDirty, MAX_SYSTEM_NOTES_LENGTH, savedByLabel, savedTimeLabel, versionTimeLabel } from './systemNotes'
import type { SystemNotesApi, SystemNotesState, SystemNotesStore } from './systemNotes'
import type { SystemNotesTopic } from './types'
import { useMedia } from './useMedia'
import { useFocusHeir } from './useFocusHeir'
import './SystemNotes.css'

interface ViewProps { state: SystemNotesState; store: SystemNotesStore; personal: boolean; isWide: boolean; now: Date }
const REFRESH_INTERVAL_MS = 5000
const DIFF_LINE_LIMIT = 12
const INITIAL_VERSION_LIMIT = 5
const LENGTH_HINT_THRESHOLD = 2000
const WIDE_QUERY = '(min-width: 1024px)'

export function SystemNotes({ api, isOpen, personal, escapeRef }: { api: SystemNotesApi; isOpen: boolean; personal: boolean; escapeRef: RefObject<() => boolean> }) {
  const [entry, setEntry] = useState(() => ({ api, store: createSystemNotesStore(api) }))
  let current = entry
  if (entry.api !== api) {
    current = { api, store: createSystemNotesStore(api) }
    setEntry(current)
  }
  const store = current.store
  const state = useSyncExternalStore(store.subscribe, store.getState, store.getState)
  const opened = useRef<SystemNotesStore | null>(null)
  const isWide = useMedia(WIDE_QUERY)
  const dirty = isDirty(state)
  useEffect(() => {
    escapeRef.current = () => {
      if (!store.getState().viewing) return false
      store.backToCurrent()
      return true
    }
    return () => { escapeRef.current = () => false }
  }, [escapeRef, store])
  useEffect(() => {
    if (!isOpen) return
    if (opened.current === store) store.reopened()
    else opened.current = store
    const load = () => { if (document.visibilityState !== 'hidden') void store.load() }
    load()
    const timer = window.setInterval(load, REFRESH_INTERVAL_MS)
    document.addEventListener('visibilitychange', load)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', load) }
  }, [isOpen, store])
  useEffect(() => {
    if (!state.focusId) return
    const target = document.getElementById(state.focusId) ?? document.getElementById('system-notes-title')
    if (isOpen && target && target.offsetParent !== null) {
      target.focus()
      if (target instanceof HTMLTextAreaElement && state.draft && state.draft.text === state.draft.start && !state.draft.error) {
        const position = state.draft.base.text ? 0 : Math.max(0, state.draft.text.indexOf('\n') + 1)
        target.setSelectionRange(position, position)
        target.scrollTop = 0
      }
    }
    store.focused()
  }, [isOpen, state.focusId, state.draft, store])
  useEffect(() => {
    if (!dirty) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  return <SystemNotesView state={state} store={store} personal={personal} isWide={isWide} now={new Date()} />
}

function Topics({ topics }: { topics: SystemNotesTopic[] }) {
  return <dl id="system-notes-topics" className="system-notes-topics">{topics.map(topic => <div key={topic.id} data-guide-topic={topic.id}><dt>{topic.title}</dt><dd>{topic.hint}</dd></div>)}</dl>
}

function Guide({ topics, initiallyOpen }: { topics: SystemNotesTopic[]; initiallyOpen: boolean }) {
  const [choice, setChoice] = useState<boolean | null>(null)
  const open = choice ?? initiallyOpen
  return <details id="system-notes-guide" className="details-panel" open={open} onToggle={event => { if (event.currentTarget.open !== open) setChoice(event.currentTarget.open) }}><summary><h3>What to include</h3></summary><div className="details-panel-body"><Topics topics={topics} /></div></details>
}

function Prompt({ target, name, text, promptId, primary = false, children }: { target: string; name: string; text: string; promptId: string; primary?: boolean; children?: ReactNode }) {
  const source = useRef<HTMLPreElement>(null)
  return <><CopyButton target={target} name={name} text={text} source={source} idleLabel="Copy prompt" variant={primary ? 'primary' : 'secondary'} />{children}<details className="system-notes-prompt" data-prompt={target === 'system-notes-setup' ? 'setup' : 'add-parts'}><summary>Show prompt</summary><pre id={promptId} className="prompt-text" ref={source}>{text}</pre></details></>
}

function Changes({ id, changes }: { id: string; changes: LineChange[] }) {
  const groups: LineChange[][] = []
  for (const change of changes.slice(0, DIFF_LINE_LIMIT)) {
    const last = groups[groups.length - 1]
    if (!last || last[0].section !== change.section) groups.push([change])
    else last.push(change)
  }
  return <div id={id} className="system-notes-diff">{groups.map((group, index) => <div data-diff-section={group[0].section ?? ''} key={`${group[0].section}-${index}`}>
    {group[0].section && group[0].text !== group[0].section && <p>Under {group[0].section}</p>}
    <ul>{group.map((line, lineIndex) => <li data-diff-line={line.kind} key={`${line.kind}-${lineIndex}`}><span aria-hidden="true">{line.kind === 'removed' ? '−' : '+'}</span><span><span className="sr-only">{line.kind === 'removed' ? 'Removed: ' : 'Added: '}</span>{line.text}</span></li>)}</ul>
  </div>)}{changes.length > DIFF_LINE_LIMIT && <p>and {changes.length - DIFF_LINE_LIMIT} more</p>}</div>
}

function EditorAction(props: ComponentPropsWithoutRef<'button'>) {
  const button = useRef<HTMLButtonElement>(null)
  useFocusHeir(button, '#system-notes-text')
  return <button ref={button} {...props} />
}

function Editor({ state, store }: Pick<ViewProps, 'state' | 'store'>) {
  const draft = state.draft!
  const notes = state.notes!
  const conflict = hasConflict(state)
  const [showTheirs, setShowTheirs] = useState(false)
  const changes = useMemo(() => changedLines(draft.base.text, notes.text), [draft.base.text, notes.text])
  const hint = lengthHint(draft.text, MAX_SYSTEM_NOTES_LENGTH, LENGTH_HINT_THRESHOLD)
  const describedBy = ['system-notes-hint', hint && 'system-notes-length', draft.error && 'system-notes-form-error'].filter(Boolean).join(' ')
  function submit(event: FormEvent) { event.preventDefault(); if (canSave(state)) void store.save() }
  function onKeyDown(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return
    if (event.key === 'Escape') { event.stopPropagation(); store.close() }
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !conflict) { event.preventDefault(); if (canSave(state)) void store.save() }
  }
  const actions = <div id="system-notes-form-actions" className="system-notes-actions">{draft.status === 'discarding' ? <InlineConfirm id="system-notes-discard" confirmLabel="Discard changes" cancelLabel="Keep editing" consequence="Discard your changes? The saved notes stay as they are." disabled={false} onConfirm={store.discard} onCancel={store.keepEditing} /> : <><EditorAction className="btn" data-variant="primary" type="submit" disabled={!canSave(state)}>{draft.status === 'saving' ? 'Saving…' : conflict ? 'Replace with mine' : 'Save'}</EditorAction>
      <EditorAction className="btn" data-variant="ghost" type="button" disabled={draft.status === 'saving'} onClick={store.close}>{conflict ? 'Keep theirs' : 'Cancel'}</EditorAction>
      {conflict && <CopyTextButton id="system-notes-copy-mine" text={draft.text} label="Copy my text" idleText="Copy my text" />}</>}</div>
  return <form id="system-notes-form" className="system-notes-form" onSubmit={submit} onKeyDown={onKeyDown}>
    {conflict && notes.writer && <div id="system-notes-conflict" className="banner" data-tone="warning">
      <p role="alert">{notes.writer.kind === 'person' ? 'A newer version was saved in another window while you were editing.' : `${savedByLabel(notes.writer, 'start')} saved a new version while you were editing.`}</p>
      <Changes id="system-notes-conflict-diff" changes={changes} />
      <button id="system-notes-show-theirs" type="button" className="btn" data-variant="link" aria-expanded={showTheirs} aria-controls="system-notes-theirs" onClick={() => setShowTheirs(!showTheirs)}>{showTheirs ? 'Hide their whole version' : 'Show their whole version'}</button>
      <div id="system-notes-theirs" className="system-notes-theirs note-text" role="region" aria-label="Their version" tabIndex={0} hidden={!showTheirs}><NoteText text={notes.text} headings /></div>
    </div>}
    {conflict && actions}
    <label className="sr-only" htmlFor="system-notes-text">System notes</label>
    <textarea id="system-notes-text" className="field-control system-notes-field" data-multiline rows={20} value={draft.text} readOnly={draft.status === 'saving'} aria-describedby={describedBy} onChange={event => store.type(event.target.value)} />
    <p id="system-notes-hint" className="muted">Markdown works: headings, lists, bold, code and links.</p>
    {hint && <p id="system-notes-length" className="muted">{hint}</p>}
    <ErrorBanner id="system-notes-form-error" message={draft.error} onDismiss={store.dismissError} />
    {!conflict && actions}
  </form>
}

function Versions({ state, store, now }: Pick<ViewProps, 'state' | 'store' | 'now'>) {
  const [all, setAll] = useState(false)
  const notes = state.notes!
  const versions = all ? notes.versions : notes.versions.slice(0, INITIAL_VERSION_LIMIT)
  return <Panel id="system-notes-versions" title="Versions">
    {state.draft && <span id="system-notes-editing-description" className="sr-only">Finish editing first.</span>}
    <ol id="system-notes-version-list" className="record-list">{versions.map(version => {
      const time = versionTimeLabel(version.saved, now)
      const writer = savedByLabel(version.writer, 'start')
      const viewing = state.viewing?.version === version.version
      return <li className="record system-notes-version" data-version={version.version} aria-current={viewing ? 'true' : undefined} key={version.version}>
        <div><strong><time dateTime={version.saved} title={new Date(version.saved).toLocaleString()}>{time.charAt(0).toUpperCase() + time.slice(1)}</time></strong><div><MetaRow items={[`Version ${version.version}`, <span>{writer} {version.writer.kind === 'agent' && version.writer.client && <span className="badge" data-status="neutral" data-variant="tag">Agent</span>}</span>]} /></div></div>
        {version.version === notes.version ? <span className="badge" data-status="neutral" data-variant="tag">Current</span> : viewing ? <span className="badge" data-status="neutral" data-variant="tag">Viewing</span> : <button id={`system-notes-version-${version.version}`} className="btn" data-variant="secondary" type="button" aria-label={`View version ${version.version} from ${time} by ${savedByLabel(version.writer, 'middle')}`} aria-disabled={!!state.draft} aria-describedby={state.draft ? 'system-notes-editing-description' : undefined} title={state.draft ? 'Finish editing first.' : undefined} onClick={() => { if (!state.draft) void store.view(version.version) }}>View</button>}
      </li>
    })}</ol>
    {notes.versions.length > INITIAL_VERSION_LIMIT && <button id="system-notes-all-versions" className="btn" data-variant="link" type="button" aria-expanded={all} onClick={() => setAll(!all)}>{all ? 'Show fewer' : `Show all ${notes.versions.length}`}</button>}
  </Panel>
}

function Viewing({ state, store, now }: Pick<ViewProps, 'state' | 'store' | 'now'>) {
  const viewing = state.viewing!
  const shown = viewing.shown
  const changes = useMemo(() => shown ? changedLines(state.notes!.text, shown.text) : [], [state.notes, shown])
  return <div id="system-notes-viewing" className="banner system-notes-viewing" data-tone="warning" tabIndex={-1}>
    {shown ? <><p>You're viewing version {shown.version} from {versionTimeLabel(shown.saved, now)} by {savedByLabel(shown.writer, 'middle')}.</p>
      {shown.text !== state.notes!.text ? <><p>Using it would change:</p><Changes id="system-notes-version-diff" changes={changes} /></> : <p>It has the same text as the current version.</p>}
      <div id="system-notes-viewing-actions" className="system-notes-actions">{shown.text !== state.notes!.text && <button id="system-notes-use-version" className="btn" data-variant="primary" type="button" disabled={viewing.status === 'saving'} onClick={() => void store.useViewed()}>{viewing.status === 'saving' ? 'Saving…' : 'Use this version'}</button>}
      <button id="system-notes-back" className="btn" data-variant="link" type="button" onClick={store.backToCurrent}>Back to current</button></div></> : !viewing.error && <p><span className="spinner" aria-hidden="true" /> Loading this version…</p>}
    <ErrorBanner id="system-notes-viewing-error" message={viewing.error} onDismiss={shown ? store.dismissError : undefined} />
    {!shown && viewing.error && <button id="system-notes-back" className="btn" data-variant="link" type="button" onClick={store.backToCurrent}>Back to current</button>}
  </div>
}

function EmptyNotes({ state, store }: Pick<ViewProps, 'state' | 'store'>) {
  const notes = state.notes!
  return <div id="system-notes-empty"><h4>No system notes yet</h4><p>Tell your agents what parts you have and how you like boards made. The easiest start: take a photo of your parts and send it to your agent.</p>
    <div id="system-notes-setup-actions" className="system-notes-actions"><Prompt target="system-notes-setup" name="for setting up system notes" text={notes.guide.setup_prompt} promptId="system-notes-setup-prompt" primary><button id="system-notes-outline" className="btn" data-variant="secondary" type="button" onClick={store.startOutline}>Start from an outline</button></Prompt></div>
    <p id="system-notes-photo-limits" className="muted">On a phone? The Claude and ChatGPT apps reach Trace only if it's on the internet. With an agent on a computer, move the photo there first.</p><h4>What to include</h4><Topics topics={notes.guide.topics} /></div>
}

function NotesBody({ text }: { text: string }) {
  return <><div id="system-notes-body" className="note-text"><NoteText text={text} headings /></div><p id="system-notes-disclaimer" className="muted">Trace asks agents to read these when they start work on a project, and they may change them. To undo a change, open an earlier version under Versions. These are your preferences; Trace doesn't verify them.</p></>
}

function ReadingNotes({ state, now }: Pick<ViewProps, 'state' | 'now'>) {
  const notes = state.notes!
  return <>{notes.saved && notes.writer && <p id="system-notes-saved" className="muted">Saved <time dateTime={notes.saved} title={new Date(notes.saved).toLocaleString()}>{savedTimeLabel(notes.saved, now)}</time> by {savedByLabel(notes.writer, 'middle')}</p>}
    <div id="system-notes-add-parts" className="system-notes-add"><span>New parts? Send a photo to your agent and ask it to add them here.</span><Prompt target="system-notes-add-parts" name="for adding parts" text={notes.guide.add_parts_prompt} promptId="system-notes-add-prompt" /></div><NotesBody text={notes.text} /></>
}

function NotesContent({ state, store, now }: Pick<ViewProps, 'state' | 'store' | 'now'>) {
  if (!state.notes) {
    if (state.loadFailed) return <div id="system-notes-load-error" className="empty-state" data-inline><strong className="empty-state-title">Couldn't load system notes</strong><p>Check the connection and try again.</p><button className="btn" data-variant="secondary" type="button" onClick={() => void store.retry()}>Retry</button></div>
    return <div id="system-notes-loading" className="empty-state" data-inline><span className="spinner" aria-hidden="true" />Loading system notes…</div>
  }
  if (state.draft) return <Editor state={state} store={store} />
  if (state.viewing) return <><Viewing state={state} store={store} now={now} />{state.viewing.shown && <NotesBody text={state.viewing.shown.text} />}</>
  if (!state.notes.text) return <EmptyNotes state={state} store={store} />
  return <ReadingNotes state={state} now={now} />
}

export function SystemNotesView({ state, store, personal, isWide, now }: ViewProps) {
  const notes = state.notes
  const empty = !!notes && !notes.text && !state.draft && !state.viewing
  const description = personal ? 'Your parts and preferences, for all your projects. Only you and the agents you connect can read or change them.' : 'Parts and preferences for all projects here. Anyone who can open Trace here, and every connected agent, can read and change them.'
  return <div id="system-notes-layout" data-sidebar={!empty && !!notes || !!notes?.versions.length || undefined}>
    {notes && !empty && <Guide topics={notes.guide.topics} initiallyOpen={!!state.draft && !state.draft.base.text && isWide} />}
    <Panel id="system-notes" title="System notes" description={description} action={notes?.text && !state.draft && !state.viewing ? <button id="system-notes-edit" className="btn" data-variant="secondary" type="button" onClick={store.edit}>Edit</button> : undefined}>
      <span id="system-notes-status" className="sr-only" role="status">{state.message}</span>
      <NotesContent state={state} store={store} now={now} />
    </Panel>
    {!!notes?.versions.length && <Versions state={state} store={store} now={now} />}
  </div>
}
