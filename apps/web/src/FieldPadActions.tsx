import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { ChannelReplace } from './ChannelReplace'
import type { FieldChannel, FieldQuantity } from './fieldApi'
import { ValueHere } from './FieldValueHere'
import type { FieldView } from './useFieldView'
import './FieldPadActions.css'

export interface GeneratorTarget {
  ref: string
  pad: string
  /** Of the result that was shown at the request. */
  bench?: string
  corner?: string
}
/** `x` and `y` are the pad's client pixels. A place beside pads has an empty `ref` and a `spot`. */
export interface PadTarget extends GeneratorTarget {
  net: string
  x: number
  y: number
  /** Where a field can be probed: the place on the board and the height the picture shows, in mm. */
  spot?: [x: number, y: number, heightMm: number]
}

export interface FieldPadActionsProps {
  field: FieldView
  target: PadTarget
  canRun: boolean
  onClose: () => void
  onConnectGenerator: (target: GeneratorTarget) => void
}

const EDGE_PX = 8
const PAD_GAP_PX = 14
const FIELD_KINDS: Partial<Record<FieldQuantity, 'b' | 'e'>> = { 'magnetic-field': 'b', 'electric-stress': 'e' }

/** The trace id of the field at the target, on the two pictures that show one. */
export function fieldProbe({ shown, quantity, sliceMm }: FieldView, { ref, pad, spot }: PadTarget): string | null {
  const data = shown?.data
  const kind = FIELD_KINDS[quantity]
  if (!kind || !data?.[kind === 'b' ? 'magnetic' : 'electric']) return null
  const at = data.header.pads.find(entry => entry.ref === ref && entry.pad === pad)?.at_mm
  const place = spot ?? (at && [...at, sliceMm])
  return place ? `${kind}:${place.map(length => Number(length.toFixed(2))).join(',')}` : null
}

const padTrace = ({ traces }: FieldView, { ref, pad }: PadTarget, kind: 'v' | 'i') => traces.find(trace => trace.id === `${kind}:${ref}.${pad}`)?.id ?? null

export function currentReason({ shown }: FieldView, net: string): string {
  const state = (shown?.data?.header.nets ?? shown?.summary?.nets)?.[net]
  return state?.reason ?? 'the simulation has no value for it.'
}

export function FieldPadActions({ field, target, canRun, onClose, onConnectGenerator }: FieldPadActionsProps) {
  const popover = useRef<HTMLDivElement>(null)
  const [waiting, setWaiting] = useState<string | null>(null)
  const { ref, pad, net, x, y } = target

  useLayoutEffect(() => {
    const element = popover.current!
    element.showPopover()
    const { width, height } = element.getBoundingClientRect()
    const below = y + PAD_GAP_PX
    const top = below + height + EDGE_PX <= window.innerHeight ? below : y - PAD_GAP_PX - height
    element.style.left = `${Math.max(EDGE_PX, Math.min(window.innerWidth - width - EDGE_PX, x - width / 2))}px`
    element.style.top = `${Math.max(EDGE_PX, top)}px`
  }, [x, y])
  useLayoutEffect(() => { popover.current!.querySelector<HTMLElement>('button:not(:disabled)')?.focus() }, [target, waiting])

  function probe(trace: string) {
    if (field.probe(trace) === 'added') onClose()
    else setWaiting(trace)
  }
  return <div ref={popover} id="field-pad-actions" className="popover" popover="auto" role="dialog" aria-label={ref ? `Pad ${ref}.${pad}` : 'Place on the board'}
    onToggle={event => { if (event.newState === 'closed') onClose() }}>
    <h3>{ref ? `${ref} pad ${pad}${net && `, ${net}`}` : target.spot ? `${target.spot.slice(0, 2).map(length => length.toFixed(1)).join(', ')}\u00a0mm` : 'This place'}</h3>
    <ValueHere field={field} trace={ref ? padTrace(field, target, 'v') : fieldProbe(field, target)} heightMm={ref ? null : target.spot?.[2] ?? null} />
    {waiting
      ? <ChannelReplace channels={field.channels} onChoose={number => { field.replaceChannel(number, waiting); onClose() }} />
      : <Actions field={field} target={target} canRun={canRun} onProbe={probe} onConnect={() => { onClose(); onConnectGenerator({ ref, pad, bench: field.result?.bench ?? undefined, corner: field.result?.corner }) }} />}
  </div>
}

function Actions({ field, target, canRun, onProbe, onConnect }: {
  field: FieldView; target: PadTarget; canRun: boolean; onProbe: (trace: string) => void; onConnect: () => void
}) {
  const { ref, net } = target
  const spot = fieldProbe(field, target)
  const [voltage, current] = [padTrace(field, target, 'v'), padTrace(field, target, 'i')]
  const { channels } = field
  return <>
    {ref && field.tracesState === 'loading' && <p>Loading the pads…</p>}
    {ref && field.tracesState === 'failed' && <p>Could not load the pads. <button type="button" className="btn" data-variant="link" onClick={field.retryTraces}>Try again</button></p>}
    {ref && field.tracesState === 'ready' && <>
      <Action trace={voltage} channels={channels} onProbe={onProbe} reason="This pad's voltage is not known.">Probe voltage</Action>
      <Action trace={current} channels={channels} onProbe={onProbe} reason={`This pad's current is not known: ${currentReason(field, net)}`}>Probe current</Action>
    </>}
    {spot && <Action trace={spot} channels={channels} onProbe={onProbe} reason="">Probe field here</Action>}
    {ref && <>
      <button type="button" className="btn" data-variant="ghost" disabled={!canRun} aria-describedby={canRun ? undefined : 'field-pad-viewer'} onClick={onConnect}>Connect generator</button>
      {!canRun && <p id="field-pad-viewer">Viewers cannot run simulations.</p>}
    </>}
  </>
}

function Action({ trace, channels, reason, onProbe, children }: { trace: string | null; channels: FieldChannel[]; reason: string; onProbe: (trace: string) => void; children: ReactNode }) {
  const id = `field-pad-reason-${String(children).toLowerCase().replaceAll(' ', '-')}`
  const shownOn = channels.find(channel => channel.trace === trace && channel.shown)
  const hindrance = shownOn ? `On channel ${shownOn.number}.` : trace ? '' : reason
  return <>
    <button type="button" className="btn" data-variant="ghost" disabled={!!hindrance} aria-describedby={hindrance ? id : undefined} onClick={() => trace && onProbe(trace)}>{children}</button>
    {hindrance && <p id={id}>{hindrance}</p>}
  </>
}
