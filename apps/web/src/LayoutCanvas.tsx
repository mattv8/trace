import { memo, useEffect, useId, useMemo, useRef, useState } from 'react'
import { touchesLayer, type BoardGeometry, type BoardPad } from './boardGeometry'
import { kicadOpacity } from './boardView'
import { isCopper, stackOrder, type LayoutLayer } from './layoutView'
import type { Assets } from './useLayerAssets'
import type { LayoutView, Point } from './useLayoutView'
import type { Component, RoutedPathGeometry, RoutedPathPad, RoutedPathResult, RoutedPathSegment, RoutedPathVia } from './types'
import './LayoutCanvas.css'

export { layerFile, useLayerAssets } from './useLayerAssets'
interface Box { x: number; y: number; width: number; height: number }
export function layerOpacity(name: string, focus: string | null, net: boolean): number {
  if (net) return 0.18
  if (focus) return name === focus || name === 'Edge.Cuts' ? 1 : 0.2
  return /\.(Mask|Paste)$/.test(name) ? 0.6 : 1
}
export function labelVisible(labels: boolean, selected: boolean, textWidth: number, partWidth: number): boolean { return selected || (labels && textWidth <= partWidth) }
// A courtyard can include keep-out area beyond the board edge, such as an antenna's.
export function clipToBoard(box: Box, [x, y, width, height]: [number, number, number, number]): Box {
  const left = Math.max(box.x, x), top = Math.max(box.y, y)
  const right = Math.min(box.x + box.width, x + width), bottom = Math.min(box.y + box.height, y + height)
  return right > left && bottom > top ? { x: left, y: top, width: right - left, height: bottom - top } : box
}
export function snapPoint(point: Point, candidates: Point[], pixelsPerUnit: number): Point {
  let nearest = point, distance = 8 / Math.max(pixelsPerUnit, 0.0001)
  for (const candidate of candidates) {
    const next = Math.hypot(candidate.x - point.x, candidate.y - point.y)
    if (next <= distance) { distance = next; nearest = candidate }
  }
  return nearest
}
export function netShapes(board: BoardGeometry, net: string, view: LayoutView) {
  const shown = (layer: string) => view.isVisible(layer) || view.focus === layer
  const copper = view.layers.map(layer => layer.name).filter(isCopper)
  const tracks = board.tracks.filter(track => track.net === net)
  const visibleTracks = tracks.filter(track => shown(track.layer))
  const pads = board.pads.filter(pad => pad.net === net).map(pad => {
    const layers = copper.filter(layer => touchesLayer(pad.layers, layer))
    return { ...pad, layer: layers.find(shown), anyLayer: layers[0] }
  })
  const visiblePads = pads.filter(pad => pad.layer)
  // With every layer of the net hidden, show all of it rather than an empty highlight.
  const hidden = !visibleTracks.length && !visiblePads.length
  return {
    tracks: hidden ? tracks : visibleTracks,
    pads: hidden ? pads : visiblePads,
    vias: board.vias.filter(via => via.net === net),
    zones: board.zones.filter(zone => zone.net === net && view.fillShown(zone.layer) && shown(zone.layer)),
  }
}

/** The return path's geometry, when the rule reports one. */
export function returnGeometry(route: RoutedPathResult): RoutedPathGeometry | null {
  return route.return_path.status === 'reported' ? route.return_path.geometry : null
}

type RouteLayers = Pick<LayoutView, 'isVisible' | 'focus'>

/** The layers of a route that are hidden in this view, each with its number of segments. */
export function hiddenRouteLayers(route: RoutedPathResult, view: RouteLayers): { layer: string; segments: number }[] {
  const counts = new Map<string, number>()
  for (const { layer } of [...(route.geometry?.segments ?? []), ...(returnGeometry(route)?.segments ?? [])]) {
    if (view.isVisible(layer) || view.focus === layer) continue
    counts.set(layer, (counts.get(layer) ?? 0) + 1)
  }
  return [...counts].map(([layer, segments]) => ({ layer, segments }))
}

