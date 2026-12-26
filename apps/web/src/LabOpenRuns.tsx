import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { ReactNode, RefObject } from 'react'
import { Icon } from './EditorShell'
import type { LabRun } from './lab'
import { entryTitles, focusAfter, visibleEntries } from './labOpenRuns'
import type { FocusTarget, RunEntry } from './labOpenRuns'
import type { LabRunSession, LabRunSessionState } from './labRunSession'
import { clockText, endedRunLines, minutesText, openRunLines, originText, reachedText } from './openRunTexts'
import type { OpenRunLines } from './openRunTexts'
import './LabOpenRuns.css'

const CLOCK_TICK_MS = 200
const PHONE = '(max-width: 719px)'
const HASH_DIGITS = 12
/** So many entries of ended runs are worth one button for all. */
const MANY_ENDED = 3

export type LabOpenRunsProps = {
  session: Pick<LabRunSession, 'stop' | 'raise' | 'again' | 'dismiss' | 'showUnstored' | 'clockNow'>
  state: Pick<LabRunSessionState, 'estimates' | 'stopping' | 'isOffline' | 'limitS' | 'starting' | 'focusRequest' | 'lastStarted' | 'becameResult' | 'successors'>
  entries: RunEntry[]
  /** The viewed revision. A run of another one names it. */
  revision: string
  isCurrentRevision: (revision: string) => boolean
  canRun: boolean
}

/** Simulations that are not a result yet, on top of the results. */
export function LabOpenRuns(props: LabOpenRunsProps) {
  const { state, entries } = props
  const [showsAll, setShowsAll] = useState(false)
  const shown = visibleEntries(entries, showsAll)
  const hidden = entries.length - visibleEntries(entries, false).length
  const titles = entryTitles(entries)
  const ended = entries.filter(({ kind }) => kind === 'ended').map(({ run }) => run.id)
  useRunFocus(shown.map(({ run }) => run.id), state)
  const { focusRequest } = state
  useEffect(() => {
    if (!focusRequest) return
    if (!shown.some(({ run }) => run.id === focusRequest.id)) setShowsAll(true)
    // After the entry was drawn, if it was folded away.
    const frame = requestAnimationFrame(() => focusOn({ kind: 'entry', id: focusRequest.id }, false))
    return () => cancelAnimationFrame(frame)
  }, [focusRequest])
  const section = useRef<HTMLElement>(null)
  useNewEntry(section, state, () => { if (!shown.some(({ run }) => run.id === state.lastStarted)) setShowsAll(true) })
  if (!entries.length) return null
  return <section id="lab-open-runs" ref={section} aria-labelledby="lab-open-runs-title">
    <div className="lab-open-runs-heading">
      <h3 id="lab-open-runs-title" className="section-title" tabIndex={-1}>Runs</h3>
      {ended.length >= MANY_ENDED && <button type="button" id="lab-open-runs-dismiss" className="btn" data-variant="link" onClick={() => props.session.dismiss(...ended)}>Dismiss all</button>}
    </div>
    <ul className="lab-open-runs">{shown.map(entry => <Entry key={entry.run.id} {...props} entry={entry} title={titles.get(entry.run.id)!} />)}</ul>
    {hidden > 0 && <button type="button" id="lab-open-runs-more" className="btn" data-variant="link" aria-expanded={showsAll}
      onClick={() => setShowsAll(!showsAll)}>{showsAll ? 'Show fewer' : `Show ${hidden} more`}</button>}
  </section>
}

const CONTENTS = { own: OwnRun, other: OtherRun, ended: EndedRun }

function Entry(props: LabOpenRunsProps & { entry: RunEntry; title: string }) {
  const { entry: { run, kind } } = props
  const Content = CONTENTS[kind]
  return <li className="lab-open-run" data-lab-run={run.id} data-run-kind={kind} data-run-state={kind === 'ended' ? 'ended' : run.state} tabIndex={-1}><Content {...props} run={run} /></li>
}

type EntryProps = LabOpenRunsProps & { run: LabRun; title: string }

const linesOf = ({ run, state: { estimates, stopping, isOffline, limitS } }: EntryProps): OpenRunLines => {
  const estimate = estimates.get(run.id)
  return openRunLines({ run, projectLimitS: limitS, needsS: estimate?.needsS ?? null, isTooLong: !!estimate?.isTooLong, isOffline, isStopping: stopping.has(run.id) })
}

