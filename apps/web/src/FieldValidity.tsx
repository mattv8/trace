import { useRef, useState } from 'react'
import type { FieldStackOption, FieldSummary } from './fieldApi'
import { Icon } from './EditorShell'
import { layerNames, stackFromDraft, stackGaps, stackToDraft, typicalStack, type StackDraft } from './fieldStack'
import { threeDigits } from './fieldTexts'
import { areFieldsPending } from './labCircuitState'
import { minutesText } from './openRunTexts'
import { formatSi } from './labScope'
import type { FieldView } from './useFieldView'
import './FieldValidity.css'

interface Props { field: FieldView; canRun: boolean }
interface LimitProps {
  /** What the link to the time limit says here. */
  changeLabel: string
  onChangeLimit: () => void
}
type Detail = 'standard' | 'fine'

const DETAILS: [Detail, string][] = [['standard', 'Standard'], ['fine', 'Fine']]
const isNumber = (value: unknown): value is number => typeof value === 'number'

const STOPPED_EARLY: readonly unknown[] = ['time', 'memory', 'finest']
/** Notes of the calculation that repeat a line, the tag or the table of this section. */
const SAID_HERE = [/^Above .* the board is too large for these fields\.$/, /^The stored patterns miss up to .* % at the worst moment\.$/, /^The layer stack is assumed\b/]

export const otherNotes = (notes: string[]): string[] => [...new Set(notes)].filter(note => !SAID_HERE.some(said => said.test(note)))

/** What was used, such as "0.125 mm on copper, automatic, reached 3 %." Where refinement stopped early, a note says the error. */
export function meshText({ pitch_mm: pitch, error_pct: error, limited_by: limit, automatic }: Record<string, unknown>): string {
  const parts = [
    isNumber(pitch) && `${pitch}\u00a0mm on copper`,
    automatic === true && 'automatic',
    isNumber(error) && !STOPPED_EARLY.includes(limit) && `reached ${threeDigits(error)}\u00a0%`,
    limit === 'time' && 'ended by the time limit',
  ].filter(Boolean)
  return parts.length ? `${parts.join(', ')}.` : ''
}

/** A new calculation of the same result has no summary yet; the earlier one stays, so that the section does not close under the hand. */
function useKnownSummary({ result, summary }: FieldView): FieldSummary | null {
  const known = useRef<{ result: string; summary: FieldSummary }>(undefined)
  const id = result?.id ?? ''
  if (summary) known.current = { result: id, summary }
  return known.current?.result === id ? known.current.summary : null
}

export function FieldValidity(props: Props & LimitProps) {
  const summary = useKnownSummary(props.field)
  return summary && <KnownValidity {...props} summary={summary} />
}

export function KnownValidity({ summary, field, canRun, ...limit }: Props & LimitProps & { summary: FieldSummary }) {
  const { highest_hz: highest, reproduction_error_pct: error, notes, mesh } = summary.limits
  // After a new calculation was asked for, the summary is that of the earlier one. Only its stack stays, for the form.
  const isEarlier = !field.summary || areFieldsPending(field.state)
  const rest = isEarlier ? [] : otherNotes(notes)
  const without = isEarlier ? [] : Object.entries(summary.nets).filter(([, net]) => net.state === 'missing')
  return <details id="field-validity" className="field-fold">
    <summary>Validity and stack <Icon name="Chevron" /></summary>
    <div className="field-validity">
      <p>Not release evidence. No radiation and no antenna effects.</p>
      {isNumber(highest) && !isEarlier && <p>Valid up to {formatSi(threeDigits(highest), 'Hz')} on this board.</p>}
      {isNumber(error) && !isEarlier && <p>The fields repeat the circuit simulation within {Number(error.toPrecision(2))}{'\u00a0'}%. A real board can differ more: models, layer stack and temperature are not measured.</p>}
      <p>Electric stress ranks copper on the same layer only. The insulation between layers is not ranked.</p>
      {rest.length > 0 && <ul aria-label="Notes">{rest.map(note => <li key={note}>{note}</li>)}</ul>}
      {without.length > 0 && <section data-field-missing>
        <h3>Nets without a value</h3>
        <ul>{without.map(([net, { reason }]) => <li key={net}><span className="mono">{net}</span>{reason && `: ${reason}`}</li>)}</ul>
      </section>}
      <Stack stack={summary.stack} field={field} canRun={canRun} />
      <Mesh used={isEarlier ? '' : meshText(mesh ?? {})} isEarlier={isEarlier} field={field} canRun={canRun} {...limit} />
    </div>
  </details>
}

function Stack({ stack, field, canRun }: Props & { stack: FieldSummary['stack'] }) {
  const [isChanging, setIsChanging] = useState(false)
  const gaps = stackGaps(stack)
  const send = (next: FieldStackOption | Record<string, never>) => {
    field.calculate({ stack: next, remember: ['stack'] })
    setIsChanging(false)
  }
  return <section id="field-stack" aria-labelledby="field-stack-title">
    <div className="field-stack-head">
      <h3 id="field-stack-title">Layer stack</h3>
      <span className="badge" data-variant="tag" data-status={stack.assumed ? 'warning' : 'neutral'}>{stack.assumed ? 'Assumed' : 'Declared'}</span>
    </div>
    <table className="data-table num">
      <thead><tr><th scope="col">Layer</th><th scope="col">Copper</th><th scope="col">To the next</th></tr></thead>
      <tbody>{layerNames(stack).map((name, index) => <tr key={name}>
        <td className="mono">{name}</td>
        <td>{threeDigits(stack.layers[name][1] * 1000)}{'\u00a0'}µm</td>
        <td>{gaps[index] === undefined ? '' : `${Number(gaps[index].toFixed(3))}\u00a0mm${stack.permittivity ? `, εr\u00a0${stack.permittivity[index]}` : ''}`}</td>
      </tr>)}</tbody>
    </table>
    {!canRun ? <p className="muted">Viewers cannot change the stack.</p>
      : isChanging ? <StackForm stack={stack} isOwn={!!Object.keys(field.options?.stack ?? {}).length} onUse={send} onCancel={() => setIsChanging(false)} />
        : <button type="button" className="btn" data-variant="secondary" onClick={() => setIsChanging(true)}>Change stack</button>}
  </section>
}

