import { useId, useRef, useState } from 'react'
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

/** A new calculation of the same result has no connections yet; the earlier ones stay, so the list does not vanish under the hand. */
function useKnownConnections(field: FieldView): FieldConnection[] {
  const known = useRef<{ result: string; connections: FieldConnection[] }>(undefined)
  const connections = field.data?.header.connections ?? field.summary?.connections
  const result = field.result?.id ?? ''
  if (connections) known.current = { result, connections }
  return known.current?.result === result ? known.current.connections : []
}

/** With so few the first link can already say what it is for. */
const FEW_CONNECTIONS = 2

export function FieldConnections({ field, canRun }: FieldConnectionsProps) {
  const [isOpen, setIsOpen] = useState(false)
  const [showsFixed, setShowsFixed] = useState(false)
  const connections = useKnownConnections(field)
  if (!connections.length) return null
  const rows = connectionRows(connections, field.options?.placement)
  const ends = sentenceEnds(rows)
  const changeable = rows.filter(row => row.canChange), fixed = rows.filter(row => !row.canChange)
  const canChange = changeable.length > 0
  const openLabel = canRun && canChange && rows.length <= FEW_CONNECTIONS ? 'Change' : 'Show'
  const listed = showsFixed || !canChange ? [...changeable, ...fixed] : changeable
  return <section id="field-connections" className="field-connections" aria-label="Connections">
    <p>
      {ends
        ? <>Current {ends.enters && <End verb="enters" at={ends.enters} />}{ends.enters && ends.leaves && ' and '}{ends.leaves && <End verb="leaves" at={ends.leaves} />}.</>
        : `${connectionSummary(rows)}.`}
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
  const name = connectionName(row)
  const called = name || `${row.kind} on ${row.net}`

  function close() {
    field.setPointed(null)
    setIsChoosing(false)
    change.current?.focus()
  }
  function use(pin: FieldPin | null) {
    field.calculate(placementChange(field.options, row.id, pin))
    close()
  }
  return <li data-field-connection={row.id}>
    <div className="field-connection-row">
      <span>
        <span><strong>{padNames(row)}</strong> {name && `${name}, `}{row.kind} on {row.net}</span>
        <span>{chosenText(row)}</span>
      </span>
      {canRun && row.canChange && <button ref={change} type="button" className="btn" data-variant="secondary" aria-expanded={isChoosing}
        aria-label={`Change ${called}`} onClick={() => isChoosing ? close() : setIsChoosing(true)}>Change</button>}
    </div>
    {isChoosing && <PadChooser row={row} name={called} onPoint={pin => field.setPointed(pin)} onUse={use} onCancel={close} />}
  </li>
}

interface PadChooserProps {
  row: ConnectionRow
  name: string
  onPoint: (pin: FieldPin | null) => void
  onUse: (pin: FieldPin | null) => void
  onCancel: () => void
}

function PadChooser({ row, name, onPoint, onUse, onCancel }: PadChooserProps) {
  const group = useId()
  const isCurrent = (pin: FieldPin) => row.pads.some(pad => pinName(pad) === pinName(pin))
  const [chosen, setChosen] = useState<FieldPin>(() => row.candidates.find(isCurrent) ?? row.candidates[0])
  return <fieldset className="field-connection-chooser" onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); onCancel() } }}>
    <legend>Pad for {name}</legend>
    <div className="field-connection-pads">{row.candidates.map(pin => <label key={pinName(pin)} onPointerEnter={() => onPoint(pin)} onPointerLeave={() => onPoint(null)}>
      <input type="radio" name={group} autoFocus={pin === chosen} checked={pin === chosen} onChange={() => setChosen(pin)} onFocus={() => onPoint(pin)} onBlur={() => onPoint(null)} />
      {placeName(pin, row)}
    </label>)}</div>
    <p>Recalculates the fields. The circuit result stays.</p>
    <div className="field-buttons">
      <button type="button" className="btn" data-variant="secondary" disabled={isCurrent(chosen)} onClick={() => onUse(chosen)}>Use {placeName(chosen, row)}</button>
      {row.chosen === 'override' && <button type="button" className="btn" data-variant="secondary" onClick={() => onUse(null)}>Use the automatic choice</button>}
      <button type="button" className="btn" data-variant="ghost" onClick={onCancel}>Cancel</button>
    </div>
  </fieldset>
}
