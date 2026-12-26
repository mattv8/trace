import { memo, useMemo } from 'react'
import { toScreen, type BoardView } from './boardView'
import type { FieldPicture } from './fieldPicture'
import { channelFlags, connectionMarks, impedanceLabels, padRings, placeRingRadius, pointedPlaces, ringedPads } from './boardMarks'
import type { FieldView } from './useFieldView'
import type { Point } from './fieldData'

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
  /** The part and the net that the person chose, and the pad under the pointer. */
  selected: string
  chosenNet: string
  hovered: string | null
}

/** Rings, flags, triangles and values in the size of the screen, whatever the zoom. */
export const FieldMarks = memo(function FieldMarks({ field, picture, view, layers, selected, chosenNet, hovered }: FieldMarksProps) {
  const { channels, display, place, pointed } = field
  const data = field.shown?.data ?? null
  const pads = data?.header.pads, connections = data?.header.connections
  const middle = view.width / 2
  const ringed = useMemo(() => data && ringedPads(data.header, { channels, place, part: selected, net: chosenNet, pointed: pointed?.join('.') ?? hovered }),
    [data, channels, place, selected, chosenNet, pointed, hovered])
  const rings = useMemo(() => pads && ringed ? padRings(pads, ringed, view) : [], [pads, ringed, view])
  if (!pads || !connections) return null
  const marked = pointedPlaces(field)
  const gaps = picture?.gaps ?? []
  const at = (point: Point) => toScreen(view, point)
  return <svg className="field-marks" aria-hidden="true">
    {display.probes && rings.map(ring => <circle key={ring.key} className="field-pad-ring" data-field-pad={ring.key} cx={ring.at[0]} cy={ring.at[1]} r={ring.radius} />)}
    {display.probes && connectionMarks(connections, pads, view, middle).map(mark => <g key={mark.id} data-field-connection={mark.id}>
      <path className="field-connection-mark" d={mark.path} />
      {mark.isGenerator && <Label at={[mark.at[0], mark.at[1] + 20]} text="Generator" />}
    </g>)}
    {display.places && marked.place && <PlaceRing at={at(marked.place)} view={view} />}
    {marked.pointed && <PlaceRing at={at(marked.pointed)} view={view} />}
    {picture && impedanceLabels(picture, layers, view).map(label => <Label key={label.key} at={label.at} text={label.text} />)}
    {display.places && gaps.map((gap, index) => {
      const [x, y] = at([(gap.from[0] + gap.to[0]) / 2, (gap.from[1] + gap.to[1]) / 2])
      return <g key={gap.place} data-field-place={gap.place}>
        <circle className="field-gap-ring" cx={x} cy={y} r={GAP_RING_PX} />
        {(index === 0 || gap.place === field.place) && <Label at={[x + (x > middle ? -30 : 30), y + 24]} text={gap.label} />}
      </g>
    })}
    {display.probes && channelFlags(channels, pads, view, middle).map(flag => <g key={flag.number} className="field-flag" data-probe-id={flag.trace} transform={`translate(${flag.at[0]} ${flag.at[1]})`}>
      <rect x={-8} y={-8} width={16} height={16} fill={`var(--scope-${flag.number})`} /><text>{flag.number}</text>
    </g>)}
  </svg>
})

function PlaceRing({ at: [x, y], view }: { at: Point; view: BoardView }) {
  return <circle className="field-place-ring" cx={x} cy={y} r={placeRingRadius(view)} />
}
