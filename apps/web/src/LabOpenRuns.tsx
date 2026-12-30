import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { ReactNode, RefObject } from 'react'
import { Icon } from './EditorShell'
import { isFirmwareRun } from './lab'
import type { LabAnyRun, LabFirmwareRun, LabRun } from './lab'
import { entryTitles, focusAfter, isFromThisPerson, visibleEntries } from './labOpenRuns'
import type { FocusTarget, RunEntry } from './labOpenRuns'
import type { PowerView } from './labPower'
import type { LabRunSession, LabRunSessionState } from './labRunSession'
import { clockText, endedRunLines, minutesText, openRunLines, originText, placeText, shortPlaceText } from './openRunTexts'
import type { OpenRunLines } from './openRunTexts'
import { RevisionText, type RevisionMeta } from './RevisionSelect'
import './LabOpenRuns.css'

const CLOCK_TICK_MS = 200
const PHONE = '(max-width: 719px)'
/** So many entries of ended runs are worth one button for all. */
const MANY_ENDED = 3

/** What the list needs for runs of the chip, whose records can be looked at while they grow. */
export type FirmwareRunList = {
  /** The run whose record is open, by the id of the firmware routes. */
  shown: string
  onShow: (run: LabFirmwareRun) => void
  /** So many emulators the server has, null until it is known. */
  places: number | null
  /** The design has several devices, so an entry names its own. */
  namesDevice: boolean
  liveBadge: (run: LabFirmwareRun) => { word: string; tone: string }
  /** The live view of a device that the shown revision does not have, and so no power bar either. */
  absent?: { run: string; power: Pick<PowerView, 'label' | 'disabled'>; problem: string; onPowerOff: () => void } | null
}

export type LabOpenRunsProps = {
  revisionMeta?: RevisionMeta
  session: Pick<LabRunSession, 'stop' | 'raise' | 'again' | 'dismiss' | 'showUnstored' | 'clockNow'>
  state: Pick<LabRunSessionState, 'estimates' | 'stopping' | 'isOffline' | 'limitS' | 'starting' | 'focusRequest' | 'lastStarted' | 'becameResult' | 'successors'>
  entries: RunEntry[]
  /** The viewed revision. A run of another one names it. */
  revision: string
  isCurrentRevision: (revision: string) => boolean
  canRun: boolean
  /** Only for the list of runs of the chip. */
  firmware?: FirmwareRunList
}

/** Runs that are not a result yet, on top of the results: simulations in Circuit, runs of the chip in Firmware. */
export function LabOpenRuns(props: LabOpenRunsProps) {
  const { state, entries } = props
  const [showsAll, setShowsAll] = useState(false)
  const shown = visibleEntries(entries, showsAll)
  const hidden = entries.length - visibleEntries(entries, false).length
  const titles = entryTitles(entries)
  const ended = entries.filter(({ kind }) => kind === 'ended').map(({ run }) => run.id)
  useRunFocus(shown.map(({ run }) => run.id), { ...state, isFirmware: !!props.firmware })
  const { focusRequest } = state
  const answered = useRef(focusRequest)
  useEffect(() => {
    if (!focusRequest || focusRequest === answered.current) return
    answered.current = focusRequest
    if (!shown.some(({ run }) => run.id === focusRequest.id)) setShowsAll(true)
    // After the entry was drawn, if it was folded away.
    const frame = requestAnimationFrame(() => (props.firmware ? focusOnFirmware : focusOn)({ kind: 'entry', id: focusRequest.id }))
    return () => cancelAnimationFrame(frame)
  }, [focusRequest])
  const section = useRef<HTMLElement>(null)
  useNewEntry(section, state, () => { if (!shown.some(({ run }) => run.id === state.lastStarted)) setShowsAll(true) })
  if (!entries.length) return null
  return <section id="lab-open-runs" ref={section} aria-labelledby="lab-open-runs-title">
    <div className="lab-open-runs-heading">
      <h3 id="lab-open-runs-title" className="section-title" tabIndex={-1}>{props.firmware ? 'In progress' : 'Runs'}</h3>
      {ended.length >= MANY_ENDED && <button type="button" id="lab-open-runs-dismiss" className="btn" data-variant="link" onClick={() => props.session.dismiss(...ended)}>Dismiss all</button>}
    </div>
    <ul className="lab-open-runs">{shown.map(entry => <Entry key={entry.run.id} {...props} entry={entry} title={titles.get(entry.run.id)!} />)}</ul>
    {hidden > 0 && <button type="button" id="lab-open-runs-more" className="btn" data-variant="link" aria-expanded={showsAll}
      onClick={() => setShowsAll(!showsAll)}>{showsAll ? 'Show fewer' : `Show ${hidden} more`}</button>}
  </section>
}

function EntryContent({ entry, ...props }: LabOpenRunsProps & { entry: RunEntry; title: string }) {
  switch (entry.kind) {
    case 'own': return <OwnRun {...props} run={entry.run} />
    case 'other': return <OtherRun {...props} run={entry.run} />
    case 'ended': return <EndedRun {...props} run={entry.run} />
    case 'live': return <LiveView {...props} run={entry.run} />
  }
}

