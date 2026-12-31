import { useEffect, useId, useRef, useState } from 'react'
import { boardHintProps, hintForPlace, type BoardHint } from './boardHint'
import type { FieldPlace } from './fieldData'
import { placeQuantity, placeValue } from './fieldTexts'
import type { FieldView } from './useFieldView'
import './FieldPlaces.css'

export interface FieldPlacesProps {
  field: FieldView
  selectedNet: string
  onNet: (net: string) => void
  /** Leaves out the heading where the surrounding section already has its title. */
  withHeading?: boolean
}

const FIRST_ROWS = 5

export function FieldPlaces({ field, selectedNet, onNet, withHeading = true }: FieldPlacesProps) {
  const heading = useId()
  const [showsAll, setShowsAll] = useState(false)
  const lastHint = useRef<BoardHint | null>(null)
  useEffect(() => () => field.hint.clear(lastHint.current), [field.hint])
  const header = field.shown?.data?.header ?? field.shown?.summary
  const hintHeader = header && { impedance: header.impedance, pads: 'pads' in header ? header.pads : [] }
  const places = field.shown?.data?.header.places ?? field.shown?.summary?.places
  if (!places) return null
  const nets = field.shown?.data?.header.nets ?? field.shown?.summary?.nets ?? {}
  const isApproximate = (net: string) => nets[net]?.state === 'approximate'
  const rows = places.filter((place, index) => showsAll || index < FIRST_ROWS || place.id === field.place)

  function choose(place: FieldPlace, row: HTMLElement) {
    field.setQuantity(placeQuantity(place.kind))
    if (place.at !== null) field.setPeak(false)
    field.setPlace(place.id)
    if (place.net === selectedNet) return
    onNet(place.net)
    // Inspect scrolls to the net it now shows; the list the person is working in stays in view.
    requestAnimationFrame(() => row.scrollIntoView({ block: 'nearest' }))
  }

  return <section className="field-places" data-field-places-section aria-labelledby={withHeading ? heading : undefined}>
    {withHeading && <h3 id={heading}>Places</h3>}
    {!places.length && <p className="muted">No places to show.</p>}
    <ol id="field-places">{rows.map(place => <li key={place.id}>
      <button type="button" className="list-row field-place" data-field-place={place.id} aria-label={place.text} aria-current={field.place === place.id || undefined} onClick={event => choose(place, event.currentTarget)}
        {...boardHintProps(field.hint, () => hintForPlace(place, hintHeader), { focusable: true, trackRef: lastHint })}>
        <span>
          <span><strong>{place.title}</strong>{isApproximate(place.net) && <span className="badge" data-variant="tag" data-status="neutral">Approximate</span>}</span>
          {place.detail && <span className="muted">{place.detail}</span>}
        </span>
        <span className="num">{placeValue(place)}</span>
      </button>
    </li>)}</ol>
    {places.length > FIRST_ROWS && (showsAll || rows.length < places.length) && <button type="button" className="btn" data-variant="link" aria-expanded={showsAll} aria-controls="field-places"
      onClick={() => setShowsAll(!showsAll)}>{showsAll ? 'Show fewer' : `Show ${places.length - rows.length} more`}</button>}
    {isApproximate(selectedNet) && <p className="muted" data-field-approximate={selectedNet}>
      <span className="mono">{selectedNet}</span> is approximate.{nets[selectedNet].reason && ` ${nets[selectedNet].reason}`}</p>}
  </section>
}
