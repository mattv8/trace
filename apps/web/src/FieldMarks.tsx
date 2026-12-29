import { memo, useMemo, useSyncExternalStore } from 'react'
import { toScreen, type BoardView } from './boardView'
import type { FieldPicture, FlowTrack } from './fieldPicture'
import { channelFlags, connectionMarks, impedanceLabels, padRings, placeRingRadius, ringedPads } from './boardMarks'
import { clampEdgePin, connectorGeometry, hintActiveChannels, hintPadKeys, hintTrackHalfWidthPx, isLayerFarSide, isPadFarSide, netHintSegments, padLookup, sideSuffix, HINT_COLLAPSE_GAP_PX, HINT_SEGMENT_TICK_PX, HINT_TARGET_DOT_PX, HINT_TARGET_RADIUS_PX, type BoardHint, type ChannelNumber, type HintEnd } from './boardHint'
import type { FieldView } from './useFieldView'
import type { FieldData, Point } from './fieldData'

const GAP_RING_PX = 7

function Label({ at: [x, y], text }: { at: Point; text: string }) {
  const width = text.length * 7 + 10
  return <g className="field-label" transform={`translate(${x} ${y})`}><rect x={-width / 2} y={-9} width={width} height={18} /><text>{text}</text></g>
}

export interface FieldMarksProps {
  field: FieldView
  /** Null until the colours can be drawn: probes and connections show before. */
  picture: FieldPicture | null
  view: BoardView
  /** Copper layers with a result. */
  layers: string[]
  tracks?: FlowTrack[]
  /** The part and the net that the person chose, and the pad under the pointer. */
  selected: string
  chosenNet: string
  hovered: string | null
}

/** Rings, flags, triangles and values in the size of the screen, whatever the zoom. */
export const FieldMarks = memo(function FieldMarks({ field, picture, view, layers, tracks = [], selected, chosenNet, hovered }: FieldMarksProps) {
  const { channels, display, place } = field
  const hint = useSyncExternalStore(field.hint.subscribe, field.hint.get, field.hint.get)
  const hintPins = useMemo(() => hintPadKeys(hint), [hint])
  const activeChannels = hintActiveChannels(hint)
  const hasHint = hint !== null
  const data = field.shown?.data ?? null
  const pads = data?.header.pads, connections = data?.header.connections
  const middle = view.width / 2
  const ringed = useMemo(() => data && ringedPads(data.header, { channels, place, part: selected, net: chosenNet, pointed: hovered ? [...hintPins, hovered] : hintPins }),
    [data, channels, place, selected, chosenNet, hintPins, hovered])
  const rings = useMemo(() => pads && ringed ? padRings(pads, ringed, view) : [], [pads, ringed, view])
  if (!pads || !connections) return null
  const selectedPlaceAt = data?.header.places.find(item => item.id === place)?.at_mm ?? null
  const gaps = picture?.gaps ?? []
  const at = (point: Point) => toScreen(view, point)
  return <svg className="field-marks" aria-hidden="true">
    {display.probes && <g className={hasHint ? 'field-marks-dimmed' : undefined}>{rings.map(ring => <circle key={ring.key} className="field-pad-ring" data-field-pad={ring.key} cx={ring.at[0]} cy={ring.at[1]} r={ring.radius} />)}</g>}
    {display.probes && connectionMarks(connections, pads, view, middle).map(mark => <g key={mark.id} data-field-connection={mark.id}>
      <g className={hasHint && !(hint?.kind === 'pads' && hint.connectionId === mark.id) ? 'field-marks-dimmed' : undefined}>
        <path className="field-connection-mark" data-hint-active={hint?.kind === 'pads' && hint.connectionId === mark.id ? 'true' : undefined} d={mark.path} />
        {mark.isGenerator && <Label at={[mark.at[0], mark.at[1] + 20]} text="Generator" />}
      </g>
    </g>)}
    {display.places && selectedPlaceAt && <PlaceRing at={at(selectedPlaceAt)} view={view} />}
    {picture && <g className={hasHint ? 'field-marks-dimmed' : undefined}>{impedanceLabels(picture, layers, view).map(label => <Label key={label.key} at={label.at} text={label.text} />)}</g>}
    {display.places && <g>{gaps.map((gap, index) => {
      const [x, y] = at([(gap.from[0] + gap.to[0]) / 2, (gap.from[1] + gap.to[1]) / 2])
      return <g key={gap.place} data-field-place={gap.place} className={hasHint && gap.place !== place ? 'field-marks-dimmed' : undefined}>
        <circle className="field-gap-ring" cx={x} cy={y} r={GAP_RING_PX} />
        {(index === 0 || gap.place === field.place) && <Label at={[x + (x > middle ? -30 : 30), y + 24]} text={gap.label} />}
      </g>
    })}</g>}
    {display.probes && channelFlags(channels, pads, view, middle).map(flag => <g key={flag.number} className={`field-flag${hasHint && !activeChannels.has(flag.number) ? ' field-marks-dimmed' : ''}`} data-hint-active={activeChannels.has(flag.number) ? 'true' : undefined} data-probe-id={flag.trace} transform={`translate(${flag.at[0]} ${flag.at[1]})`}>
      <rect x={-8} y={-8} width={16} height={16} fill={`var(--scope-${flag.number})`} /><text>{flag.number}</text>
    </g>)}
    <HintLayer hint={hint} data={data} view={view} layers={layers} tracks={tracks} targetRadius={HINT_TARGET_RADIUS_PX} />
  </svg>
})