function Entry(props: LabOpenRunsProps & { entry: RunEntry; title: string }) {
  const { entry: { run, kind } } = props
  return <li className="lab-open-run" data-lab-run={run.id} data-run-kind={kind} data-run-state={kind === 'ended' ? 'ended' : run.state} tabIndex={-1}><EntryContent {...props} /></li>
}

type EntryProps<Run extends LabAnyRun = LabAnyRun> = Omit<LabOpenRunsProps, 'entries'> & { run: Run; title: string }

const linesOf = ({ run, firmware, state: { estimates, stopping, isOffline, limitS } }: EntryProps): OpenRunLines => {
  const estimate = estimates.get(run.id)
  return openRunLines({ run, projectLimitS: limitS, needsS: estimate?.needsS ?? null, isTooLong: !!estimate?.isTooLong, isOffline, isStopping: stopping.has(run.id), places: firmware?.places })
}

type NameProps = Pick<EntryProps, 'run' | 'title' | 'revision' | 'firmware' | 'revisionMeta'>

const DeviceOf = ({ run, firmware }: NameProps) => firmware?.namesDevice && isFirmwareRun(run) ? <span className="mono muted lab-open-run-ref">{run.firmware.ref}</span> : null
const RevisionOf = ({ run, revision, revisionMeta }: NameProps) => run.revision === revision ? null : <> <span className="muted"><RevisionText meta={revisionMeta} revision={run.revision} /></span></>

function RunName(props: NameProps) {
  return <span className="lab-open-run-name">{props.title}<DeviceOf {...props} /><RevisionOf {...props} /></span>
}

/** The name of a run of the chip opens its record, which grows while the run works. */
function OpeningName({ children, ...props }: NameProps & { children?: ReactNode }) {
  const { run, title, firmware } = props
  if (!firmware || !isFirmwareRun(run)) return <RunName {...props} />
  const { firmware: { run: id } } = run
  return <span className="lab-open-run-name">
    <button type="button" className="btn lab-open-run-open" data-variant="link" data-firmware-run={id} aria-current={firmware.shown === id ? 'true' : undefined} onClick={() => firmware.onShow(run)}>{title}</button>
    <DeviceOf {...props} /><RevisionOf {...props} />{children}
  </span>
}

/** One line for everybody, because the power bar has its clock and Power off. Without a bar the line has the button. */
function LiveView(props: EntryProps<LabFirmwareRun>) {
  const { run, title, firmware } = props
  const badge = firmware!.liveBadge(run)
  const absent = firmware!.absent?.run === run.firmware.run ? firmware!.absent : null
  return <>
    <OpeningName {...props}>{!isFromThisPerson(run) && <span className="muted lab-open-run-origin">{originText(run)}</span>}</OpeningName>
    <span className="badge" data-status={badge.tone}>{badge.word}</span>
    {absent && <button type="button" className="btn lab-open-run-action" data-variant="link" data-run-action="power" aria-label={`${absent.power.label} ${title}, ${run.firmware.ref}`}
      aria-disabled={absent.power.disabled || undefined} onClick={() => { if (!absent.power.disabled) absent.onPowerOff() }}>{absent.power.label}</button>}
    {absent?.problem && <p role="alert" className="lab-field-error lab-open-run-problem">{absent.problem}</p>}
  </>
}

function OwnRun(props: EntryProps) {
  const lines = linesOf(props)
  return <>
    <OpeningName {...props} />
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
  const { run, canRun, state, firmware } = props
  const lines = linesOf(props)
  const isWaiting = run.state === 'waiting' && run.started === null
  const note = isWaiting && isFirmwareRun(run) ? `${lines.state}. The time limit has not started.` : lines.note
  return <details onToggle={({ currentTarget }) => { if (currentTarget.open) currentTarget.closest('li')?.scrollIntoView({ block: 'nearest' }) }}>
    <summary>
      <RunName {...props} />
      <span className="lab-open-run-side">{isWaiting ? 'Waiting' : shortPlaceText(run)}</span>
      <Icon name="Chevron" />
      <span className="muted">{originText(run)}</span>
      <span className="muted lab-open-run-side"><FoldedState {...props} lines={lines} isWaiting={isWaiting} /></span>
    </summary>
    <div className="lab-open-run-body">
      {isFirmwareRun(run) && !isWaiting && lines.side && <span>{lines.side}</span>}
      <span className="lab-open-run-bar"><Bar {...props} lines={lines} /></span>
      <Note {...props} lines={canRun ? { ...lines, note } : { ...lines, note, allowS: null }}
        first={firmware && isFirmwareRun(run) && <button type="button" className="btn" data-variant="link" data-run-action="show" data-firmware-run={run.firmware.run} onClick={() => firmware.onShow(run)}>Show record</button>}>
        {canRun && <StopButton {...props} />}
      </Note>
      {state.stopping.has(run.id) && <p className="muted">{lines.state}</p>}
    </div>
  </details>
}

