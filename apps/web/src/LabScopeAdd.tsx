import { useEffect, useRef, useState, type FormEvent } from 'react'
import { boardHintProps, type BoardHint, type BoardHintStore } from './boardHint'
import type { FieldChannel } from './fieldApi'
import type { FieldData } from './fieldData'
import { fieldHeights, heightName } from './fieldPicture'
import { ChannelReplace } from './ChannelReplace'
import { differenceOf, freeNumber, setChannel, type ChannelNumber, type ScopeSetup } from './labChannels'
import { NumberField, type TraceHintFn } from './LabScopeChannels.tsx'
import { channelFor, type FieldView } from './useFieldView'

/** The part of the field view that adds pads and points of the board to the offers. */
export type PadSource = Pick<FieldView, 'tracesState' | 'tracesReason' | 'traces' | 'retryTraces' | 'shown' | 'trace'>
type Props = {
  setup: ScopeSetup
  /** What may become a channel, as channels with this number. */
  offersFor: (number: ChannelNumber) => FieldChannel[]
  pads: PadSource | null
  onSetup: (setup: ScopeSetup) => void
  hintStore?: BoardHintStore | null
  hintOf?: TraceHintFn
}

export function AddChannel({ setup, offersFor, pads, onSetup, hintStore, hintOf }: Props) {
  const trackRef = useRef<BoardHint | null>(null)
  useEffect(() => () => hintStore?.clear(trackRef.current), [hintStore])
  const popover = useRef<HTMLDivElement>(null)
  const searchField = useRef<HTMLInputElement>(null)
  const [search, setSearch] = useState('')
  const [waiting, setWaiting] = useState<FieldChannel | null>(null)
  const number = freeNumber(setup.channels)
  const isUsed = (trace: string) => setup.channels.some(channel => channel.trace === trace)
  // With four channels in use the number is still open, and a difference must not take the place of one of its own two.
  const offers = offersFor(number ?? 1).filter(offer => (number || !differenceOf(offer.trace)) && !isUsed(offer.trace) && `${offer.label} ${offer.unit}`.toLowerCase().includes(search.trim().toLowerCase()))
  function put(channel: FieldChannel) {
    onSetup(setChannel(setup, channel))
    popover.current?.hidePopover()
  }
  const choose = (channel: FieldChannel) => number ? put({ ...channel, number }) : setWaiting(channel)
  return <div ref={popover} id="lab-channel-list" popover="auto" role="dialog" aria-label="Add channel" className="popover lab-scope-popover"
    onToggle={event => {
      if (event.newState === 'closed') { setSearch(''); setWaiting(null); hintStore?.clear(trackRef.current) }
      // On touch the keyboard would cover the list.
      else if (window.matchMedia('(pointer: fine)').matches) searchField.current?.focus()
    }}>
    {waiting ? <>
      <ChannelReplace channels={setup.channels} onChoose={item => put({ ...waiting, number: item })} />
    </> : <>
      {pads && <PadState pads={pads} />}
      <label className="field-label">Find a signal<input ref={searchField} className="field-control" type="search" value={search} onChange={event => setSearch(event.target.value)} /></label>
      {offers.length ? <ul id="lab-scope-signal-list" className="lab-scope-list">{offers.map(offer => <li key={offer.trace}>
        <button type="button" className="list-row" data-scope-signal={offer.trace} {...boardHintProps(hintStore, () => hintOf?.(offer.trace) ?? null, { focusable: true, trackRef })} onClick={() => choose(offer)}><span>{offer.label}</span><span className="muted">{offer.unit}</span></button>
      </li>)}</ul> : <p className="muted">{search ? 'No signal with this name.' : 'Every signal of this run has a channel.'}</p>}
      {pads?.shown?.data && <PointForm data={pads.shown.data} trace={pads.trace} onAdd={trace => { if (!isUsed(trace)) choose(channelFor(1, trace, [], [])) }} />}
    </>}
  </div>
}

function PadState({ pads }: { pads: PadSource }) {
  if (pads.tracesState === 'loading') return <p className="muted">Loading the pads…</p>
  if (pads.tracesState === 'failed') return <p>Could not load the pads. <button type="button" className="btn" data-variant="link" onClick={pads.retryTraces}>Try again</button></p>
  if (pads.tracesReason) return <p>{pads.tracesReason}</p>
  return pads.traces.length ? null : <p className="muted">No pad data for this result.</p>
}

const POINT_FIELDS = [['b', 'magnetic-field', 'Magnetic field (B)'], ['e', 'electric-stress', 'Electric field (E)']] as const

/** B or E at a place on the board, for people who do not click on the picture. */
function PointForm({ data, trace, onAdd }: { data: FieldData; trace: FieldView['trace']; onAdd: (trace: string) => void }) {
  const kinds = POINT_FIELDS.map(([kind, quantity, name]) => ({ kind, name, heights: fieldHeights(data, quantity) })).filter(item => item.heights.length)
  const [chosen, setChosen] = useState<string>('b')
  const [height, setHeight] = useState<number | null>(null)
  const [place, setPlace] = useState<{ x: number | null; y: number | null }>({ x: null, y: null })
  const [problem, setProblem] = useState('')
  const kind = kinds.find(item => item.kind === chosen) ?? kinds[0]
  if (!kind) return null
  const shownHeight = height !== null && kind.heights.includes(height) ? height : kind.heights.find(item => item >= 0) ?? kind.heights[0]
  function add(event: FormEvent) {
    event.preventDefault()
    const id = `${kind.kind}:${[place.x, place.y, shownHeight].join(',')}`
    trace(id).then(() => onAdd(id), () => setProblem('The fields have no value at this place.'))
  }
  return <form id="lab-scope-point-form" className="lab-scope-point" onSubmit={add} onChange={() => setProblem('')}>
    <strong>Field at a place on the board</strong>
    <label className="field-label">Field<select className="field-control" value={kind.kind} onChange={event => setChosen(event.target.value)}>
      {kinds.map(item => <option key={item.kind} value={item.kind}>{item.name}</option>)}</select></label>
    <label className="field-label">Height<select className="field-control" value={shownHeight} onChange={event => setHeight(Number(event.target.value))}>
      {kind.heights.map(item => <option key={item} value={item}>{heightName(item)}</option>)}</select></label>
    <NumberField label="x (mm)" unit="" value={place.x} onChange={x => setPlace({ ...place, x })} onClear={() => setPlace({ ...place, x: null })} />
    <NumberField label="y (mm)" unit="" value={place.y} onChange={y => setPlace({ ...place, y })} onClear={() => setPlace({ ...place, y: null })} />
    {problem && <p role="alert" className="lab-field-error">{problem}</p>}
    <button type="submit" className="btn" data-variant="secondary" disabled={place.x === null || place.y === null}>Add this place</button>
  </form>
}
