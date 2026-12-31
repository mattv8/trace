import { useEffect, useId, useRef, useState } from 'react'
import { boardHintProps, hintForConnection, hintForPin, type BoardHint, type BoardHintStore } from './boardHint'
import type { FieldPin } from './fieldApi'
import type { FieldConnection } from './fieldData'
import {
  chosenText, connectionName, connectionRows, connectionSummary, padNames, pinName, placeName, placementChange, sentenceEnds, shortChosenText,
  type ConnectionRow,
} from './fieldPlacement'
import type { FieldView } from './useFieldView'
import './FieldConnections.css'

export interface FieldConnectionsProps {
  field: FieldView
  canRun: boolean
}

/** With so few the first link can already say what it is for. */
const FEW_CONNECTIONS = 2

export function FieldConnections({ field, canRun }: FieldConnectionsProps) {
  const [isOpen, setIsOpen] = useState(false)
  const [showsFixed, setShowsFixed] = useState(false)
  const { shown } = field
  const connections = shown?.data?.header.connections ?? shown?.summary?.connections
  if (!connections?.length) return null
  // The list has the choices for the calculation that goes on. The sentence is about the fields on display.
  const rows = connectionRows(connections, field.options?.placement)
  const shownRows = connectionRows(connections, shown!.options.placement)
  const ends = sentenceEnds(shownRows)
  const changeable = rows.filter(row => row.canChange), fixed = rows.filter(row => !row.canChange)
  const canChange = changeable.length > 0
  const openLabel = canRun && canChange && rows.length <= FEW_CONNECTIONS ? 'Change' : 'Show'
  const listed = showsFixed || !canChange ? [...changeable, ...fixed] : changeable
  return <section id="field-connections" className="field-connections" aria-label="Connections">
    <p>
      {ends
        ? <>Current {ends.enters && <End verb="enters" at={ends.enters} />}{ends.enters && ends.leaves && ' and '}{ends.leaves && <End verb="leaves" at={ends.leaves} />}.</>
        : `${connectionSummary(shownRows)}.`}
      {(canChange || !ends) && <>{' '}<button type="button" className="btn" data-variant="link" aria-expanded={isOpen} aria-controls="field-connection-list"
        onClick={() => setIsOpen(!isOpen)}>{isOpen ? 'Close' : openLabel}<span className="sr-only"> connections</span></button></>}
    </p>
    {isOpen && <ul id="field-connection-list">{listed.map(row => <Connection key={row.id} row={row} field={field} canRun={canRun} />)}</ul>}
    {isOpen && canChange && fixed.length > 0 && <button type="button" className="btn" data-variant="link" aria-expanded={showsFixed} aria-controls="field-connection-list"
      onClick={() => setShowsFixed(!showsFixed)}>{showsFixed ? 'Hide' : 'Show'} {fixed.length} fixed {fixed.length === 1 ? 'connection' : 'connections'}</button>}
    {isOpen && canChange && !canRun && <p>Viewers cannot change connections.</p>}
  </section>
}

const End = ({ verb, at }: { verb: string; at: FieldConnection }) => <>{verb} at <strong>{padNames(at)}</strong> ({shortChosenText(at)})</>

function Connection({ row, field, canRun }: { row: ConnectionRow; field: FieldView; canRun: boolean }) {
  const [isChoosing, setIsChoosing] = useState(false)
  const change = useRef<HTMLButtonElement>(null)
  const lastHint = useRef<BoardHint | null>(null)
  useEffect(() => () => field.hint.clear(lastHint.current), [field.hint])
  const name = connectionName(row)
  const called = name || `${row.kind} on ${row.net}`
  const focusHint = boardHintProps(field.hint, () => hintForConnection(row), { focusable: true, disabled: isChoosing, trackRef: lastHint })

  function close() {
    field.hint.clear()
    setIsChoosing(false)
    change.current?.focus()
  }
  function use(pin: FieldPin | null) {
    field.calculate(placementChange(field.options, row.id, pin))
    close()
  }
  return <li data-field-connection={row.id} {...boardHintProps(field.hint, () => hintForConnection(row), { disabled: isChoosing, trackRef: lastHint })}>
    <div className="field-connection-row">
      <span>
        <span><strong>{padNames(row)}</strong> {name && `${name}, `}{row.kind} on {row.net}</span>
        <span>{chosenText(row)}</span>
      </span>
      {canRun && row.canChange && <button ref={change} type="button" className="btn" data-variant="secondary" aria-expanded={isChoosing}
        aria-label={`Change ${called}`} onFocus={'onFocus' in focusHint ? focusHint.onFocus : undefined} onBlur={'onBlur' in focusHint ? focusHint.onBlur : undefined}
        onClick={() => {
          if (isChoosing) close()
          else { field.hint.clear(lastHint.current); setIsChoosing(true) }
        }}>Change</button>}
    </div>
    {isChoosing && <PadChooser row={row} name={called} hintStore={field.hint} onUse={use} onCancel={close} />}
  </li>
}

interface PadChooserProps {
  row: ConnectionRow
  name: string
  hintStore: BoardHintStore
  onUse: (pin: FieldPin | null) => void
  onCancel: () => void
}

function PadChooser({ row, name, hintStore, onUse, onCancel }: PadChooserProps) {
  const group = useId()
  const chooserHint = useRef<BoardHint | null>(null)
  useEffect(() => () => hintStore.clear(chooserHint.current), [hintStore])
  const isCurrent = (pin: FieldPin) => row.pads.some(pad => pinName(pad) === pinName(pin))
  const [chosen, setChosen] = useState<FieldPin>(() => row.candidates.find(isCurrent) ?? row.candidates[0])
  const showPin = (pin: FieldPin) => {
    const hint = hintForPin(pin, placeName(pin, row))
    chooserHint.current = hint
    hintStore.set(hint)
  }
  useEffect(() => { showPin(chosen) }, [chosen, hintStore])
  return <fieldset className="field-connection-chooser" data-connection-chooser onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); onCancel() } }}>
    <legend>Pad for {name}</legend>
    <div className="field-connection-pads">{row.candidates.map(pin => {
      const handlers = boardHintProps(hintStore, () => hintForPin(pin, placeName(pin, row)), { focusable: true, trackRef: chooserHint })
      return <label key={pinName(pin)} onPointerEnter={handlers.onPointerEnter} onPointerLeave={handlers.onPointerLeave} onPointerCancel={handlers.onPointerCancel}>
      <input type="radio" name={group} autoFocus={pin === chosen} checked={pin === chosen} onChange={() => { setChosen(pin); showPin(pin) }}
        onFocus={'onFocus' in handlers ? handlers.onFocus : undefined} onBlur={'onBlur' in handlers ? handlers.onBlur : undefined} />
      {placeName(pin, row)}
    </label>})}</div>
    <p>Recalculates the fields. The circuit result stays.</p>
    <div className="field-buttons">
      <button type="button" className="btn" data-variant="secondary" disabled={isCurrent(chosen)} onClick={() => onUse(chosen)}>Use {placeName(chosen, row)}</button>
      {row.chosen === 'override' && <button type="button" className="btn" data-variant="secondary" onClick={() => onUse(null)}>Use the automatic choice</button>}
      <button type="button" className="btn" data-variant="ghost" onClick={onCancel}>Cancel</button>
    </div>
  </fieldset>
}
