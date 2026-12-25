import { useEffect, useId, useMemo } from 'react'
import type { ReactNode } from 'react'
import type { LabDiagnostic } from './lab'
import {
  availableWaves, conflictingSource, describeGenerator, generatorProblems, numberLabel, previewLine, refusalText, sourceNote, sourceText,
  WAVE_LABELS, waveNumbers, withOutput, withTarget,
} from './labGenerator'
import type { Generator, GeneratorBench, GeneratorNumber, GeneratorOutput, GeneratorProblem, GeneratorWave } from './labGenerator'
import './LabGenerator.css'

const PREVIEW_WIDTH = 300
const PREVIEW_HEIGHT = 64
const PREVIEW_MARGIN = 8
const OUTPUTS: [GeneratorOutput, string][] = [['voltage', 'Voltage'], ['current', 'Current']]

type Props = {
  generator: Generator
  bench: GeneratorBench
  refusal?: LabDiagnostic
  onChange: (generator: Generator) => void
}

/** The form scrolls, and its foot would hide the two ways out of a conflict. */
export function showGeneratorConflict() {
  document.getElementById('lab-generator-error')?.scrollIntoView({ block: 'nearest' })
}

function focusSoon(id: string) {
  requestAnimationFrame(() => document.getElementById(id)?.focus())
}

export function LabGenerator({ generator, bench, refusal, onChange }: Props) {
  return <section id="lab-generator" className="lab-generator" aria-labelledby="lab-generator-title">
    <label className="lab-generator-switch">
      <strong id="lab-generator-title">Signal generator</strong>
      <input id="lab-generator-on" type="checkbox" role="switch" checked={generator.on} onChange={event => onChange({ ...generator, on: event.target.checked })} />
    </label>
    <p className="muted">{generator.on ? 'For the next run only. The saved design does not change.' : 'Drive a net with your own signal, this run only.'}</p>
    {generator.on && <GeneratorForm generator={generator} bench={bench} refusal={refusal} onChange={onChange} />}
  </section>
}

function GeneratorForm({ generator, bench, refusal, onChange }: Props) {
  const problems = useMemo(() => generatorProblems(generator, bench), [generator, bench])
  const text = useMemo(() => describeGenerator(generator, bench), [generator, bench])
  const problemsOf = (field: GeneratorProblem['field']) => problems.filter(problem => problem.field === field)
  const waves = availableWaves(bench.analysis)
  const waveOptions = waves.includes(generator.wave) ? waves : [generator.wave, ...waves]
  const number = (key: GeneratorNumber) => <Field key={key} name={key} label={numberLabel(generator, key)} problems={problemsOf(key)}>
    {state => <input type="text" autoComplete="off" value={generator.numbers[key]} placeholder={key === 'gen_period_s' ? 'once' : undefined}
      onChange={event => onChange({ ...generator, numbers: { ...generator.numbers, [key]: event.target.value } })} {...state} />}
  </Field>
  const note = sourceNote(generator, bench)
  return <>
    <div className="lab-generator-fields">
      <Field name="gen_wave" label="Waveform" problems={problemsOf('gen_wave')}>
        {state => <select value={generator.wave} onChange={event => onChange({ ...generator, wave: event.target.value as GeneratorWave })} {...state}>
          {waveOptions.map(wave => <option key={wave} value={wave}>{WAVE_LABELS[wave]}</option>)}
        </select>}
      </Field>
      {waveNumbers(generator.wave, bench.analysis).map(number)}
      {generator.wave === 'points' && <Field name="gen_points" label={`Time and value, one pair per line, in seconds and ${generator.output === 'current' ? 'amperes' : 'volts'}`} problems={problemsOf('gen_points')}>
        {state => <textarea className="field-control" data-multiline rows={4} spellCheck={false} placeholder={'0, 0\n100n, 3.3'} value={generator.points}
          onChange={event => onChange({ ...generator, points: event.target.value })} {...state} />}
      </Field>}
      <div className="lab-generator-field" data-lab-field="gen_output" role="group" aria-labelledby="lab-generator-output">
        <span id="lab-generator-output">Output</span>
        <div className="segmented">{OUTPUTS.map(([output, label]) => <button key={output} id={`lab-generator-${output}`} type="button"
          aria-pressed={generator.output === output} onClick={() => onChange(withOutput(generator, output))}>{label}</button>)}</div>
      </div>
      {generator.output === 'voltage' && number('gen_resistance_ohm')}
      <Field name="gen_net" label="Connect to" problems={problemsOf('gen_net')}>
        {state => <input id="lab-generator-target" type="text" list="lab-generator-targets" autoComplete="off" autoCapitalize="off" spellCheck={false}
          placeholder="Net or pad" value={generator.target} onChange={event => onChange(withTarget(generator, event.target.value))} {...state} />}
      </Field>
      <Field name="gen_return" label="Return" problems={problemsOf('gen_return')}>
        {state => <input type="text" list="lab-generator-returns" autoComplete="off" autoCapitalize="off" spellCheck={false}
          placeholder={bench.ground} value={generator.returnNet} onChange={event => onChange({ ...generator, returnNet: event.target.value, replaces: '' })} {...state} />}
      </Field>
      <TargetOptions targets={bench.targets} />
    </div>
    {bench.analysis === 'ac' && <p className="muted">The bench sets the frequency sweep.</p>}
    <Preview generator={generator} bench={bench} text={text} />
    <p id="lab-generator-text" className="muted">{text ? `${text}${note && '.'}` : 'Correct the values above to see the signal.'}{note && ` ${note}`}
      {generator.replaces && note && <> <button id="lab-generator-keep" type="button" className="btn" data-variant="link"
        onClick={() => { onChange({ ...generator, replaces: '' }); focusSoon('lab-generator-replace') }}>Undo</button></>}</p>
    <Refusal generator={generator} bench={bench} refusal={refusal} onChange={onChange} />
  </>
}

