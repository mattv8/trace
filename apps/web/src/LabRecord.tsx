import { useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { readChipSeconds, recordNote } from './labRecord'
import { useRefusalInView } from './useRefusalInView'
import './LabRecord.css'

type Props = {
  mcuRef: string
  namesDevice?: boolean
  /** What stands in the input. The page keeps it. */
  text: string
  onText(text: string): void
  /** Null without a choice: the server records only the time in `text`. */
  longestNs: number | null
  /** The power bar says why. */
  isBlocked: boolean
  isBusy: boolean
  isOn: boolean
  places: number | null
  /** Why the server did not start it, or that this is not known yet. */
  refusal: string
  onRecord(endNs: number): void
}

export function LabRecord({ mcuRef, text, onText, longestNs: longestChoiceNs, isBlocked, isBusy, isOn, places, refusal, onRecord, namesDevice = true }: Props) {
  const longestNs = longestChoiceNs ?? Infinity
  const input = useRef<HTMLInputElement>(null)
  const [problem, setProblem] = useState('')
  const [notedNs, setNotedNs] = useState(() => readChipSeconds(text, longestNs).ns ?? 0)
  const inputId = `lab-record-seconds-${mcuRef}`
  const noteId = `lab-record-note-${mcuRef}`
  const wrong = problem || refusal
  const reason = useRefusalInView(wrong, mcuRef)
  const hasNote = !!wrong || !isBlocked

  function edit(next: string) {
    onText(next)
    setProblem('')
    // The sentence keeps the last number that made sense while another one is typed.
    const { ns } = readChipSeconds(next, longestNs)
    if (ns !== undefined) setNotedNs(ns)
  }
  function record(event: FormEvent) {
    event.preventDefault()
    if (isBlocked || isBusy) return
    const current = input.current?.value ?? text
    if (current !== text) edit(current)
    const time = readChipSeconds(current, longestNs)
    if (time.problem === undefined) return onRecord(time.ns)
    setProblem(time.problem)
    input.current?.focus()
    // At a second press the same reason is there already.
    reason.current?.scrollIntoView({ block: 'nearest' })
  }

  return <form className="toolbar lab-record" data-record-for={mcuRef} noValidate onSubmit={record}>
    <button type="submit" className="btn" data-variant="secondary" data-record-button aria-disabled={isBlocked || isBusy} aria-describedby={hasNote ? noteId : undefined}>Record</button>
    {longestChoiceNs !== null && <span className="lab-record-field"><label htmlFor={inputId}>Chip time</label>
      <input ref={input} id={inputId} className="num lab-record-seconds" inputMode="decimal" autoComplete="off" value={text} aria-invalid={!!problem || undefined}
        aria-describedby={hasNote ? noteId : undefined} onChange={event => edit(event.target.value)} /> s</span>}
    {namesDevice && <span className="mono lab-power-ref">{mcuRef}</span>}
    {wrong ? <p key="problem" ref={reason} id={noteId} role="alert" className="lab-field-error">{wrong}</p>
      : !isBlocked && <p key="note" id={noteId} className="muted">{recordNote(notedNs, { isOn, places })}</p>}
  </form>
}
