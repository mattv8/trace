import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent, type PointerEvent } from 'react'
import { createPortal } from 'react-dom'
import { boardTracks, boardView, resultTracks, shownCopper, toScreen, type Size } from './boardView'
import { FieldCopper, FieldFlow } from './FieldCopper'
import { FieldMarks } from './FieldMarks'
import { padKey, spotAt } from './boardMarks'
import { copperNetAt } from './copperNet'
import { FieldPadActions, type GeneratorTarget, type PadTarget } from './FieldPadActions'
import type { FieldPad, Point } from './fieldData'
import { pictureSummary, type FieldPicture } from './fieldPicture'
import type { Viewport } from './geometry'
import { LayoutCanvas, LayoutImages } from './LayoutCanvas'
import { isCopper } from './layoutView'
import type { Component, Project, RoutedPathResult } from './types'
import type { Assets } from './useLayerAssets'
import type { FieldView } from './useFieldView'
import { useNetChoice } from './useNetChoice'
import type { LayoutView } from './useLayoutView'
import { formatRevision } from './RevisionSelect'

/** Says that a result belongs to another revision than the one on screen. The history begins with the latest. */
export function olderNote(of: string, project: Pick<Project, 'revision' | 'history'> & { revision_created_at?: Project['revision_created_at'] }, isKicadHidden: boolean): string {
  const { revision, history } = project
  const isBefore = history.indexOf(of) > history.indexOf(revision)
  const fields = `Fields from ${formatRevision(project, of)}${isBefore ? ', before the latest design change.' : `. The design shown is ${formatRevision(project, revision)}.`}`
  return isKicadHidden ? `${fields} KiCad's model is hidden because it shows another revision.` : fields
}

const REACH_PX = 12
const TOUCH_REACH_PX = 22
const COPPER_REACH_PX = 4
const SUMMARY_DELAY_MS = 300
const NO_VIAS: never[] = []

export interface FieldTracesProps {
  noteHost?: HTMLElement | null
  field: FieldView
  picture: FieldPicture | null
  assets: Assets
  layout: LayoutView
  components: Component[]
  viewport: Viewport
  selected: string
  onSelect: (ref: string) => void
  /** Selects the part of a clicked pad without opening Inspect, which would move the board away from the pad's actions. */
  onMark: (ref: string) => void
  selectedNet: string
  /** The selected net if the person chose it, not a place. */
  chosenNet: string
  onNet: (net: string) => void
  highlightedRefs?: string[]
  showSelection: boolean
  canRun: boolean
  onConnectGenerator: (target: GeneratorTarget) => void
  /** The result belongs to another revision than KiCad's images. */
  isOlder: boolean
  /** What to say about that here, if the parent does not say it itself. */
  revisionNote?: string
  route?: RoutedPathResult | null
}