interface RouteSide { segments: RoutedPathSegment[]; vias: RoutedPathVia[] }

/**
 * The route's own copper, never the net's. Segments on a hidden layer are left out, unless none of the route is
 * on a visible layer; then all of it is drawn and the Inspector names the hidden layers.
 */
export function routeShapes(route: RoutedPathResult, view: RouteLayers): { supply: RouteSide; returned: RouteSide; pads: RoutedPathPad[] } {
  const shown = (layer: string) => view.isVisible(layer) || view.focus === layer
  const supply = route.geometry
  const back = returnGeometry(route)
  const anyShown = [...(supply?.segments ?? []), ...(back?.segments ?? [])].some(segment => shown(segment.layer))
  const keep = (segments: RoutedPathSegment[] = []) => anyShown ? segments.filter(segment => shown(segment.layer)) : segments
  const pads = new Map<string, RoutedPathPad>()
  for (const pad of [...(supply?.pads ?? []), ...(back?.pads ?? [])]) pads.set(`${pad.ref}.${pad.pin}`, pad)
  return {
    supply: { segments: keep(supply?.segments), vias: supply?.vias ?? [] },
    returned: { segments: keep(back?.segments), vias: back?.vias ?? [] },
    pads: [...pads.values()],
  }
}

interface CanvasProps { assets: Assets; view: LayoutView; components: Component[]; selected: string; selectedNet?: string | null; highlightedRefs?: string[]; showSelection: boolean; zoom: number; onSelect: (ref: string) => void; onNet: (net: string) => void
  /** The route the person chose to show. Drawn only from its own geometry. */
  route?: RoutedPathResult | null
  routeOutline?: boolean
  /** Part marks and click targets only, over a result; LayoutImages draws the rest beneath it. */
  marksOnly?: boolean
  describedBy?: string }

const ROUTE_CASING_PX = 1.5
const ROUTE_TRACK_PX = 3
const ROUTE_HALO_PX = 2
const ROUTE_PAD_PX = 4