function RunName({ run, title, revision }: Pick<EntryProps, 'run' | 'title' | 'revision'>) {
  return <span className="lab-open-run-name">{title}{run.revision !== revision && <> <span className="mono muted">{run.revision.slice(0, HASH_DIGITS)}</span></>}</span>
}

function OwnRun(props: EntryProps) {
  const { run } = props
  const lines = linesOf(props)
  return <>
    <RunName {...props} />
    <StopButton {...props} />
    <span className="lab-open-run-line">
      <span className="lab-open-run-state">{lines.hasSpinner && <span className="spinner" aria-hidden="true" />}<span>{lines.state}{lines.hasClock && <> <Clock {...props} /></>}</span></span>
      <span>{lines.side}</span>
    </span>
    <span className="lab-open-run-bar"><Bar {...props} lines={lines} /></span>
    <Note {...props} lines={lines} />
  </>
}

function OtherRun(props: EntryProps) {
  const { run, canRun, state } = props
  const lines = linesOf(props)
  const isWaiting = run.state === 'waiting' && run.started === null
  return <details onToggle={({ currentTarget }) => { if (currentTarget.open) currentTarget.closest('li')?.scrollIntoView({ block: 'nearest' }) }}>
    <summary>
      <RunName {...props} />
      <span className="lab-open-run-side">{isWaiting ? 'Waiting' : lines.side}</span>
      <Icon name="Chevron" />
      <span className="muted">{originText(run)}</span>
      <span className="muted lab-open-run-side"><FoldedState {...props} lines={lines} isWaiting={isWaiting} /></span>
    </summary>
    <div className="lab-open-run-body">
      <span className="lab-open-run-bar"><Bar {...props} lines={lines} /></span>
      <Note {...props} lines={canRun ? lines : { ...lines, allowS: null }}>{canRun && <StopButton {...props} />}</Note>
      {state.stopping.has(run.id) && <p className="muted">{lines.state}</p>}
    </div>
  </details>
}

function FoldedState({ lines, isWaiting, ...props }: EntryProps & { lines: OpenRunLines; isWaiting: boolean }) {
  if (lines.warning) return <span className="badge" data-status="warning">Limit too low</span>
  if (props.state.isOffline) return lines.state
  return isWaiting ? null : <Clock {...props} />
}

function EndedRun(props: EntryProps) {
  const { run, title, session, state, isCurrentRevision } = props
  const { badge, text, action } = endedRunLines({ run, projectLimitS: state.limitS, isCurrentRevision: isCurrentRevision(run.revision) })
  const isRepeating = state.starting?.again === run.id
  // Whoever stopped a run knows why it ended, so it takes no more room than it has to.
  const isShort = run.state === 'stopped'
  const actions = action && <div className="lab-open-run-actions">
    {action.does === 'show'
      ? <button type="button" className="btn" data-variant="secondary" data-run-action="show" onClick={() => void session.showUnstored(run.id)}>{action.label}</button>
      : <button type="button" className="btn" data-variant={isShort ? 'link' : 'secondary'} data-run-action="again" aria-label={`${action.label}: ${title}`} aria-disabled={isRepeating || undefined}
        onClick={() => { if (!state.starting) void session.again(run.id, action.limitS) }}>{action.label}</button>}
  </div>
  return <>
    {isShort ? <RunName {...props} /> : <span className="lab-open-run-name"><RunName {...props} /><span className="badge" data-status={badge.tone}>{badge.word}</span></span>}
    <button key="dismiss" type="button" className="icon-btn lab-open-run-action" data-run-action="dismiss" aria-label={`Dismiss ${title}`} title="Dismiss" onClick={() => session.dismiss(run.id)}><Icon name="Close" /></button>
    {isShort
      ? <div className="lab-open-run-short"><span className="badge" data-status={badge.tone}>{text}</span>{actions}</div>
      : <><p className="lab-open-run-note">{text}</p>{actions}</>}
  </>
}

function StopButton({ run, title, session, state }: EntryProps) {
  const isStopping = state.stopping.has(run.id)
  return <button key="stop" type="button" className="btn lab-open-run-action" data-variant="link" data-run-action="stop" aria-label={`Stop ${title}`}
    aria-disabled={isStopping || undefined} onClick={() => { if (!isStopping) void session.stop(run.id) }}>Stop</button>
}

