import { Fragment, useState, type ReactNode } from 'react'
import type { FieldMeshState, FieldOptions, FieldQualityKey, FieldQualityState, FieldRecoveryOption, FieldStackOption, FieldSummary } from './fieldApi'
import { Icon } from './EditorShell'
import { layerNames, stackFromDraft, stackGaps, stackToDraft, typicalStack, type StackDraft } from './fieldStack'
import { endedAtLimit, limitedText, threeDigits } from './fieldTexts'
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

/** The fold of Lab's Places panel. The inspector shows the body under its own section title. */
export function FieldValidity(props: Props & LimitProps) {
  if (!props.field.shown?.summary) return null
  return <details className="field-fold" data-field-validity-fold>
    <summary>Validity and stack <Icon name="Chevron" /></summary>
    <FieldValidityBody {...props} />
  </details>
}

/** The folded line of the section: what is missing or cut short, then the stack, which is normal to assume. */
export function validityValue(summary: FieldSummary): ReactNode {
  const missing = Object.values(summary.nets).filter(net => net.state === 'missing').length
  const limit = endedAtLimit(summary)
  const problems = [
    missing > 0 && `${missing} ${missing === 1 ? 'net' : 'nets'} without a value`,
    limit && limitProblem(limit),
    summary.limits?.availability?.electric_field?.state === 'omitted' && 'electric stress omitted',
  ].filter((problem): problem is string => typeof problem === 'string')
  return <span className="field-validity-value">{[...problems, summary.stack?.assumed ? 'Stack assumed' : 'Stack declared'].join(', ')}</span>
}

/** Where memory ended the refinement, the accuracy says so, and an unknown accuracy is never shown as a number. */
function limitProblem({ errorPct, limitedBy }: { errorPct: number | null; limitedBy: 'time' | 'memory' }): string {
  if (limitedBy === 'time') return limitedText(errorPct)
  return errorPct === null ? 'Accuracy unknown (memory)' : `Up to ${threeDigits(errorPct)}\u00a0% error (memory)`
}

const QUALITY_KEYS: [FieldQualityKey, string][] = [
  ['voltage_drop', 'Voltage drop'], ['current_density', 'Current density'], ['return_path', 'Return path'],
  ['magnetic_field', 'Magnetic field'], ['electric_field', 'Electric stress'],
]
const QUALITY_WORDS: Record<FieldQualityState, string> = { full: 'Full', reduced: 'Reduced', omitted: 'Omitted', scoped: 'Scoped' }

/** Whether memory ended the refinement or a quantity is less than a healthy full run gives: only then is the availability worth a section. */
export function hasLessAvailable(summary: FieldSummary): boolean {
  const availability = summary.limits?.availability
  const isLess = QUALITY_KEYS.some(([key]) => availability?.[key] && availability[key].state !== 'full')
  return isLess || summary.limits?.mesh?.limited_by === 'memory'
}

/** The accuracy in words: the error it reached, or the error it may have, or that it is unknown. */
function meshWords(convergence: FieldMeshState, errorPct: unknown): string {
  if (convergence === 'unknown' || typeof errorPct !== 'number') return 'Unknown'
  return convergence === 'converged' ? `Reached ${threeDigits(errorPct)}\u00a0%` : `Up to ${threeDigits(errorPct)}\u00a0% error`
}

/** The quantities that are less than full, with the server's note; the full ones and the accuracy in one row each. */
function Availability({ summary }: { summary: FieldSummary }) {
  const availability = summary.limits?.availability
  const errorPct = summary.limits?.mesh?.error_pct
  const convergence = availability?.mesh_convergence?.state ?? (errorPct == null ? 'unknown' : 'bounded')
  const quantities = QUALITY_KEYS.flatMap(([key, name]) => availability?.[key] ? [{ name, quality: availability[key] }] : [])
  const less = quantities.filter(({ quality }) => quality.state !== 'full')
  const fullCount = quantities.length - less.length
  return <section id="field-availability" aria-labelledby="field-availability-title">
    <h3 id="field-availability-title">Availability</h3>
    <dl className="kv">
      {less.map(({ name, quality }) => <Fragment key={name}>
        <dt>{name}</dt>
        <dd data-field-quality={quality.state}>{quality.note ?? `${QUALITY_WORDS[quality.state]}${quality.reason ? `, ${quality.reason}` : ''}`}</dd>
      </Fragment>)}
      <dt>Mesh</dt>
      <dd data-mesh-error={convergence}>{meshWords(convergence, errorPct)}</dd>
      {fullCount > 0 && <>
        <dt>Other quantities</dt>
        <dd data-field-quality="full">Calculated</dd>
      </>}
    </dl>
  </section>
}

export function FieldValidityBody({ field, canRun, ...limit }: Props & LimitProps) {
  const summary = field.shown?.summary
  if (!summary) return null
  const { highest_hz: highest, reproduction_error_pct: error, notes, mesh } = summary.limits
  const rest = otherNotes(notes)
  const without = Object.entries(summary.nets).filter(([, net]) => net.state === 'missing')
  return <div className="field-validity">
    <p>Not release evidence. No radiation and no antenna effects.</p>
    {isNumber(highest) && <p>Valid up to {formatSi(threeDigits(highest), 'Hz')} on this board.</p>}
    {isNumber(error) && <p>The fields repeat the circuit simulation within {Number(error.toPrecision(2))}{'\u00a0'}%. A real board can differ more: models, layer stack and temperature are not measured.</p>}
    <p>Electric stress ranks copper on the same layer only. The insulation between layers is not ranked.</p>
    {rest.length > 0 && <ul aria-label="Notes">{rest.map(note => <li key={note}>{note}</li>)}</ul>}
    {without.length > 0 && <section data-field-missing>
      <h3>Nets without a value</h3>
      <ul>{without.map(([net, { reason }]) => <li key={net}><span className="mono">{net}</span>{reason && `: ${reason}`}</li>)}</ul>
    </section>}
    {hasLessAvailable(summary) && <Availability summary={summary} />}
    <Stack stack={summary.stack} field={field} canRun={canRun} />
    <Mesh used={meshText(mesh ?? {})} options={summary.limits.recovery_options ?? []} field={field} canRun={canRun} {...limit} />
  </div>
}