type FieldState = { 'aria-invalid': boolean; 'aria-describedby': string | undefined }

function Field({ name, label, problems, children }: { name: string; label: string; problems: GeneratorProblem[]; children: (state: FieldState) => ReactNode }) {
  const id = useId()
  const state = { 'aria-invalid': problems.some(problem => problem.blocks), 'aria-describedby': problems.length ? id : undefined }
  return <div className="lab-generator-field" data-lab-field={name}>
    <label><span>{label}</span>{children(state)}</label>
    {!!problems.length && <div id={id}>{problems.map(problem => <p key={problem.message} className={problem.blocks ? 'lab-field-error' : 'lab-warning'}>{problem.message}</p>)}</div>}
  </div>
}

function TargetOptions({ targets }: { targets: GeneratorBench['targets'] }) {
  return useMemo(() => <>
    <datalist id="lab-generator-targets">{[...targets].map(([name, { net, ref }]) => <option key={name} value={name}>{ref === undefined ? 'Net' : `Pad on ${net}`}</option>)}</datalist>
    <datalist id="lab-generator-returns">{[...targets].filter(([, { ref }]) => ref === undefined).map(([name]) => <option key={name} value={name} />)}</datalist>
  </>, [targets])
}

function Preview({ generator, bench, text }: { generator: Generator; bench: GeneratorBench; text: string }) {
  const line = useMemo(() => previewLine(generator, bench), [generator, bench])
  const values = line.map(([, value]) => value)
  const low = values.reduce((least, value) => Math.min(least, value), Infinity)
  const high = values.reduce((most, value) => Math.max(most, value), -Infinity)
  const first = line[0]?.[0] ?? 0
  const span = (line[line.length - 1]?.[0] ?? 1) - first
  const inside = PREVIEW_HEIGHT - 2 * PREVIEW_MARGIN
  const y = (value: number) => PREVIEW_MARGIN + inside * (high === low ? 0.5 : (high - value) / (high - low))
  const points = line.map(([time, value]) => `${((time - first) / span * PREVIEW_WIDTH).toFixed(2)},${y(value).toFixed(2)}`).join(' ')
  return <svg id="lab-generator-preview" role="img" aria-label={text || 'No signal yet'} viewBox={`0 0 ${PREVIEW_WIDTH} ${PREVIEW_HEIGHT}`} preserveAspectRatio="none">
    <polyline points={points} />
  </svg>
}

function Refusal({ generator, bench, refusal, onChange }: Props) {
  const refused = refusal?.code === 'GENERATOR_CONFLICT' ? refusal.source : undefined
  const net = bench.targets.get(generator.target.trim())?.net ?? ''
  const unlisted = refused && { id: refused, net, returnNet: '', value: null, resistanceOhm: 0, holdsNet: true, canBeReplaced: true }
  const source = conflictingSource(generator, bench) ?? bench.sources.find(item => item.id === refused) ?? unlisted
  const conflict = source ? source.id : ''
  useEffect(() => { if (conflict) showGeneratorConflict() }, [conflict])
  if (source) {
    return <div id="lab-generator-error" className="banner lab-generator-conflict" data-tone="warning" role="status">
      <p><strong>{source.net} is already driven by the bench source {sourceText(source)}.</strong> Two voltage sources on one net give a meaningless result.</p>
      {!generator.replaces && source.canBeReplaced && <button id="lab-generator-replace" type="button" className="btn" data-variant="secondary"
        onClick={() => { onChange({ ...generator, replaces: source.id }); focusSoon('lab-generator-keep') }}>Replace {source.id} in this run</button>}
      <button id="lab-generator-inject" type="button" className="btn" data-variant="secondary"
        onClick={() => { onChange(withOutput(generator, 'current')); focusSoon('lab-generator-current') }}>Inject current instead</button>
    </div>
  }
  return refusal ? <div id="lab-generator-error" className="banner" data-tone="error" role="alert">{refusalText(refusal)}</div> : null
}