function useSize(element: React.RefObject<HTMLElement | null>): Size {
  const [size, setSize] = useState<Size>({ width: 0, height: 0 })
  useLayoutEffect(() => {
    const measure = () => {
      const { clientWidth: width, clientHeight: height } = element.current!
      setSize(before => before.width === width && before.height === height ? before : { width, height })
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(element.current!)
    return () => observer.disconnect()
  }, [element])
  return size
}

/** One sentence about the picture. It waits until the time rests, so nothing is spoken while it plays. */
function useSummary({ clock, peak }: FieldView, picture: FieldPicture | null): string {
  const [summary, setSummary] = useState('')
  useEffect(() => {
    if (!picture) { setSummary(''); return }
    let timer: ReturnType<typeof setTimeout>
    const later = () => {
      clearTimeout(timer)
      if (!clock.get().playing) timer = setTimeout(() => setSummary(`${pictureSummary(picture, peak ? null : clock.get())} The Places list has the details.`), SUMMARY_DELAY_MS)
    }
    later()
    const leave = clock.subscribe(later)
    return () => { leave(); clearTimeout(timer) }
  }, [clock, peak, picture])
  return summary
}

const isFieldPicture = (picture: FieldPicture | null) => picture?.quantity === 'magnetic-field' || picture?.quantity === 'electric-stress'

function noteFor(picture: FieldPicture | null, layers: string[]): string {
  if (!picture) return ''
  if (picture.missing === 'select-net') return 'Select a net to see its return path.'
  if (picture.missing) return 'Not in this result.'
  return !layers.length && !isFieldPicture(picture) ? 'Turn on a copper layer to see this result.' : ''
}

/** A result over KiCad's traces, for Layout and for the board in Lab. It fills a positioned canvas element. */
export function FieldTraces(props: FieldTracesProps) {
  const { field, picture, assets, layout, viewport, selectedNet, isOlder, revisionNote } = props
  const { clock, display } = field
  const data = field.shown?.data ?? null
  const stage = useRef<HTMLDivElement>(null)
  const size = useSize(stage)
  const summaryId = useId()
  const [target, setTarget] = useState<PadTarget | null>(null)
  const [hovered, setHovered] = useState<string | null>(null)
  const view = useMemo(() => boardView(size, assets.viewBox, viewport, layout.flipped), [size, assets.viewBox, viewport, layout.flipped])
  const summary = useSummary(field, picture)
  const visible = shownCopper(layout)
  const names = data?.header.layers.map(layer => layer.name) ?? []
  // Without KiCad's images of that revision there are no rows to hide a layer with.
  const layers = isOlder || !layout.layers.some(layer => isCopper(layer.name)) ? layout.flipped ? names : [...names].reverse() : visible.filter(name => names.includes(name))
  const board = isOlder ? undefined : assets.board
  // Clicks and Measure must not find the copper of another revision. The frame stays.
  const targets = useMemo(() => isOlder ? { ...assets, board: undefined } : assets, [assets, isOlder])
  const tracks = useMemo(() => board ? boardTracks(board) : resultTracks(data?.header.impedance ?? []), [board, data])
  const drawn = picture && !picture.missing ? picture : null
  const style: CSSProperties = { transform: `translate(${viewport.x}px, ${viewport.y}px) scale(${viewport.zoom})` }
  const note = noteFor(picture, layers)
  const { chooseNet, clearNote, note: netNote } = useNetChoice({ components: props.components, onNet: props.onNet, scope: data })
  const flows = !!drawn && display.flow && !field.peak && drawn.quantity !== 'impedance' && drawn.quantity !== 'electric-stress'
  const notes = (revisionNote || note || netNote) && <div className="field-note">
    {revisionNote && <p className="banner" data-tone="info">{revisionNote}</p>}
    {note && <p className="banner" data-tone="info">{note}</p>}
    {netNote && <p className="banner" data-tone="info" role="status">{netNote}</p>}
  </div>

  useEffect(() => { setTarget(null) }, [data])

  function spotUnder(event: MouseEvent<HTMLElement>, pads: FieldPad[]) {
    const rect = stage.current!.getBoundingClientRect()
    const isTouch = (event.nativeEvent as globalThis.PointerEvent).pointerType === 'touch'
    return { rect, ...spotAt(pads, view, [event.clientX - rect.left, event.clientY - rect.top], isTouch ? TOUCH_REACH_PX : REACH_PX) }
  }
  function markPad(event: PointerEvent<HTMLElement>) {
    if (event.pointerType === 'touch') return
    const pad = data && !layout.measuring && !event.buttons ? spotUnder(event, data.header.pads).pad : null
    setHovered(pad && padKey(pad))
  }
  /** KiCad's board has its own click targets. Without it, the copper of the result tells the net. */
  function netUnder(event: MouseEvent<HTMLElement>, at: Point): string | null {
    if (board || !isBeside(event.target)) return null
    return copperNetAt(data!.copper, [...layers].reverse(), at, COPPER_REACH_PX / view.scale)
  }
  function openActions(event: MouseEvent<HTMLElement>) {
    clearNote()
    if (!data || layout.measuring) return
    const { rect, pad, at } = spotUnder(event, data.header.pads)
    const spot = isFieldPicture(drawn) ? { spot: [...at, drawn!.heightMm ?? 0] as [number, number, number] } : {}
    if (pad) {
      event.stopPropagation()
      const [x, y] = toScreen(view, pad.at_mm)
      props.onMark(pad.ref)
      setTarget({ ref: pad.ref, pad: pad.pad, net: pad.net, x: rect.left + x, y: rect.top + y, ...spot })
      return
    }
    const net = netUnder(event, at)
    if (net) chooseNet(net)
    else if (spot.spot && isBeside(event.target)) {
      setTarget({ ref: '', pad: '', net: '', x: event.clientX, y: event.clientY, ...spot })
    }
  }

  return <>
    {!isOlder && <div className="viewer-content" style={style}>
      <LayoutImages assets={assets} view={layout} selectedNet={selectedNet} opacity={drawn ? display.kicadOpacity : 1} pixelsPerMm={view.scale} />
    </div>}
    <div ref={stage} className="field-stage" data-field-stage>
      {size.width > 0 && drawn && <FieldCopper picture={drawn} view={view} clock={clock} peak={field.peak} layers={layers} focus={layout.focus} selectedNet={selectedNet} tracks={tracks} vias={board?.vias ?? NO_VIAS} />}
      {size.width > 0 && flows && <FieldFlow picture={drawn} view={view} clock={clock} layers={layers} tracks={tracks} />}
      {size.width > 0 && <FieldMarks field={field} picture={drawn} view={view} layers={layers} tracks={tracks} selected={props.selected} chosenNet={props.chosenNet} hovered={hovered} board={board} />}
    </div>
    <div className="viewer-content" style={style} onClickCapture={openActions} onPointerMove={markPad} onPointerLeave={() => setHovered(null)}>
      <LayoutCanvas assets={targets} view={layout} components={isOlder ? [] : props.components} selected={props.selected} selectedNet={selectedNet} highlightedRefs={props.highlightedRefs}
        showSelection={props.showSelection} zoom={viewport.zoom} onSelect={props.onSelect} onNet={props.onNet} marksOnly route={isOlder ? null : props.route} routeOutline={!!drawn} describedBy={summary ? summaryId : undefined} />
    </div>
    <p id={summaryId} className="sr-only">{summary}</p>
    {props.noteHost ? createPortal(notes, props.noteHost) : notes}
    {target && <FieldPadActions key={`${target.x} ${target.y}`} field={field} target={target} canRun={props.canRun} onClose={() => setTarget(null)} onConnectGenerator={props.onConnectGenerator} />}
  </>
}

const isBeside = (target: EventTarget) => target instanceof Element && target.matches('svg, .viewer-content')