type StackChoice = 'typical' | 'own' | 'automatic'

function StackForm({ stack, isOwn, onUse, onCancel }: {
  stack: FieldSummary['stack']; isOwn: boolean; onUse: (stack: FieldStackOption | Record<string, never>) => void; onCancel: () => void
}) {
  const names = layerNames(stack)
  const typical = typicalStack(names)
  const [choice, setChoice] = useState<StackChoice>(typical ? 'typical' : 'own')
  const [draft, setDraft] = useState(() => stackToDraft(stack))
  const own = stackFromDraft(draft, stack)
  const chosen = choice === 'automatic' ? {} : choice === 'typical' ? typical : own.stack
  const edit = (part: keyof StackDraft, index: number, text: string) =>
    setDraft({ ...draft, [part]: draft[part].map((value, position) => position === index ? text : value) })
  return <form className="field-stack-form" onSubmit={event => { event.preventDefault(); if (chosen) onUse(chosen) }}>
    <label>Stack<select autoFocus value={choice} onChange={event => setChoice(event.target.value as StackChoice)}>
      {typical && <option value="typical">Typical {names.length}-layer 1.6 mm</option>}
      <option value="own">Own values</option>
      {isOwn && <option value="automatic">Use the automatic choice</option>}
    </select></label>
    {choice === 'own' && <>
      {names.map((name, index) => <fieldset key={name}>
        <legend className="mono">{name}</legend>
        <label>Copper (µm)<input inputMode="decimal" value={draft.copper[index]} onChange={event => edit('copper', index, event.target.value)} /></label>
        {index < names.length - 1 && <>
          <label>To {names[index + 1]} (mm)<input inputMode="decimal" value={draft.gaps[index]} onChange={event => edit('gaps', index, event.target.value)} /></label>
          <label>Permittivity<input inputMode="decimal" value={draft.permittivity[index]} onChange={event => edit('permittivity', index, event.target.value)} /></label>
        </>}
      </fieldset>)}
      {own.problem && <p className="field-stack-error" role="alert">{own.problem}</p>}
    </>}
    <p className="muted">Recalculates the fields. The circuit result stays.</p>
    <div className="field-buttons">
      <button type="submit" className="btn" data-variant="secondary" disabled={!chosen}>Use this stack</button>
      <button type="button" className="btn" data-variant="ghost" onClick={onCancel}>Cancel</button>
    </div>
  </form>
}

export function detailNote(detail: Detail, inUse: Detail): string {
  if (detail === inUse) return `These fields already use ${inUse === 'fine' ? 'Fine' : 'Standard'}.`
  return detail === 'fine' ? 'Fine uses a finer mesh and takes longer, within the time limit.' : 'Standard uses a coarser mesh and is usually quicker.'
}

/** The note while no calculation has the detail asked for. */
function askedNote(detail: Detail, isPending: boolean): string {
  const name = detail === 'fine' ? 'Fine' : 'Standard'
  return isPending ? `Calculating with ${name}.` : `The last calculation was asked to use ${name}.`
}

function Mesh({ used, isEarlier, field, canRun, changeLabel, onChangeLimit }: Props & LimitProps & { used: string; isEarlier: boolean }) {
  const inUse = field.options?.detail ?? 'standard'
  const [chosen, setChosen] = useState<Detail | null>(null)
  const detail = chosen ?? inUse
  return <section id="field-mesh" aria-labelledby="field-mesh-title">
    <h3 id="field-mesh-title">Detail</h3>
    {used && <p>{used}</p>}
    {canRun ? <>
      <div className="field-buttons">
        <div className="segmented" role="group" aria-labelledby="field-mesh-title">{DETAILS.map(([value, label]) =>
          <button key={value} type="button" aria-pressed={detail === value} onClick={() => setChosen(value)}>{label}</button>)}</div>
        <button type="button" className="btn" data-variant="secondary" disabled={detail === inUse} aria-describedby="field-mesh-note"
          onClick={() => { field.calculate({ detail }); setChosen(null) }}>Recalculate</button>
      </div>
      <p id="field-mesh-note" className="muted">{isEarlier && detail === inUse ? askedNote(inUse, areFieldsPending(field.state)) : detailNote(detail, inUse)}</p>
    </> : <p className="muted">Viewers cannot recalculate the fields.</p>}
    {field.projectLimitS !== null && <p id="field-limit">Time limit: {minutesText(field.projectLimitS)} for this project.{canRun && <>{' '}
      <button id="field-limit-change" type="button" className="btn" data-variant="link" onClick={onChangeLimit}>{changeLabel}<span className="sr-only">, time limit</span></button></>}</p>}
  </section>
}