function PlaceRing({ at: [x, y], view }: { at: Point; view: BoardView }) {
  return <circle className="field-place-ring" cx={x} cy={y} r={placeRingRadius(view)} />
}

function HintTag({ at, text, channel, mono, view, above }: { at: Point; text: string; channel?: ChannelNumber; mono?: boolean; view: BoardView; above?: boolean }) {
  const width = Math.min(view.width, text.length * 7 + 12 + (channel === undefined ? 0 : 18))
  const x = Math.max(0, Math.min(view.width - width, at[0] + 12))
  const y = Math.max(0, Math.min(view.height - 20, at[1] + (above ? -32 : 12)))
  return <g transform={`translate(${x} ${y})`}>
    <rect className="field-hint-tag-bg" width={width} height={20} rx={3} />
    {channel !== undefined && <><rect x={3} y={3} width={14} height={14} rx={2} fill={`var(--scope-${channel})`} /><text className="field-hint-ch-text" x={10} y={10}>{channel}</text></>}
    <text className={mono ? 'field-hint-mono' : 'field-hint-tag-text'} x={channel === undefined ? 6 : 21} y={10}>{text}</text>
  </g>
}

function HintTarget({ at, far, dot, view, radius }: { at: Point; far: boolean; dot?: boolean; view: BoardView; radius: number }) {
  const edge = clampEdgePin(at, view)
  if (edge) return <g className={far ? 'field-hint-far' : undefined}><path className="field-hint-arrow" d={edge.arrowPath} /></g>
  return <g className={far ? 'field-hint-far' : undefined}>
    <circle className="field-hint-casing" cx={at[0]} cy={at[1]} r={radius} />
    <circle className="field-hint-ring" cx={at[0]} cy={at[1]} r={radius} />
    {dot && <><circle className="field-hint-dot-casing" cx={at[0]} cy={at[1]} r={HINT_TARGET_DOT_PX + 1.5} /><circle className="field-hint-dot" cx={at[0]} cy={at[1]} r={HINT_TARGET_DOT_PX} /></>}
  </g>
}

function HintLine({ from, to }: { from: Point; to: Point }) {
  return <><line className="field-hint-line-casing" x1={from[0]} y1={from[1]} x2={to[0]} y2={to[1]} /><line className="field-hint-line" x1={from[0]} y1={from[1]} x2={to[0]} y2={to[1]} /></>
}

function HintTrack({ from, to, widthMm, view, far, ticks }: { from: Point; to: Point; widthMm: number; view: BoardView; far: boolean; ticks?: boolean }) {
  const a = toScreen(view, from), b = toScreen(view, to)
  const distance = Math.hypot(b[0] - a[0], b[1] - a[1])
  if (!distance) return null
  const nx = -(b[1] - a[1]) / distance, ny = (b[0] - a[0]) / distance
  const offset = (p: Point, n: number): Point => [p[0] + nx * n, p[1] + ny * n]
  const half = hintTrackHalfWidthPx(widthMm, view.scale)
  return <g className={far ? 'field-hint-far' : undefined}>
    {widthMm > 0 ? <><HintLine from={offset(a, half)} to={offset(b, half)} /><HintLine from={offset(a, -half)} to={offset(b, -half)} /></> : <HintLine from={a} to={b} />}
    {ticks && <><HintLine from={offset(a, -HINT_SEGMENT_TICK_PX / 2)} to={offset(a, HINT_SEGMENT_TICK_PX / 2)} /><HintLine from={offset(b, -HINT_SEGMENT_TICK_PX / 2)} to={offset(b, HINT_SEGMENT_TICK_PX / 2)} /></>}
  </g>
}