const isStack = (asked: FieldStackOption | Record<string, never>): asked is FieldStackOption => 'layers' in asked
const isOwnStack = (options: FieldOptions | null) => !!Object.keys(options?.stack ?? {}).length

/** The stack to change: the one asked for last, and that of the shown fields where the calculation chooses. */
export function stackAsked(shown: FieldSummary['stack'], options: FieldOptions | null): FieldSummary['stack'] {
  const asked = options?.stack
  return asked && isStack(asked) ? { ...asked, assumed: false } : shown
}

function isAnotherAsked({ state, shown, options }: FieldView): boolean {
  return areFieldsPending(state) && JSON.stringify(shown?.options.stack ?? {}) !== JSON.stringify(options?.stack ?? {})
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
    <table className="data-table num" data-field-stack-table>
      <thead><tr><th scope="col">Layer</th><th scope="col">Copper</th><th scope="col">To the next</th></tr></thead>
      <tbody>{layerNames(stack).map((name, index) => <tr key={name}>
        <td className="mono">{name}</td>
        <td>{threeDigits(stack.layers[name][1] * 1000)}{'\u00a0'}µm</td>
        <td>{gaps[index] === undefined ? '' : `${Number(gaps[index].toFixed(3))}\u00a0mm${stack.permittivity ? `, εr\u00a0${stack.permittivity[index]}` : ''}`}</td>
      </tr>)}</tbody>
    </table>
    {isAnotherAsked(field) && <p className="muted">The fields are being calculated with {isOwnStack(field.options) ? 'another' : 'the automatic'} stack.</p>}
    {!canRun ? <p className="muted">Viewers cannot change the stack.</p>
      : isChanging ? <StackForm stack={stackAsked(stack, field.options)} isOwn={isOwnStack(field.options)} onUse={send} onCancel={() => setIsChanging(false)} />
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
  return <form className="field-stack-form" data-field-stack-form onSubmit={event => { event.preventDefault(); if (chosen) onUse(chosen) }}>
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

const nameOf = (detail: Detail) => detail === 'fine' ? 'Fine' : 'Standard'

export function detailNote(detail: Detail, inUse: Detail): string {
  if (detail === inUse) return `These fields already use ${nameOf(inUse)}.`
  return detail === 'fine' ? 'Fine uses a finer mesh and takes longer, within the time limit.' : 'Standard uses a coarser mesh and is usually quicker.'
}

/** One compact row to check convergence in another scope, with what it needs. The fit is the server's word. */
function Refine({ options, field, canRun }: Props & { options: FieldRecoveryOption[] }) {
  const [position, setPosition] = useState(0)
  const selected = options[Math.min(position, options.length - 1)]
  const notes = [
    `About ${Math.ceil(selected.estimated_mib)} of ${Math.floor(selected.budget_mib)}\u00a0MiB, about ${Math.ceil(selected.estimated_s)}\u00a0s.`,
    !selected.fits_memory && 'Does not fit in memory budget.',
    !canRun && 'Viewers cannot refine the fields.',
  ].filter(Boolean)
  return <div id="field-refine" className="field-refine">
    <div className="field-buttons">
      <select className="field-control" aria-label="Scope for convergence check" value={position} onChange={event => setPosition(Number(event.target.value))}>
        {options.map((option, index) => <option key={option.id} value={index}>{option.label}</option>)}
      </select>
      <button type="button" className="btn" data-variant="secondary" data-field-action="refine" disabled={!selected.fits_memory || !canRun} aria-describedby="field-refine-estimate"
        onClick={() => field.calculate(selected.options)}>Check convergence</button>
    </div>
    <p id="field-refine-estimate" className="muted" data-refine-fit={selected.fits_memory ? 'fits' : 'too-large'}>{notes.join(' ')}</p>
  </div>
}

function Mesh({ used, options, field, canRun, changeLabel, onChangeLimit }: Props & LimitProps & { used: string; options: FieldRecoveryOption[] }) {
  const inUse = field.options?.detail ?? 'standard'
  const isPending = areFieldsPending(field.state)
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
      <p id="field-mesh-note" className="muted">{isPending && detail === inUse ? `Calculating with ${nameOf(inUse)}.` : detailNote(detail, inUse)}</p>
    </> : <p className="muted">Viewers cannot recalculate the fields.</p>}
    {options.length > 0 && <Refine options={options} field={field} canRun={canRun} />}
    {field.projectLimitS !== null && <p id="field-limit">Time limit: {minutesText(field.projectLimitS)} for this project.{canRun && <>{' '}
      <button id="field-limit-change" type="button" className="btn" data-variant="link" onClick={onChangeLimit}>{changeLabel}<span className="sr-only">, time limit</span></button></>}</p>}
  </section>
}
