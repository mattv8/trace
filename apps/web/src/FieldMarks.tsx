import { memo, useMemo, useSyncExternalStore, type ReactElement } from 'react'
import type { BoardGeometry } from './boardGeometry'
import { toScreen, type BoardView } from './boardView'
import type { FieldPicture, FlowTrack } from './fieldPicture'
import { channelFlags, connectionMarks, impedanceLabels, padRings, placeRingRadius, ringedPads } from './boardMarks'
import {
  boardPadsToFieldPads, clampEdgePin, connectorGeometry, hintActiveChannels, hintConnectionTriangle, hintPadKeys, hintTrackHalfWidthPx, isLayerFarSide, isPadFarSide, midpointOf, netHintSegments, padLookup, placeResultTags, sideSuffix,
  HINT_COLLAPSE_GAP_PX, HINT_CONNECTION_OFFSET_PX, HINT_DIFF_CHIP_PX, HINT_DIFF_MIN_PX, HINT_RESULT_PLACE_MIN_RADIUS_PX, HINT_SEGMENT_TICK_PX, HINT_TAG_LAYOUT, HINT_TARGET_DOT_PX, HINT_TARGET_RADIUS_PX,
  type BoardHint, type ChannelNumber, type HintEnd, type PlacedResultTag, type ResultHintConnection, type ResultHintDeclaredProbe, type ResultHintDiff, type ResultHintPlace, type ResultHintScope, type ResultTagRequest, type TagBox,
} from './boardHint'
import type { FieldView } from './useFieldView'
import type { FieldData, FieldPad, Point } from './fieldData'

const GAP_RING_PX = 7
const RING_CLEARANCE_PX = 2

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
  /** Finds pads and parts for a hint while there is no field data. */
  board?: BoardGeometry
}