/** The route in its own colours: a solid supply path, a hollow casing for the return, and labelled endpoints. */
function RouteHighlight({ route, view, mmPerPx, outlineOnly }: { route: RoutedPathResult; view: LayoutView; mmPerPx: number; outlineOnly?: boolean }) {
  const maskPrefix = useId().replace(/:/g, '')
  const { supply, returned, pads } = routeShapes(route, view)
  const farSide = view.flipped ? 'F.Cu' : 'B.Cu'
  const far = (layer: string) => layer === farSide ? { strokeDasharray: `${4 * mmPerPx} ${2 * mmPerPx}`, opacity: 0.6 } : {}
  const outline = (segment: RoutedPathSegment, index: number, side: string) => {
    const id = `${maskPrefix}-${side}`
    const { from_mm: [x1, y1], to_mm: [x2, y2], width_mm } = segment
    const width = width_mm + 2 * NET_OUTLINE_PX * mmPerPx
    const line = { x1, y1, x2, y2, strokeLinecap: 'round' as const }
    return <g key={`${id}-${index}`} {...far(segment.layer)}>
      <line {...line} stroke={`var(--route-${side})`} strokeWidth={width} mask={`url(#${id})`} />
    </g>
  }
  const mask = (segments: RoutedPathSegment[], side: string) => {
    const copper = segments.filter(segment => segment.kind !== 'overlap_bridge' || side === 'return')
    const margin = Math.max(1, ...copper.map(segment => segment.width_mm + 2 * NET_OUTLINE_PX * mmPerPx))
    const xs = copper.flatMap(segment => [segment.from_mm[0], segment.to_mm[0]])
    const ys = copper.flatMap(segment => [segment.from_mm[1], segment.to_mm[1]])
    const x = Math.min(0, ...xs) - margin, y = Math.min(0, ...ys) - margin
    const lines = (colour: string, extra: number) => copper.map((segment, index) => <line key={index} x1={segment.from_mm[0]} y1={segment.from_mm[1]} x2={segment.to_mm[0]} y2={segment.to_mm[1]} strokeLinecap="round" stroke={colour} strokeWidth={segment.width_mm + extra} />)
    return <mask id={`${maskPrefix}-${side}`} maskUnits="userSpaceOnUse" x={x} y={y} width={Math.max(0, ...xs) - x + margin} height={Math.max(0, ...ys) - y + margin}>
      {lines('white', 2 * NET_OUTLINE_PX * mmPerPx)}
      {lines('black', 0)}
    </mask>
  }
  const casing = (segment: RoutedPathSegment, colour: string) => {
    const outer = Math.max(segment.width_mm, ROUTE_TRACK_PX * mmPerPx)
    return <g key={`${colour}:${segment.from_mm}:${segment.to_mm}:${segment.layer}`}>
      <line x1={segment.from_mm[0]} y1={segment.from_mm[1]} x2={segment.to_mm[0]} y2={segment.to_mm[1]} strokeWidth={outer} strokeLinecap="round" style={{ stroke: colour }} {...far(segment.layer)} />
      <line x1={segment.from_mm[0]} y1={segment.from_mm[1]} x2={segment.to_mm[0]} y2={segment.to_mm[1]} strokeWidth={Math.max(outer - 2 * ROUTE_CASING_PX * mmPerPx, 0)} strokeLinecap="round" style={{ stroke: 'var(--color-canvas)' }} {...far(segment.layer)} />
    </g>
  }
  const halo = [...supply.segments, ...returned.segments].filter(segment => segment.kind !== 'overlap_bridge')
  return <>
    {outlineOnly && <defs>{mask(supply.segments, 'supply')}{mask(returned.segments, 'return')}</defs>}
    {!outlineOnly && <g data-route-halo="true" style={{ pointerEvents: 'none' }}>
      {halo.map((segment, index) => <line key={index} x1={segment.from_mm[0]} y1={segment.from_mm[1]} x2={segment.to_mm[0]} y2={segment.to_mm[1]} strokeWidth={segment.width_mm + 2 * ROUTE_HALO_PX * mmPerPx} strokeLinecap="round" style={{ stroke: 'var(--color-canvas)' }} />)}
    </g>}
    <g data-route-highlight="supply" style={{ pointerEvents: 'none' }}>
      {supply.segments.map((segment, index) => segment.kind === 'overlap_bridge'
        ? <line key={index} x1={segment.from_mm[0]} y1={segment.from_mm[1]} x2={segment.to_mm[0]} y2={segment.to_mm[1]} strokeWidth={ROUTE_CASING_PX * mmPerPx} strokeDasharray={`${mmPerPx} ${2 * mmPerPx}`} style={{ stroke: 'var(--route-supply)' }} />
        : outlineOnly ? outline(segment, index, 'supply') : <line key={index} x1={segment.from_mm[0]} y1={segment.from_mm[1]} x2={segment.to_mm[0]} y2={segment.to_mm[1]} strokeWidth={Math.max(segment.width_mm, ROUTE_TRACK_PX * mmPerPx)} strokeLinecap="round" style={{ stroke: 'var(--route-supply)' }} {...far(segment.layer)} />)}
      {supply.vias.map((via, index) => <g key={`v${index}`} data-route-via="supply">
        <circle cx={via.at_mm[0]} cy={via.at_mm[1]} r={via.diameter_mm / 2} fill="none" strokeWidth={ROUTE_CASING_PX * mmPerPx} style={{ stroke: 'var(--route-supply)' }} />
        {!outlineOnly && <circle cx={via.at_mm[0]} cy={via.at_mm[1]} r={via.drill_mm / 2} style={{ fill: 'var(--color-canvas)' }} />}
      </g>)}
    </g>
    <g data-route-highlight="return" style={{ pointerEvents: 'none' }}>
      {returned.segments.map((segment, index) => outlineOnly ? outline(segment, index, 'return') : casing(segment, 'var(--route-return)'))}
      {returned.vias.map((via, index) => <g key={`v${index}`} data-route-via="return">
        <circle cx={via.at_mm[0]} cy={via.at_mm[1]} r={via.diameter_mm / 2} fill="none" strokeWidth={ROUTE_CASING_PX * mmPerPx} style={{ stroke: 'var(--route-return)' }} />
        {!outlineOnly && <circle cx={via.at_mm[0]} cy={via.at_mm[1]} r={via.drill_mm / 2} style={{ fill: 'var(--color-canvas)' }} />}
      </g>)}
    </g>
    {pads.map(pad => {
      const [x, y] = pad.at_mm
      const labelX = x + ROUTE_PAD_PX * 2 * mmPerPx
      const labelY = y - ROUTE_PAD_PX * 2 * mmPerPx
      return <g key={`${pad.ref}.${pad.pin}`} data-route-endpoint={`${pad.ref}.${pad.pin}`} style={{ pointerEvents: 'none' }}>
        <circle cx={x} cy={y} r={ROUTE_PAD_PX * mmPerPx} fill={outlineOnly ? 'none' : 'var(--route-supply)'} strokeWidth={ROUTE_CASING_PX * mmPerPx} style={{ stroke: 'var(--overlay-mark)' }} />
        <text className="mono" x={labelX} y={labelY} paintOrder="stroke" strokeWidth={3 * mmPerPx} transform={view.flipped ? `translate(${2 * labelX} 0) scale(-1 1)` : undefined} style={{ fontSize: 11 * mmPerPx, fill: 'var(--color-text-strong)', stroke: 'var(--color-canvas)' }}>{`${pad.ref}.${pad.pin}`}</text>
      </g>
    })}
  </>
}