function Bar({ run, title, lines }: EntryProps & { lines: OpenRunLines }) {
  if (lines.bar === null) return null
  return <progress className="progress" max={1} value={lines.bar} aria-label={`Progress of ${title}`} aria-valuetext={reachedText(run.reached, run.progress)} />
}

function Note({ run, session, lines, children }: EntryProps & { lines: OpenRunLines; children?: ReactNode }) {
  const { note, warning, allowS } = lines
  return <>
    <div className="lab-open-run-note">
      {warning ? <p className="badge" data-status="warning">{warning}</p> : <p>{note}</p>}
      {children}
    </div>
    {allowS !== null && <div className="lab-open-run-actions">
      <button type="button" className="btn" data-variant="secondary" data-run-action="raise" onClick={() => void session.raise(run.id, allowS)}>Allow {minutesText(allowS)}</button>
    </div>}
  </>
}

/** Draws nothing but itself again, so that an entry with the focus stays as it is. */
function Clock({ run, session }: EntryProps) {
  const read = () => clockText(session.clockNow(run.id) ?? run.seconds)
  const [, setText] = useState(read)
  useEffect(() => {
    const timer = setInterval(() => setText(read()), CLOCK_TICK_MS)
    return () => clearInterval(timer)
  }, [run.id, session])
  return <>{read()}</>
}

function selectorOf(target: FocusTarget): string {
  switch (target.kind) {
    case 'entry': return `[data-lab-run="${target.id}"]`
    case 'action': return `[data-lab-run="${target.id}"] [data-run-action="${target.action}"]`
    case 'result': return `[data-lab-result="${target.id}"]`
    case 'title': return '#lab-open-runs-title'
    case 'results': return '#lab-result-list-title'
  }
}

function focusOn(target: FocusTarget, preventScroll: boolean) {
  document.querySelector<HTMLElement>(selectorOf(target))?.focus({ preventScroll })
}

/** Brings the entry of the run that was started here last into view: in the list, and on a phone also on the page. */
function useNewEntry(section: RefObject<HTMLElement | null>, { starting, lastStarted }: Pick<LabRunSessionState, 'starting' | 'lastStarted'>, unfold: () => void) {
  const pageTop = () => document.getElementById('lab-panel')?.scrollTop ?? 0
  const topAtPress = useRef(0)
  useLayoutEffect(() => { if (starting) topAtPress.current = pageTop() }, [starting])
  useEffect(() => {
    if (!lastStarted) return
    const hasScrolled = pageTop() !== topAtPress.current
    unfold()
    // After the entry was drawn, if it was folded away.
    const frame = requestAnimationFrame(() => {
      const entry = section.current?.querySelector(`[data-lab-run="${lastStarted}"]`)
      const list = section.current?.parentElement
      if (!entry || !list) return
      list.scrollTo({ top: 0 })
      list.scrollTo({ top: Math.max(0, entry.getBoundingClientRect().bottom - list.getBoundingClientRect().bottom) })
      if (!hasScrolled && window.matchMedia(PHONE).matches) entry.scrollIntoView({ block: 'nearest' })
    })
    return () => cancelAnimationFrame(frame)
  }, [lastStarted])
}

/** Takes the focus on when the entry, or the button in it, that has it goes away with this drawing. */
function useRunFocus(ids: string[], { becameResult, successors }: Pick<LabRunSessionState, 'becameResult' | 'successors'>) {
  const before = useRef(ids)
  const active = typeof document === 'undefined' ? null : document.activeElement
  const wasHere = !!active?.closest('#lab-open-runs')
  const id = active?.closest<HTMLElement>('[data-lab-run]')?.dataset.labRun ?? null
  const action = active?.closest<HTMLElement>('[data-run-action]')?.dataset.runAction ?? null
  useLayoutEffect(() => {
    if (wasHere && document.activeElement === document.body) {
      const hasAction = id !== null && action !== null && !!document.querySelector(selectorOf({ kind: 'action', id, action }))
      focusOn(focusAfter({ id, action, hasAction, before: before.current, after: ids, results: becameResult, successors }), true)
    }
    before.current = ids
  })
}
