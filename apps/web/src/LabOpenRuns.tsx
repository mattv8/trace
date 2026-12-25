import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { Icon } from './EditorShell'
import type { LabRun } from './lab'
import { focusAfter, runTitle, visibleEntries } from './labOpenRuns'
import type { FocusTarget, RunEntry } from './labOpenRuns'
import type { LabRunSession, LabRunSessionState } from './labRunSession'
import { clockText, endedRunLines, minutesText, openRunLines, originText, reachedText } from './openRunTexts'
import type { OpenRunLines } from './openRunTexts'
import './LabOpenRuns.css'

const CLOCK_TICK_MS = 200
const HASH_DIGITS = 12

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
  useEffect(() => { if (state.lastStarted) section.current?.parentElement?.scrollTo({ top: 0 }) }, [state.lastStarted])
  if (!entries.length) return null
  return <section id="lab-open-runs" ref={section} aria-labelledby="lab-open-runs-title">
    <h3 id="lab-open-runs-title" className="section-title" tabIndex={-1}>Runs</h3>
    <ul className="lab-open-runs">{shown.map(entry => <Entry key={entry.run.id} {...props} entry={entry} />)}</ul>
    {hidden > 0 && <button type="button" id="lab-open-runs-more" className="btn" data-variant="link" aria-expanded={showsAll}
      onClick={() => setShowsAll(!showsAll)}>{showsAll ? 'Show fewer' : `Show ${hidden} more`}</button>}
  </section>
}

const CONTENTS = { own: OwnRun, other: OtherRun, ended: EndedRun }

function Entry(props: LabOpenRunsProps & { entry: RunEntry }) {
  const { entry: { run, kind } } = props
  const Content = CONTENTS[kind]
  return <li className="lab-open-run" data-lab-run={run.id} data-run-kind={kind} data-run-state={kind === 'ended' ? 'ended' : run.state} tabIndex={-1}><Content {...props} run={run} /></li>
}

type EntryProps = LabOpenRunsProps & { run: LabRun }

const linesOf = ({ run, state: { estimates, stopping, isOffline } }: EntryProps): OpenRunLines => {
  const estimate = estimates.get(run.id)
  return openRunLines({ run, needsS: estimate?.needsS ?? null, isTooLong: !!estimate?.isTooLong, isOffline, isStopping: stopping.has(run.id) })
}

function RunName({ run, revision }: { run: LabRun; revision: string }) {
  return <span className="lab-open-run-name">{runTitle(run)}{run.revision !== revision && <> <span className="mono muted">{run.revision.slice(0, HASH_DIGITS)}</span></>}</span>
}

function OwnRun(props: EntryProps) {
  const { run, revision } = props
  const lines = linesOf(props)
  return <>
    <RunName run={run} revision={revision} />
    <StopButton {...props} />
    <span className="lab-open-run-line">
      <span className="lab-open-run-state">{lines.hasSpinner && <span className="spinner" aria-hidden="true" />}<span>{lines.state}{lines.hasClock && <> <Clock {...props} /></>}</span></span>
      <span>{lines.side}</span>
    </span>
    <span className="lab-open-run-bar"><Bar run={run} lines={lines} /></span>
    <Note {...props} lines={lines} />
  </>
}

function OtherRun(props: EntryProps) {
  const { run, revision, canRun, state } = props
  const lines = linesOf(props)
  const isWaiting = run.state === 'waiting' && run.started === null
  return <details>
    <summary>
      <RunName run={run} revision={revision} />
      <span className="lab-open-run-side">{isWaiting ? 'Waiting' : lines.side}</span>
      <Icon name="Chevron" />
      <span className="muted">{originText(run)}</span>
      <span className="muted lab-open-run-side"><FoldedState {...props} lines={lines} isWaiting={isWaiting} /></span>
    </summary>
    <div className="lab-open-run-body">
      <span className="lab-open-run-bar"><Bar run={run} lines={lines} /></span>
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

function EndedRun({ run, revision, session, state, isCurrentRevision }: EntryProps) {
  const { badge, text, action } = endedRunLines({ run, projectLimitS: state.limitS, isCurrentRevision: isCurrentRevision(run.revision) })
  const isRepeating = state.starting?.again === run.id
  return <>
    <span className="lab-open-run-name"><RunName run={run} revision={revision} /><span className="badge" data-status={badge.tone}>{badge.word}</span></span>
    <button key="dismiss" type="button" className="icon-btn lab-open-run-action" data-run-action="dismiss" aria-label={`Dismiss ${runTitle(run)}`} title="Dismiss" onClick={() => session.dismiss(run.id)}><Icon name="Close" /></button>
    <p className="lab-open-run-note">{text}</p>
    {action && <div className="lab-open-run-actions">
      {action.does === 'show'
        ? <button type="button" className="btn" data-variant="secondary" data-run-action="show" onClick={() => void session.showUnstored(run.id)}>{action.label}</button>
        : <button type="button" className="btn" data-variant="secondary" data-run-action="again" aria-disabled={isRepeating || undefined}
          onClick={() => { if (!state.starting) void session.again(run.id, action.limitS) }}>{action.label}</button>}
    </div>}
  </>
}

function StopButton({ run, session, state }: EntryProps) {
  const isStopping = state.stopping.has(run.id)
  return <button key="stop" type="button" className="btn lab-open-run-action" data-variant="link" data-run-action="stop" aria-label={`Stop ${runTitle(run)}`}
    aria-disabled={isStopping || undefined} onClick={() => { if (!isStopping) void session.stop(run.id) }}>Stop</button>
}

function Bar({ run, lines }: { run: LabRun; lines: OpenRunLines }) {
  if (lines.bar === null) return null
  return <progress className="progress" max={1} value={lines.bar} aria-label={`Progress of ${runTitle(run)}`} aria-valuetext={reachedText(run.reached, run.progress)} />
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
    case 'stop': return `[data-lab-run="${target.id}"] [data-run-action="stop"]`
    case 'result': return `[data-lab-result="${target.id}"]`
    case 'title': return '#lab-open-runs-title'
    case 'results': return '#lab-result-list-title'
  }
}

function focusOn(target: FocusTarget, preventScroll: boolean) {
  document.querySelector<HTMLElement>(selectorOf(target))?.focus({ preventScroll })
}

/** Takes the focus on when the entry, or the button in it, that has it goes away with this drawing. */
function useRunFocus(ids: string[], { becameResult, successors }: Pick<LabRunSessionState, 'becameResult' | 'successors'>) {
  const before = useRef(ids)
  const active = typeof document === 'undefined' ? null : document.activeElement
  const id = active?.closest<HTMLElement>('[data-lab-run]')?.dataset.labRun
  const action = active?.closest<HTMLElement>('[data-run-action]')?.dataset.runAction ?? null
  useLayoutEffect(() => {
    if (id !== undefined && document.activeElement === document.body) {
      focusOn(focusAfter({ id, action, before: before.current, after: ids, results: becameResult, successors }), true)
    }
    before.current = ids
  })
}