function shownLayers(view: LayoutView): LayoutLayer[] {
  const order = stackOrder(view.layers, view.flipped).filter(layer => view.isVisible(layer.name) || view.focus === layer.name)
  const focus = order.find(layer => layer.name === view.focus && layer.name !== 'Edge.Cuts')
  return focus ? [...order.filter(layer => layer !== focus && layer.name !== 'Edge.Cuts'), focus, ...order.filter(layer => layer.name === 'Edge.Cuts')] : order
}

function KicadImages({ assets, view, opacityOf }: { assets: Assets; view: LayoutView; opacityOf: (name: string) => number }) {
  const [x, y, width, height] = assets.viewBox
  return shownLayers(view).map(layer => { const asset = assets.assets[layer.name]; return asset && !asset.empty ? <image key={layer.name} data-layer-image={layer.name} href={asset.url} x={x} y={y} width={width} height={height} opacity={opacityOf(layer.name)} /> : null })
}

const mirror = ([x, , width]: Assets['viewBox'], flipped: boolean) => flipped ? `translate(${2 * x + width} 0) scale(-1 1)` : undefined

/** KiCad's images beneath a result. The selected net gets an outline, so that it never covers the colours. */
export function LayoutImages({ assets, view, selectedNet, opacity, pixelsPerMm }: { assets: Assets; view: LayoutView; selectedNet: string; opacity: number; pixelsPerMm: number }) {
  const [x, y, width, height] = assets.viewBox
  const shapes = selectedNet && assets.board ? netShapes(assets.board, selectedNet, view) : null
  const around = NET_OUTLINE_PX * 2 / Math.max(pixelsPerMm, 0.0001)
  return <svg className="layout-canvas" aria-hidden="true" viewBox={assets.viewBox.join(' ')}>
    <g transform={mirror(assets.viewBox, view.flipped)}>
      <KicadImages assets={assets} view={view} opacityOf={name => kicadOpacity(name, view.focus, opacity)} />
      {shapes && <>
        <mask id="field-net-mask" maskUnits="userSpaceOnUse" x={x} y={y} width={width} height={height}>
          <NetCopper shapes={shapes} colour="white" around={around} />
          <NetCopper shapes={shapes} colour="black" around={0} />
        </mask>
        <rect data-net-highlight="true" className="field-net-outline" x={x} y={y} width={width} height={height} mask="url(#field-net-mask)" />
      </>}
    </g>
  </svg>
}