/** Rings, flags, triangles and values in the size of the screen, whatever the zoom. */
export const FieldMarks = memo(function FieldMarks({ field, picture, view, layers, tracks = [], selected, chosenNet, hovered, board }: FieldMarksProps) {
  const { channels, display, place } = field
  const hint = useSyncExternalStore(field.hint.subscribe, field.hint.get, field.hint.get)
  const hintPins = useMemo(() => hintPadKeys(hint), [hint])
  const activeChannels = hintActiveChannels(hint)
  const hasHint = hint !== null, isResultHint = hint?.kind === 'result'
  const data = field.shown?.data ?? null
  const pads = data?.header.pads, connections = data?.header.connections
  const fallbackPads = useMemo(() => board ? boardPadsToFieldPads(board.pads) : [], [board])
  const hintPads = pads ?? fallbackPads
  const middle = view.width / 2
  const ringed = useMemo(() => data && ringedPads(data.header, { channels, place, part: selected, net: chosenNet, pointed: hovered ? [...hintPins, hovered] : hintPins }),
    [data, channels, place, selected, chosenNet, hintPins, hovered])
  const rings = useMemo(() => pads && ringed ? padRings(pads, ringed, view) : [], [pads, ringed, view])
  if ((!pads || !connections) && !hint) return null
  const selectedPlaceAt = data?.header.places.find(item => item.id === place)?.at_mm ?? null
  const gaps = picture?.gaps ?? []
  const at = (point: Point) => toScreen(view, point)
  return <svg className="field-marks" aria-hidden="true" data-board-marks>
    {pads && connections && <>
      {display.probes && <g className={hasHint ? 'field-marks-dimmed' : undefined}>{rings.map(ring => <circle key={ring.key} className="field-pad-ring" data-field-pad={ring.key} cx={ring.at[0]} cy={ring.at[1]} r={ring.radius} />)}</g>}
      {display.probes && !isResultHint && connectionMarks(connections, pads, view, middle).map(mark => <g key={mark.id} data-field-connection={mark.id}>
        <g className={hasHint && !(hint?.kind === 'pads' && hint.connectionId === mark.id) ? 'field-marks-dimmed' : undefined}>
          <path className="field-connection-mark" data-hint-active={hint?.kind === 'pads' && hint.connectionId === mark.id ? 'true' : undefined} d={mark.path} />
          {mark.isGenerator && <Label at={[mark.at[0], mark.at[1] + 20]} text="Generator" />}
        </g>
      </g>)}
      {display.places && !isResultHint && selectedPlaceAt && <PlaceRing at={at(selectedPlaceAt)} view={view} />}
      {picture && <g className={hasHint ? 'field-marks-dimmed' : undefined}>{impedanceLabels(picture, layers, view).map(label => <Label key={label.key} at={label.at} text={label.text} />)}</g>}
      {display.places && <g>{gaps.map((gap, index) => {
        const [x, y] = at([(gap.from[0] + gap.to[0]) / 2, (gap.from[1] + gap.to[1]) / 2])
        return <g key={gap.place} data-field-place={gap.place} className={isResultHint || hasHint && gap.place !== place ? 'field-marks-dimmed' : undefined}>
          <circle className="field-gap-ring" cx={x} cy={y} r={GAP_RING_PX} />
          {(index === 0 || gap.place === field.place) && <Label at={[x + (x > middle ? -30 : 30), y + 24]} text={gap.label} />}
        </g>
      })}</g>}
      {display.probes && !isResultHint && channelFlags(channels, pads, view, middle).map(flag => <g key={flag.number} className={`field-flag${hasHint && !activeChannels.has(flag.number) ? ' field-marks-dimmed' : ''}`} data-hint-active={activeChannels.has(flag.number) ? 'true' : undefined} data-probe-id={flag.trace} transform={`translate(${flag.at[0]} ${flag.at[1]})`}>
        <rect x={-8} y={-8} width={16} height={16} fill={`var(--scope-${flag.number})`} /><text>{flag.number}</text>
      </g>)}
    </>}
    <HintLayer hint={hint} data={data} pads={hintPads} board={board} view={view} layers={data ? layers : undefined} tracks={tracks} targetRadius={HINT_TARGET_RADIUS_PX} />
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

function ResultTag({ tag }: { tag: PlacedResultTag }) {
  const { padding, chip, chipGap, labelGap } = HINT_TAG_LAYOUT
  const chips = tag.channels.length, chipStep = chip + chipGap
  const labelX = padding + (chips ? chips * chipStep - chipGap + labelGap : 0)
  const middle = tag.height / 2
  return <g data-hint-tag={tag.id} transform={`translate(${tag.x} ${tag.y})`}>
    <rect className="field-hint-tag-bg" width={tag.width} height={tag.height} rx={4} />
    {tag.channels.map((channel, index) => {
      const x = padding + index * chipStep
      return <g key={channel}><rect x={x} y={middle - chip / 2} width={chip} height={chip} rx={2} fill={`var(--scope-${channel})`} /><text className="field-hint-ch-text" x={x + chip / 2} y={middle}>{channel}</text></g>
    })}
    {tag.label && <text className={tag.mono ? 'field-hint-mono' : 'field-hint-tag-text'} x={labelX} y={middle}>{tag.label}</text>}
  </g>
}

/** What the marks of a result hint are drawn with. */
interface HintScene {
  data: FieldData | null
  pads: FieldPad[]
  board?: BoardGeometry
  view: BoardView
  /** Copper layers that are on. Undefined without field data, when only the side counts. */
  layers?: string[]
  tracks: FlowTrack[]
  facing: 'F.Cu' | 'B.Cu'
}
interface ResultMark { element: ReactElement; tag?: ResultTagRequest; obstacle?: TagBox }

const isOnCanvas = ([x, y]: Point, { width, height }: BoardView) => x >= 0 && x <= width && y >= 0 && y <= height
const squareAround = ([x, y]: Point, size: number): TagBox => ({ x: x - size / 2, y: y - size / 2, width: size, height: size })

/** Without the casing: the clearance of placeResultTags covers it, and a larger box would touch the ring's own tag. */
const ringObstacle = (point: Point, view: BoardView): TagBox | undefined => isOnCanvas(point, view) ? squareAround(point, HINT_TARGET_RADIUS_PX * 2) : undefined

function probeTag({ id, name }: ResultHintDeclaredProbe, point: Point, view: BoardView): ResultTagRequest {
  return { id, kind: 'probe', at: clampEdgePin(point, view)?.at ?? point, label: name, mono: true }
}

function netProbeMark(probe: ResultHintDeclaredProbe, { data, pads, view, layers, tracks, facing }: HintScene): ResultMark[] {
  const segments = netHintSegments(probe.name, tracks, data)
  const anchor = segments.length ? midpointOf(segments[0].from, segments[0].to) : pads.find(pad => pad.net === probe.name)?.at_mm
  if (!anchor) return []
  const point = toScreen(view, anchor)
  return [{
    element: <g key={probe.id} data-board-hint-part="probe" data-hint-probe={probe.name}>
      {segments.map((segment, index) => <HintTrack key={index} {...segment} view={view} far={isLayerFarSide(segment.layer, facing, layers)} />)}
      {!isOnCanvas(point, view) && <HintTarget at={point} far={false} view={view} radius={HINT_TARGET_RADIUS_PX} />}
    </g>,
    tag: probeTag(probe, point, view),
  }]
}

function partCenter(ref: string, { board, pads }: HintScene): Point | null {
  const part = board?.parts.find(item => item.ref === ref)
  if (part) return [part.x + part.width / 2, part.y + part.height / 2]
  const own = pads.filter(pad => pad.ref === ref)
  if (!own.length) return null
  const mean = (axis: 0 | 1) => own.reduce((sum, pad) => sum + pad.at_mm[axis], 0) / own.length
  return [mean(0), mean(1)]
}

function partProbeMark(probe: ResultHintDeclaredProbe, scene: HintScene): ResultMark[] {
  const center = partCenter(probe.name, scene)
  if (!center) return []
  const point = toScreen(scene.view, center)
  return [{
    element: <g key={probe.id} data-board-hint-part="probe" data-hint-probe={probe.name}><HintTarget at={point} far={false} view={scene.view} radius={HINT_TARGET_RADIUS_PX} /></g>,
    tag: probeTag(probe, point, scene.view),
    obstacle: ringObstacle(point, scene.view),
  }]
}

function connectionHintMark({ id, pins, isLoad, isGenerator }: ResultHintConnection, { pads, view }: HintScene): ResultMark[] {
  const pad = pads.find(item => pins.some(([ref, name]) => item.ref === ref && item.pad === name))
  if (!pad) return []
  const point = toScreen(view, pad.at_mm)
  if (!isOnCanvas(point, view)) return []
  return [{
    element: <g key={`connection:${id}`} data-board-hint-part="connection" data-hint-connection={id}>
      <path className="field-hint-connection" d={hintConnectionTriangle(point, view.width / 2, isLoad, HINT_CONNECTION_OFFSET_PX)} />
    </g>,
    tag: isGenerator ? { id: `connection:${id}`, kind: 'generator', at: point, label: 'Generator', mono: false } : undefined,
  }]
}

function placeHintMark(place: ResultHintPlace, { view, layers, facing }: HintScene): ResultMark[] {
  const point = toScreen(view, place.at)
  if (!isOnCanvas(point, view)) return []
  const [cx, cy] = point
  const far = isLayerFarSide(place.layer, facing, layers)
  const radius = Math.max(HINT_RESULT_PLACE_MIN_RADIUS_PX, placeRingRadius(view))
  return [{
    element: <g key={`place:${place.id}`} data-board-hint-part="place" data-hint-place={place.id} className={far ? 'field-hint-far' : undefined}>
      <circle className="field-hint-place-casing" cx={cx} cy={cy} r={radius} />
      <circle className="field-hint-place-ring" cx={cx} cy={cy} r={radius} />
    </g>,
    tag: { id: `place:${place.id}`, kind: 'place', at: point, label: place.label + sideSuffix(place.layer, far), mono: false, aside: radius + RING_CLEARANCE_PX },
  }]
}

interface ResolvedScope { item: ResultHintScope; pad?: FieldPad; point: Point }

function resolveScope(item: ResultHintScope, { pads, view }: HintScene): ResolvedScope[] {
  const pad = item.pin && padLookup(pads, item.pin)
  const at = item.kind === 'pad' ? pad?.at_mm : item.at
  return at ? [{ item, pad, point: toScreen(view, at) }] : []
}

/** The line of a difference that is too short for an arrow, from ring to ring. */
function ShortDiffLine({ from, to }: { from: Point; to: Point }) {
  const distance = Math.hypot(to[0] - from[0], to[1] - from[1]), inset = HINT_TARGET_RADIUS_PX + RING_CLEARANCE_PX
  if (distance <= inset * 2) return null
  const dx = (to[0] - from[0]) / distance * inset, dy = (to[1] - from[1]) / distance * inset
  return <HintLine from={[from[0] + dx, from[1] + dy]} to={[to[0] - dx, to[1] - dy]} />
}

function diffMark({ channel, fromKey, toKey }: ResultHintDiff, scope: ResolvedScope[]): ResultMark[] {
  const pointOf = (key: string) => scope.find(({ item }) => item.key === key)?.point
  const from = pointOf(fromKey), to = pointOf(toKey)
  if (!from || !to) return []
  const distance = Math.hypot(to[0] - from[0], to[1] - from[1])
  if (distance < HINT_DIFF_MIN_PX) return []
  const connector = connectorGeometry(from, to, HINT_TARGET_RADIUS_PX)
  const middle = midpointOf(from, to), [x, y] = middle
  const chip = squareAround(middle, HINT_DIFF_CHIP_PX)
  return [{
    element: <g key={`diff:${channel}`} data-board-hint-part="diff" data-hint-channel={String(channel)}>
      {connector ? <><HintLine from={connector.start} to={connector.end} /><path className="field-hint-arrow" d={connector.arrowPath} /></>
        : <ShortDiffLine from={from} to={to} />}
      <rect className="field-hint-diff-chip" {...chip} rx={2} fill={`var(--scope-${channel})`} />
      <text className="field-hint-ch-text" x={x} y={y}>{channel}</text>
    </g>,
    obstacle: chip,
  }]
}

function scopeMark({ item, pad, point }: ResolvedScope, { view, layers, facing }: HintScene): ResultMark {
  const far = pad ? isPadFarSide(pad, facing, layers) : false
  return {
    element: <g key={item.key} data-board-hint-part="scope" data-hint-pad={item.pin?.join('.')} data-hint-spot={item.kind === 'spot' ? item.key : undefined} data-hint-channels={item.channels.length ? item.channels.join(' ') : undefined}>
      <HintTarget at={point} far={far} dot={item.kind === 'spot'} view={view} radius={HINT_TARGET_RADIUS_PX} />
    </g>,
    tag: { id: item.key, kind: 'scope', at: clampEdgePin(point, view)?.at ?? point, channels: item.channels, label: item.label + sideSuffix(pad?.layers[0], far), mono: item.mono },
    obstacle: ringObstacle(point, view),
  }
}

/** All that a result looks at, from the bottom to the top. */
function ResultHint({ hint, scene }: { hint: Extract<BoardHint, { kind: 'result' }>; scene: HintScene }) {
  const scope = hint.scope.flatMap(item => resolveScope(item, scene))
  const marks = [
    ...hint.declared.flatMap(probe => probe.kind === 'net' ? netProbeMark(probe, scene) : partProbeMark(probe, scene)),
    ...hint.connections.flatMap(connection => connectionHintMark(connection, scene)),
    ...(hint.place ? placeHintMark(hint.place, scene) : []),
    ...hint.diffs.flatMap(diff => diffMark(diff, scope)),
    ...scope.map(item => scopeMark(item, scene)),
  ]
  const tags = placeResultTags(marks.flatMap(({ tag }) => tag ?? []), marks.flatMap(({ obstacle }) => obstacle ?? []), scene.view)
  return <g data-board-hint="result">{marks.map(({ element }) => element)}{tags.map(tag => <ResultTag key={tag.id} tag={tag} />)}</g>
}

function HintLayer({ hint, targetRadius, ...rest }: { hint: BoardHint | null; targetRadius: number } & Omit<HintScene, 'facing'>) {
  if (!hint) return null
  const { data, pads: knownPads, view, layers, tracks } = rest
  const facing = view.mirrored ? 'B.Cu' : 'F.Cu'
  if (hint.kind === 'result') return <ResultHint hint={hint} scene={{ ...rest, facing }} />
  const project = (point: Point) => toScreen(view, point)
  const tagged = (point: Point, label: string, far: boolean, channel?: ChannelNumber, mono?: boolean, dot?: boolean, above?: boolean) => {
    const edge = clampEdgePin(point, view)
    return <><HintTarget at={point} far={far} dot={dot} view={view} radius={targetRadius} /><HintTag at={edge?.at ?? point} text={label} channel={channel} mono={mono} view={view} above={above} /></>
  }
  const endInfo = (end: HintEnd) => {
    const pad = end.pin ? padLookup(knownPads, end.pin) : undefined
    const layer = end.layer ?? pad?.layers[0]
    const far = pad ? isPadFarSide(pad, facing, layers) : isLayerFarSide(layer, facing, layers)
    return { far, label: end.label + sideSuffix(layer, far) }
  }
  let content
  if (hint.kind === 'pads') {
    const pads = hint.pins.map(pin => padLookup(knownPads, pin)).filter(pad => pad !== undefined)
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
