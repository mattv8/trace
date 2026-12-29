import { useEffect, useRef, useState } from 'react'
import { FieldStatus } from './FieldStatus'
import { endedAtLimit } from './fieldTexts'
import { countBadge, fieldWords, resultTitle } from './labResults'
import { relativeTime } from './labRuns'
import { MetaRow } from './MetaRow'
import type { ResultTab } from './inspectorSections'
import type { FieldRun, FieldRunState, FieldView } from './useFieldView'
import './SimulationRuns.css'

/** Keyboard choices settle before they start a field calculation. */
const REST_MS = 400
type Entry = { id: string; title: string; created?: string; state: FieldRunState | null; run?: FieldRun; other: boolean }
const GROUPS = ['Fields ready', 'No fields yet', 'Fields not available', 'Another revision']

/** Delays keyboard choices while pointer choices take effect immediately. */
export function createRunChoice(pick: (run: FieldRun) => void) {
  let timer: ReturnType<typeof setTimeout> | undefined
  let pending: FieldRun | null = null
  function cancel() {
    clearTimeout(timer)
    pending = null
  }
  function commit() {
    const run = pending
    cancel()
    if (run) pick(run)
  }
  return {
    choose(run: FieldRun, keyboard: boolean) {
      cancel()
      pending = run
      if (keyboard) timer = setTimeout(commit, REST_MS)
      else commit()
    },
    commit,
    cancel,
  }
}

/**
 * Shows the run where it is chosen, and turns the results on there, as a chosen quantity does. A choice with the keyboard
 * counts later, and the page may view another revision by then. That one does not have the run.
 */
export function showRunIn(field: FieldView, tab: ResultTab, run: FieldRun) {
  if (!field.runs.some(item => item.id === run.id)) return
  field.pickRun(run)
  field.setShownIn(tab, true)
}

function entries(field: FieldView, revision: string): Entry[] {
  const runs: Entry[] = field.runs.map(run => ({ id: run.id, title: resultTitle(run), created: run.created, state: run.fields ?? 'none', run, other: false }))
  if (field.result && !runs.some(run => run.id === field.result!.id)) {
    const run = field.shownRun ?? undefined
    runs.unshift({ id: field.result.id, title: field.result.label, created: run?.created, state: field.state ?? run?.fields ?? null, run, other: field.result.revision !== revision })
  }
  return runs
}

function groupOf(entry: Entry): string {
  if (entry.other) return 'Another revision'
  if (entry.state === 'ready') return 'Fields ready'
  if (entry.state === 'failed' || entry.state === 'refused') return 'Fields not available'
  return 'No fields yet'
}

/** What is wrong with the checks of a run, if anything is. */
function checkProblem(run: FieldRun | null | undefined) {
  const count = run && countBadge(run.checks)
  return count && count.tone !== 'pass' ? count : undefined
}

/** The title with the problem, so that it shows before the run is chosen, and with the time where titles repeat. */
function optionText({ title, created, run }: Entry, isRepeated: boolean): string {
  return [title, run?.purpose === 'diagnostic' && 'Diagnostic', checkProblem(run)?.word, isRepeated && created && new Date(created).toLocaleString()].filter(Boolean).join(', ')
}

/** The shown run and any problem that must remain visible while folded. */
export function SimulationValue({ field }: { field: FieldView }) {
  if (!field.result) return null
  const problem = checkProblem(field.shownRun)
  const state = field.state ?? field.shownRun?.fields
  const words = fieldWords({ status: null, fields: state, fields_code: field.code })
  return <span className="simulation-value"><span className="simulation-value-title" title={field.result.label}>{field.result.label}</span>
    {field.shownRun?.purpose === 'diagnostic' && <span className="badge" data-status="neutral" data-variant="tag">Diagnostic</span>}
    {problem && <span className="badge" data-status={problem.tone}>{problem.word}</span>}
    {words && <span className="badge" data-status={state === 'failed' ? 'fail' : 'neutral'}>{words}</span>}
  </span>
}

/** Chooses a run without starting every intermediate keyboard choice. */
export function SimulationRuns({ field, revision, tab, canRun, onOpenLab }: { field: FieldView; revision: string; tab: ResultTab; canRun: boolean; onOpenLab: () => void }) {
  const list = entries(field, revision)
  const current = field.shownRun
  const badge = current && countBadge(current.checks)
  const age = current && relativeTime(current.created, new Date())
  const [pending, setPending] = useState<string | null>(null)
  const keyboard = useRef(false)
  const latest = useRef({ field, tab })
  latest.current = { field, tab }
  const [choice] = useState(() => createRunChoice(run => {
    showRunIn(latest.current.field, latest.current.tab, run)
    setPending(null)
  }))
  const displayedId = field.result?.id
  useEffect(() => {
    choice.cancel()
    setPending(null)
  }, [displayedId, revision, choice])
  useEffect(() => () => choice.cancel(), [choice])
  function commit() {
    choice.commit()
    setPending(null)
  }
  const isStatusShown = !!field.result && ((field.state ?? current?.fields) !== 'ready' || field.dataFailed || !!endedAtLimit(field.shown?.summary ?? null) || !!field.code)
  return <div className="simulation-runs">
    <select id="inspector-run" className="field-control simulation-select" aria-label="Simulation" value={pending ?? field.result?.id ?? ''}
      onKeyDown={() => { keyboard.current = true }} onPointerDown={() => { keyboard.current = false }} onBlur={commit}
      onChange={event => {
        const run = list.find(item => item.id === event.target.value)?.run
        if (!run) return
        setPending(run.id)
        choice.choose(run, keyboard.current)
      }}>
      {!field.result && <option value="" disabled>Choose a simulation</option>}
      {GROUPS.map(group => {
        const members = list.filter(entry => groupOf(entry) === group)
        return members.length > 0 && <optgroup key={group} label={group}>{members.map(entry =>
          <option key={entry.id} value={entry.id}>{optionText(entry, list.filter(item => item.title === entry.title).length > 1)}</option>)}</optgroup>
      })}
    </select>
    {field.result && <div className="simulation-meta">
      <MetaRow items={[...(current?.purpose === 'diagnostic' ? [<span className="badge" data-status="neutral" data-variant="tag">Diagnostic</span>] : []), ...(badge ? [<span className="badge" data-status={badge.tone}>{badge.word}</span>] : []), ...(age ? [age] : [])]} />
      <button id="field-show-lab" type="button" className="btn" data-variant="link" onClick={onOpenLab}>Show in Lab</button>
    </div>}
    {isStatusShown && <div id="simulation-status"><FieldStatus field={field} canRun={canRun} heir="inspector-run" /></div>}
  </div>
}