const NET_OUTLINE_PX = 1.5

function NetCopper({ shapes: { tracks, pads, vias }, colour, around }: { shapes: ReturnType<typeof netShapes>; colour: string; around: number }) {
  return <g fill={colour} stroke={colour} strokeLinejoin="round" strokeWidth={around}>
    {tracks.map((track, i) => <path key={`t${i}`} d={track.d} fill="none" strokeWidth={track.width + around} strokeLinecap="round" />)}
    {pads.map((pad, i) => <path key={`p${i}`} d={pad.d} />)}
    {vias.map((via, i) => <circle key={`v${i}`} cx={via.x} cy={via.y} r={via.size / 2} />)}
  </g>
}

const Drawing = memo(function Drawing({ assets, view, components, selected, selectedNet, route, routeOutline, highlightedRefs = [], showSelection, zoom, onSelect, onNet, marksOnly = false, pixelsPerUnit }: CanvasProps & { pixelsPerUnit: number }) {
  const board = assets.board
  const { partBoxes, partPads } = useMemo(() => {
    const pads = new Map<string, BoardPad[]>()
    for (const pad of board?.pads ?? []) pads.set(pad.ref, [...(pads.get(pad.ref) ?? []), pad])
    return { partBoxes: new Map(board?.parts.map(part => [part.ref, part])), partPads: pads }
  }, [board])
  const shapes = !marksOnly && selectedNet && board ? netShapes(board, selectedNet, view) : undefined
  const colour = (layer: string) => assets.states[layer]?.colour ?? 'var(--color-text-strong)'
  const parts = components.map(component => ({ component, box: clipToBoard(partBoxes.get(component.ref) ?? { x: component.x - 1, y: component.y - 1, width: 2, height: 2 }, assets.viewBox) })).sort((a, b) => b.box.width * b.box.height - a.box.width * a.box.height)
  const fontSize = 11 / Math.max(pixelsPerUnit * zoom, 0.0001)
  return <>
    {!marksOnly && <KicadImages assets={assets} view={view} opacityOf={name => layerOpacity(name, view.focus, !!selectedNet || !!route)} />}
    {shapes && <g data-net-highlight="true" className="layout-net-highlight">
      {shapes.zones.map((zone, i) => <path key={`z${i}`} d={zone.d} fill={colour(zone.layer)} opacity={0.3} />)}
      {shapes.tracks.map((track, i) => <path key={`t${i}`} d={track.d} fill="none" stroke={colour(track.layer)} strokeWidth={track.width} strokeLinecap="round" />)}
      {shapes.pads.map((pad, i) => <path key={`p${i}`} d={pad.d} fill={colour(pad.layer ?? pad.anyLayer ?? '')} />)}
      {shapes.vias.map((via, i) => <g key={`v${i}`}><circle cx={via.x} cy={via.y} r={via.size / 2} fill={colour(via.layers[0])} /><circle cx={via.x} cy={via.y} r={via.drill / 2} fill="var(--color-canvas)" /></g>)}
    </g>}
    {route && <g data-route-highlight="true" data-route-outline={routeOutline || undefined} className="layout-route-highlight" style={{ pointerEvents: 'none' }}>
      <RouteHighlight route={route} view={view} mmPerPx={1 / Math.max(pixelsPerUnit * zoom, 0.0001)} outlineOnly={routeOutline} />
    </g>}
    {board?.tracks.filter(track => track.net && (view.isVisible(track.layer) || view.focus === track.layer)).map((track, i) => <path key={`hit${i}`} d={track.d} fill="none" stroke="transparent" strokeWidth={Math.max(track.width, 8 / (pixelsPerUnit * zoom))} onClick={() => onNet(track.net)} />)}
    {parts.map(({ component, box }) => {
      const active = showSelection && (selected === component.ref || highlightedRefs.includes(component.ref))
      const label = labelVisible(view.labels, selected === component.ref, component.ref.length * fontSize * 0.65, box.width)
      const center = box.x + box.width / 2
      return <g key={component.ref} data-component-ref={component.ref} role="button" tabIndex={0} aria-label={`Select ${component.ref}`} className={`viewer-component${active ? ' selected' : ''}`} onClick={() => onSelect(component.ref)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(component.ref) } }}>
        <title>{component.ref}: {component.value}</title><rect className="layout-part-hit" x={box.x} y={box.y} width={box.width} height={box.height} /><rect className="layout-part-ring" x={box.x} y={box.y} width={box.width} height={box.height} vectorEffect="non-scaling-stroke" />
        {partPads.get(component.ref)?.map((pad, i) => <path key={i} d={pad.d} fill="transparent" aria-hidden="true"><title>{component.ref} pin {pad.number}: {pad.net}</title></path>)}
        {label && <text className="layout-part-label" x={center} y={box.y + box.height / 2} style={{ fontSize }} textAnchor="middle" dominantBaseline="central" transform={view.flipped ? `translate(${2 * center} 0) scale(-1 1)` : undefined}>{component.ref}</text>}
      </g>
    })}
  </>
})
export function LayoutCanvas(props: CanvasProps) {
  const { assets, view, zoom } = props
  const svg = useRef<SVGSVGElement>(null), root = useRef<SVGGElement>(null)
  const [size, setSize] = useState({ width: 0, height: 0 })
  const [preview, setPreview] = useState<Point>()
  useEffect(() => {
    const element = svg.current
    if (!element || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(entries => { const rect = entries[0].contentRect; setSize({ width: rect.width, height: rect.height }) })
    observer.observe(element)
    return () => observer.disconnect()
  }, [])
  const pixelsPerUnit = Math.min(size.width / assets.viewBox[2], size.height / assets.viewBox[3]) || 1
  const candidates = useMemo(() => [...(assets.board?.pads ?? []), ...(assets.board?.vias ?? [])].map(({ x, y }) => ({ x, y })), [assets.board])
  const position = (event: React.MouseEvent<SVGRectElement>): Point | undefined => {
    const matrix = root.current?.getScreenCTM()
    if (!matrix) return undefined
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse())
    let result = snapPoint({ x: point.x, y: point.y }, candidates, pixelsPerUnit * zoom)
    if (event.shiftKey && view.points.length === 1) {
      const start = view.points[0]
      result = Math.abs(result.x - start.x) >= Math.abs(result.y - start.y) ? { x: result.x, y: start.y } : { x: start.x, y: result.y }
    }
    return result
  }
  const points = view.points.length === 1 && preview ? [...view.points, preview] : view.points
  const [x, y, width, height] = assets.viewBox
  return <svg ref={svg} className="layout-canvas" role="group" aria-label="Interactive KiCad PCB render" aria-describedby={props.describedBy} viewBox={assets.viewBox.join(' ')}>
    <g ref={root} transform={mirror(assets.viewBox, view.flipped)}>
      <Drawing {...props} pixelsPerUnit={pixelsPerUnit} />
      {view.measuring && <>
        <g data-measure="true" className="layout-measure">
          {points.length === 2 && <line x1={points[0].x} y1={points[0].y} x2={points[1].x} y2={points[1].y} vectorEffect="non-scaling-stroke" />}
          {points.map((point, i) => <circle key={i} cx={point.x} cy={point.y} r={3 / (pixelsPerUnit * zoom)} vectorEffect="non-scaling-stroke" />)}
        </g>
        <rect x={x} y={y} width={width} height={height} fill="transparent"
          onPointerMove={event => setPreview(position(event))} onPointerLeave={() => setPreview(undefined)}
          onClick={event => { const point = position(event); if (point) view.addPoint(point) }} />
      </>}
    </g>
  </svg>
}