function FoldedState({ lines, isWaiting, ...props }: EntryProps & { lines: OpenRunLines; isWaiting: boolean }) {
  if (lines.warning) return <span className="badge" data-status="warning">Limit too low</span>
  if (props.state.isOffline) return lines.state
  if (isWaiting) return null
  return props.run.state === 'waiting' ? 'Paused' : <Clock {...props} />
}

function EndedRun(props: EntryProps<LabRun>) {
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
  return <progress className="progress" max={1} value={lines.bar} aria-label={`Progress of ${title}`} aria-valuetext={placeText(run)} />
}

/** `first` stands before the button that allows more time. */
function Note({ run, session, lines, first, children }: EntryProps & { lines: OpenRunLines; first?: ReactNode; children?: ReactNode }) {
  const { note, warning, allowS } = lines
  return <>
    <div className="lab-open-run-note">
      {warning ? <p className="badge" data-status="warning">{warning}</p> : <p>{note}</p>}
      {children}
    </div>
    {(first || allowS !== null) && <div className="lab-open-run-actions">
      {first}
      {allowS !== null && <button type="button" className="btn" data-variant="secondary" data-run-action="raise" onClick={() => void session.raise(run.id, allowS)}>Allow {minutesText(allowS)}</button>}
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

const focusOn = (target: FocusTarget, options?: FocusOptions) => document.querySelector<HTMLElement>(selectorOf(target))?.focus(options)

const isInView = (element: HTMLElement | null | undefined): element is HTMLElement => !!element?.offsetParent

/** In Firmware an entry has its name to be focused, and an ended run has a row, which can be folded away with the others. */
function focusOnFirmware(target: FocusTarget, options?: FocusOptions) {
  const list = document.getElementById('firmware-run-list')
  const find = (selector: string) => list?.querySelector<HTMLElement>(selector)
  if (target.kind === 'entry') return (find(`${selectorOf(target)} .lab-open-run-open`) ?? find(selectorOf(target)))?.focus(options)
  if (target.kind !== 'result' && target.kind !== 'results') return focusOn(target, options)
  const row = target.kind === 'result' ? find(`.lab-run-row[data-firmware-run="${target.id}"]`) : find('.lab-run-row')
  ;(isInView(row) ? row : find('[data-run-list-toggle] button'))?.focus(options)
}

const SCROLLING_EVENTS = ['wheel', 'touchmove', 'keydown'] as const

/** Brings the entry of the run that was started here last into view: in the list, and on a phone also on the page. */
function useNewEntry(section: RefObject<HTMLElement | null>, { starting, lastStarted }: Pick<LabRunSessionState, 'starting' | 'lastStarted'>, unfold: () => void) {
  // The place of the page tells nothing: the browser moves it when the entry comes in above what is in view.
  const mayHaveScrolled = useRef(false)
  const isStarting = !!starting
  useLayoutEffect(() => {
    if (!isStarting) return
    mayHaveScrolled.current = false
    const note = () => { mayHaveScrolled.current = true }
    SCROLLING_EVENTS.forEach(name => document.addEventListener(name, note, { passive: true }))
    return () => SCROLLING_EVENTS.forEach(name => document.removeEventListener(name, note))
  }, [isStarting])
  const shown = useRef(lastStarted)
  useEffect(() => {
    if (!lastStarted || lastStarted === shown.current) return
    shown.current = lastStarted
    unfold()
    // After the entry was drawn, if it was folded away.
    const frame = requestAnimationFrame(() => {
      const entry = section.current?.querySelector(`[data-lab-run="${lastStarted}"]`)
      const list = section.current?.parentElement
      if (!entry || !list) return
      list.scrollTo({ top: 0 })
      list.scrollTo({ top: Math.max(0, entry.getBoundingClientRect().bottom - list.getBoundingClientRect().bottom) })
      if (!mayHaveScrolled.current && window.matchMedia(PHONE).matches) entry.scrollIntoView({ block: 'nearest' })
    })
    return () => cancelAnimationFrame(frame)
  }, [lastStarted])
}

/** Takes the focus on when the entry, or the button in it, that has it goes away with this drawing. */
function useRunFocus(ids: string[], { becameResult, successors, isFirmware }: Pick<LabRunSessionState, 'becameResult' | 'successors'> & { isFirmware: boolean }) {
  const before = useRef(ids)
  const active = typeof document === 'undefined' ? null : document.activeElement
  const wasHere = !!active?.closest('#lab-open-runs')
  const id = active?.closest<HTMLElement>('[data-lab-run]')?.dataset.labRun ?? null
  const action = active?.closest<HTMLElement>('[data-run-action]')?.dataset.runAction ?? null
  useLayoutEffect(() => {
    if (wasHere && document.activeElement === document.body) {
      const hasAction = id !== null && action !== null && !!document.querySelector(selectorOf({ kind: 'action', id, action }))
      const move = isFirmware ? focusOnFirmware : focusOn
      move(focusAfter({ id, action, hasAction, before: before.current, after: ids, results: becameResult, successors }), { preventScroll: true })
    }
    before.current = ids
  })
}
