import { useEffect, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { isLimitChanged } from './labOpenRuns'
import { limitMinutes, minutesText, parseMinutes } from './openRunTexts'

const FORM_ID = 'lab-limit-form'

/** Stands beside the form of Run bench, which has the input inside it, so that Enter saves and starts nothing. Once in the part of Lab that is open. */
export const LabLimitForm = () => <form id={FORM_ID} noValidate hidden />

type Props = {
  /** Null until it is known. */
  limitS: number | null
  canChange: boolean
  isChanging: boolean
  onChanging: (isChanging: boolean) => void
  /** False if it could not be saved. */
  onSave: (seconds: number) => Promise<boolean>
}

type SharedLimit = {
  /** What the runs and the fields know of the one limit of the project. Null until it is known there. */
  ofRuns: number | null
  ofFields: number | null
  tellRuns: (seconds: number) => void
  tellFields: (seconds: number) => void
}

/**
 * Passes a new limit on to where it is not known yet. If both sides hear of another one at once, that of the runs counts, because
 * they are asked for again and again. Passed on both ways, the two would trade places for ever.
 */
export function useSharedLimit({ ofRuns, ofFields, tellRuns, tellFields }: SharedLimit) {
  const passedOn = useRef<number | null>(null)
  useEffect(() => {
    const isNewOfRuns = ofRuns !== passedOn.current
    passedOn.current = ofRuns
    if (ofRuns !== null && isNewOfRuns) tellFields(ofRuns)
    else if (ofFields !== null) tellRuns(ofFields)
  }, [ofRuns, ofFields])
}

/** The time limit of the project, below Run bench and above the runs of the chip. */
export function LabLimit({ limitS, canChange, isChanging, onChanging, onSave }: Props) {
  const changeButton = useRef<HTMLButtonElement>(null)
  const wasChanging = useRef(false)
  const showsForm = isChanging && canChange && limitS !== null
  useEffect(() => {
    if (wasChanging.current && !showsForm) changeButton.current?.focus({ preventScroll: true })
    wasChanging.current = showsForm
  }, [showsForm])
  if (showsForm) return <LimitInput limitS={limitS} onClose={() => onChanging(false)} onSave={onSave} />
  return <p id="lab-limit" className="lab-limit">
    {limitS !== null && <span>Time limit: {minutesText(limitS)}</span>}
    {limitS !== null && canChange && <button ref={changeButton} id="lab-limit-change" type="button" className="btn" data-variant="link" aria-label="Change the time limit" onClick={() => onChanging(true)}>Change</button>}
  </p>
}

function LimitInput({ limitS, onClose, onSave }: { limitS: number; onClose: () => void; onSave: Props['onSave'] }) {
  const [openedS] = useState(limitS)
  const [text, setText] = useState(() => String(limitMinutes(openedS)))
  const [isWrong, setIsWrong] = useState(false)
  const [isSaving, setIsSaving] = useState(false)
  const form = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => { form.current?.scrollIntoView({ block: 'nearest' }); input.current?.focus({ preventScroll: true }); input.current?.select() }, [])

  async function save() {
    if (isSaving) return
    const seconds = parseMinutes(text)
    if (seconds === null) {
      setIsWrong(true)
      input.current?.focus()
      return
    }
    if (!isLimitChanged({ text, openedS, presentS: limitS })) return onClose()
    setIsSaving(true)
    if (await onSave(seconds)) onClose()
    else setIsSaving(false)
  }
  const latestSave = useRef(save)
  latestSave.current = save
  useEffect(() => {
    const saved = input.current?.form
    const submit = (event: SubmitEvent) => { event.preventDefault(); void latestSave.current() }
    saved?.addEventListener('submit', submit)
    return () => saved?.removeEventListener('submit', submit)
  }, [])
  function cancelOnEscape(event: KeyboardEvent) {
    if (event.key !== 'Escape') return
    event.stopPropagation()
    onClose()
  }
  return <div ref={form} id="lab-limit" className="lab-limit-fields" onKeyDown={cancelOnEscape}>
    <label className="field-label" htmlFor="lab-limit-minutes">Time limit in minutes</label>
    <span className="lab-limit-row">
      <input ref={input} id="lab-limit-minutes" className="num" form={FORM_ID} inputMode="decimal" autoComplete="off" value={text}
        aria-invalid={isWrong || undefined} aria-describedby={isWrong ? 'lab-limit-error' : 'lab-limit-note'} onChange={event => { setText(event.target.value); setIsWrong(false) }} />
      <button id="lab-limit-save" type="submit" form={FORM_ID} className="btn" data-variant="secondary" aria-disabled={isSaving || undefined}>Save</button>
      <button id="lab-limit-cancel" type="button" className="btn" data-variant="ghost" onClick={onClose}>Cancel</button>
    </span>
    {isWrong
      ? <p id="lab-limit-error" role="alert" className="lab-field-error">Enter a number of minutes, at least 0.2.</p>
      : <p id="lab-limit-note" className="muted">For each simulation, field calculation and firmware run in this project. What runs now gets more time at once, never less. Qualification runs keep their own 2 minutes.</p>}
  </div>
}