function HintLayer({ hint, data, view, layers, tracks, targetRadius }: { hint: BoardHint | null; data: FieldData | null; view: BoardView; layers: string[]; tracks: FlowTrack[]; targetRadius: number }) {
  if (!hint) return null
  const facing = view.mirrored ? 'B.Cu' : 'F.Cu'
  const project = (point: Point) => toScreen(view, point)
  const tagged = (point: Point, label: string, far: boolean, channel?: ChannelNumber, mono?: boolean, dot?: boolean, above?: boolean) => {
    const edge = clampEdgePin(point, view)
    return <><HintTarget at={point} far={far} dot={dot} view={view} radius={targetRadius} /><HintTag at={edge?.at ?? point} text={label} channel={channel} mono={mono} view={view} above={above} /></>
  }
  const endInfo = (end: HintEnd) => {
    const pad = end.pin ? padLookup(data?.header.pads, end.pin) : undefined
    const layer = end.layer ?? pad?.layers[0]
    const far = pad ? isPadFarSide(pad, facing, layers) : isLayerFarSide(layer, facing, layers)
    return { far, label: end.label + sideSuffix(layer, far) }
  }
  let content
  if (hint.kind === 'pads') {
    const pads = hint.pins.map(pin => padLookup(data?.header.pads, pin)).filter(pad => pad !== undefined)
    content = pads.map((pad, index) => {
      const point = project(pad.at_mm), far = isPadFarSide(pad, facing, layers)
      return <g key={`${pad.ref}.${pad.pad}`}>{index === 0 ? tagged(point, hint.label + sideSuffix(pad.layers[0], far), far, hint.channel, true) : <HintTarget at={point} far={far} view={view} radius={targetRadius} />}</g>
    })
  } else if (hint.kind === 'point') {
    const far = isLayerFarSide(hint.layer, facing, layers)
    content = tagged(project(hint.at), hint.label + sideSuffix(hint.layer, far), far, hint.channel, hint.mono)
  } else if (hint.kind === 'span') {
    const from = project(hint.from.at), to = project(hint.to.at)
    const distance = Math.hypot(to[0] - from[0], to[1] - from[1])
    const a = endInfo(hint.from), b = endInfo(hint.to)
    const connector = connectorGeometry(from, to, targetRadius)
    content = hint.collapsedLabel && distance < HINT_COLLAPSE_GAP_PX
      ? tagged([(from[0] + to[0]) / 2, (from[1] + to[1]) / 2], hint.collapsedLabel, a.far || b.far, undefined, true)
      : <>{connector && <><HintLine from={connector.start} to={connector.end} /><path className="field-hint-arrow" d={connector.arrowPath} /></>}
        <g data-board-hint-end="from">{tagged(from, a.label, a.far, hint.from.channel, hint.from.mono)}</g>
        <g data-board-hint-end="to">{tagged(to, b.label, b.far, hint.to.channel, hint.to.mono, true, distance < 50)}</g></>
  } else if (hint.kind === 'segment') {
    const far = isLayerFarSide(hint.layer, facing, layers), a = project(hint.from), b = project(hint.to)
    const midpoint: Point = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], edge = clampEdgePin(midpoint, view)
    content = <><HintTrack from={hint.from} to={hint.to} widthMm={hint.widthMm} view={view} far={far} ticks />{edge && <HintTarget at={midpoint} far={far} view={view} radius={targetRadius} />}<HintTag at={edge?.at ?? midpoint} text={hint.label + sideSuffix(hint.layer, far)} mono view={view} /></>
  } else {
    const point = project(hint.at), edge = clampEdgePin(point, view)
    content = <>{netHintSegments(hint.net, tracks, data).map((segment, index) => <HintTrack key={index} {...segment} view={view} far={isLayerFarSide(segment.layer, facing, layers)} />)}{edge && <HintTarget at={point} far={false} view={view} radius={targetRadius} />}<HintTag at={edge?.at ?? point} text={hint.label} mono view={view} /></>
  }
  return <g data-board-hint={hint.kind}>{content}</g>
}
