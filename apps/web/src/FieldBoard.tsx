import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent, type ReactNode, type Ref } from 'react'
import { createPortal } from 'react-dom'
import { BoardModel, type ModelControls } from './BoardModel'
import { boardTracks, resultTracks } from './boardView'
import { Icon } from './EditorShell'
import { fieldQuantities, type FieldQuantity } from './fieldApi'
import { FieldConnections } from './FieldConnections'
import { FieldPadActions, type GeneratorTarget, type PadTarget } from './FieldPadActions'
import { fieldResults, type FieldPicture } from './fieldPicture'
import { FieldPlaces } from './FieldPlaces'
import { FieldStrip } from './FieldStrip'
import { FieldTraces, olderNote } from './FieldTraces'
import { FieldValidity } from './FieldValidity'
import { DRAG_THRESHOLD_PX, zoomAt, type Viewport } from './geometry'
import type { BoardMode } from './labPart'
import { useTheme } from './theme'
import type { Project } from './types'
import { useFieldPicture } from './useFieldPicture'
import { useNetChoice } from './useNetChoice'
import { availableQuantities, type FieldView } from './useFieldView'
import { useLayerAssets } from './useLayerAssets'
import { withPlanes, type LayoutView } from './useLayoutView'
import { hasWebGl } from './webGl'
import './FieldBoard.css'

export interface FieldBoardProps {
  field: FieldView
  project: Project
  layout: LayoutView
  load: (jobId: string, file: string) => Promise<Blob>
  /** False unmounts the canvas and every id. */
  visible: boolean
  mode: BoardMode
  onMode: (mode: BoardMode) => void
  selected: string
  onSelect: (ref: string) => void
  selectedNet: string
  /** The selected net if the person chose it, not a place. */
  chosenNet: string
  onNet: (net: string) => void
  /** Selects the net of a chosen place. */
  onPlaceNet: (net: string) => void
  canRun: boolean
  onConnectGenerator: (target: GeneratorTarget) => void
  onOpen: (tab: 'PCB' | '3D') => void
  /** Shows the time limit beside Run bench, ready to be changed. */
  onChangeLimit: () => void
  /** Draws Places and Connections here. */
  placesHost: HTMLElement | null
  paneRef?: Ref<HTMLElement>
  /** A line above the legend. */
  statusLine?: ReactNode
}

const HOME: Viewport = { zoom: 1, x: 0, y: 0 }
const ZOOM_LIMITS = { min: 1, max: 40 }
const NO_WEBGL = '3D needs WebGL, which is not available here.'
const NO_RENDERS = 'No renders for this revision. Update renders is available from the top bar on the latest revision.'

export function FieldBoard(props: FieldBoardProps) {
  const { field, project, load, visible, mode, onMode, placesHost } = props
  const { resolved } = useTheme()
  const layout = useMemo(() => ({ ...withPlanes(props.layout), flipped: false, measuring: false }), [props.layout])
  const job = project.jobs.find(item => item.revision === project.revision && item.kind === 'preview' && item.files.length > 0)
  const assets = useLayerAssets({ project, jobId: visible ? job?.id : undefined, files: job?.files ?? [], view: layout, load, resolvedTheme: resolved })
  const isOlder = !!field.result && field.result.revision !== project.revision
  const canShowModel = hasWebGl()
  const shownMode = canShowModel ? mode : 'traces'
  const reason = useId()
  const picture = useFieldPicture(visible ? field : null, props.selectedNet)
  if (!visible) return null
  const [, , width, height] = assets.viewBox
  const available = field.shown?.data ? availableQuantities(field.shown.data) : fieldQuantities
  const openLabel = `Open in ${shownMode === 'model' ? '3D View' : 'Layout'}`
  const state = { field, project, layout, assets, isOlder, jobId: job?.id, picture }
  // The 3D board shows KiCad's model alone while a result cannot be drawn on it.
  const hidesKicad = !!job && (shownMode === 'traces' || !!picture && !picture.missing)
  return <section ref={props.paneRef} id="lab-bench-board" className="panel field-board" data-field-state={!field.result ? undefined : isOlder ? 'older' : field.state} aria-labelledby="lab-board-title">
    <div className="field-board-title">
      <h2 id="lab-board-title">Board</h2>
      <div id="lab-board-mode" className="segmented" role="group" aria-label="Board view">
        <button type="button" aria-pressed={shownMode === 'traces'} onClick={() => onMode('traces')}>Traces</button>
        <button type="button" aria-pressed={shownMode === 'model'} disabled={!canShowModel} aria-describedby={canShowModel ? undefined : reason} onClick={() => onMode('model')}>3D model</button>
      </div>
      <select id="field-name" className="field-board-quantity" aria-label="Visualization" value={field.quantity} onChange={event => field.setQuantity(event.target.value as FieldQuantity)}>
        {fieldQuantities.map(quantity => <option key={quantity} value={quantity} disabled={!available.includes(quantity)}>{fieldResults[quantity].name}</option>)}
      </select>
      <button id="lab-open-board" type="button" className="icon-btn" aria-label={openLabel} title={openLabel} onClick={() => props.onOpen(shownMode === 'model' ? '3D' : 'PCB')}>
        <Icon name={shownMode === 'model' ? '3D' : 'PCB'} /></button>
      {!canShowModel && <p id={reason} className="muted">{NO_WEBGL}</p>}
    </div>
    {isOlder && <p className="banner field-board-note" data-tone="info">{olderNote(field.result!.revision, project, hidesKicad)}</p>}
    {!job && !isOlder && shownMode === 'traces' && <p className="banner field-board-note" data-tone="info">{NO_RENDERS}</p>}
    <div className="field-board-canvas" style={{ '--board-aspect': width / height } as CSSProperties} data-resolved-theme={resolved} data-field-board-canvas>
      {shownMode === 'model' ? <ModelCanvas {...props} {...state} /> : <TracesCanvas {...props} {...state} />}
    </div>
    {props.statusLine != null && <div id="lab-field-status">{props.statusLine}</div>}
    <div className="field-board-strip"><FieldStrip field={field} tab="Lab" selectedNet={props.selectedNet} canRun={props.canRun} onOpenResults={() => {}} ground={shownMode === 'model' ? 'model' : 'canvas'} /></div>
    {placesHost && createPortal(<>
      <FieldPlaces field={field} selectedNet={props.selectedNet} onNet={props.onPlaceNet} />
      <FieldConnections field={field} canRun={props.canRun} />
      <FieldValidity field={field} canRun={props.canRun} changeLabel="Change" onChangeLimit={props.onChangeLimit} />
    </>, placesHost)}
  </section>
}

type CanvasProps = FieldBoardProps & { assets: ReturnType<typeof useLayerAssets>; isOlder: boolean; jobId: string | undefined; picture: FieldPicture | null }

/** Zoom with two fingers, a pinch or Ctrl and the wheel; the page keeps one finger and the plain wheel. */
function useBoardGestures(canvas: React.RefObject<HTMLDivElement | null>) {
  const [viewport, setViewport] = useState(HOME)
  const pointers = useRef(new Map<number, { x: number; y: number }>())
  const drag = useRef<{ x: number; y: number; moved: boolean } | null>(null)
  const wasDragged = useRef(false)

  const move = useCallback((change: (value: Viewport, rect: DOMRect) => Viewport) => setViewport(value => {
    const rect = canvas.current!.getBoundingClientRect()
    const next = change(value, rect)
    if (next.zoom <= ZOOM_LIMITS.min) return HOME
    const reachX = rect.width * next.zoom / 2, reachY = rect.height * next.zoom / 2
    return { ...next, x: Math.max(-reachX, Math.min(reachX, next.x)), y: Math.max(-reachY, Math.min(reachY, next.y)) }
  }), [canvas])
  const fromMiddle = (rect: DOMRect, x: number, y: number) => ({ x: x - rect.left - rect.width / 2, y: y - rect.top - rect.height / 2 })

  useEffect(() => {
    const element = canvas.current!
    const wheel = (event: WheelEvent) => {
      if (!event.ctrlKey && !event.metaKey) return
      event.preventDefault()
      move((value, rect) => zoomAt(value, Math.exp(-event.deltaY / 200), fromMiddle(rect, event.clientX, event.clientY), ZOOM_LIMITS))
    }
    // A second finger belongs to the board, so the page must not scroll with it.
    const touch = (event: TouchEvent) => { if (event.touches.length > 1) event.preventDefault() }
    element.addEventListener('wheel', wheel, { passive: false })
    element.addEventListener('touchstart', touch, { passive: false })
    element.addEventListener('touchmove', touch, { passive: false })
    return () => {
      element.removeEventListener('wheel', wheel)
      element.removeEventListener('touchstart', touch)
      element.removeEventListener('touchmove', touch)
    }
  }, [canvas, move])

  const release = (event: PointerEvent) => { pointers.current.delete(event.pointerId); if (!pointers.current.size) drag.current = null }
  const handlers = {
    onPointerDownCapture(event: PointerEvent) {
      if ((event.target as Element).closest('.popover')) return
      pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY })
      wasDragged.current = pointers.current.size > 1
      drag.current = event.pointerType === 'touch' ? null : { x: event.clientX, y: event.clientY, moved: false }
    },
    onPointerMoveCapture(event: PointerEvent) {
      const before = pointers.current.get(event.pointerId)
      if (!before) return
      const others = [...pointers.current].filter(([id]) => id !== event.pointerId).map(([, at]) => at)
      const now = { x: event.clientX, y: event.clientY }
      pointers.current.set(event.pointerId, now)
      if (others.length === 1) {
        const [other] = others
        const grown = Math.hypot(now.x - other.x, now.y - other.y) / Math.max(1, Math.hypot(before.x - other.x, before.y - other.y))
        wasDragged.current = true
        move((value, rect) => {
          const next = zoomAt(value, grown, fromMiddle(rect, (before.x + other.x) / 2, (before.y + other.y) / 2), ZOOM_LIMITS)
          return { ...next, x: next.x + (now.x - before.x) / 2, y: next.y + (now.y - before.y) / 2 }
        })
        return
      }
      const start = drag.current
      if (!start) return
      if (!start.moved && Math.hypot(now.x - start.x, now.y - start.y) < DRAG_THRESHOLD_PX) return
      start.moved = wasDragged.current = true
      if (viewport.zoom > 1) move(value => ({ ...value, x: value.x + now.x - before.x, y: value.y + now.y - before.y }))
    },
    onPointerUpCapture: release,
    onPointerCancelCapture: release,
    onPointerLeave: release,
    onClickCapture(event: React.MouseEvent) {
      if (!wasDragged.current) return
      wasDragged.current = false
      event.preventDefault()
      event.stopPropagation()
    },
    onDoubleClick: () => setViewport(HOME),
  }
  return { viewport, handlers }
}

function TracesCanvas({ field, project, layout, assets, isOlder, jobId, picture, selected, onSelect, selectedNet, chosenNet, onNet, canRun, onConnectGenerator }: CanvasProps) {
  const canvas = useRef<HTMLDivElement>(null)
  const { viewport, handlers } = useBoardGestures(canvas)
  return <div ref={canvas} className="viewer-canvas" data-zoomed={viewport.zoom > 1 || undefined} {...handlers}>
    <FieldTraces field={field} picture={picture} assets={assets} layout={layout} components={project.design.components} viewport={viewport} selected={selected} onSelect={onSelect} onMark={onSelect}
      selectedNet={selectedNet} chosenNet={chosenNet} onNet={onNet} showSelection canRun={canRun} onConnectGenerator={onConnectGenerator} isOlder={isOlder} />
    {!jobId && !picture && isOlder && <p className="viewer-notice">{NO_RENDERS}</p>}
  </div>
}

function ModelCanvas({ field, project, layout, load, assets, isOlder, jobId, selected, onSelect, selectedNet, chosenNet, onNet, canRun, onConnectGenerator }: CanvasProps) {
  const controls = useRef<ModelControls | null>(null)
  const data = field.shown?.data ?? null
  const [model, setModel] = useState<{ jobId: string; blob: Blob } | null>(null)
  const [problem, setProblem] = useState('')
  const [target, setTarget] = useState<PadTarget | null>(null)
  const tracks = useMemo(() => assets.board && !isOlder ? boardTracks(assets.board) : resultTracks(data?.header.impedance ?? []), [assets.board, data, isOlder])
  useEffect(() => {
    if (!jobId) { setProblem(NO_RENDERS); return }
    let active = true
    setProblem('')
    load(jobId, 'board.glb').then(blob => { if (active) setModel({ jobId, blob }) })
      .catch(error => { if (active) setProblem(error instanceof Error ? error.message : 'Unable to load the model') })
    return () => { active = false }
  }, [jobId, load])
  useLayoutEffect(() => { setTarget(null) }, [data])
  const { chooseNet, clearNote, note } = useNetChoice({ components: project.design.components, onNet, scope: data })
  return <div className="viewer-canvas field-board-model" onClickCapture={clearNote}>
    {model && model.jobId === jobId && !problem && <BoardModel blob={model.blob} board={isOlder ? undefined : assets.board} onError={setProblem} controlsRef={controls} field={field} tab="Lab" selected={selected} selectedNet={selectedNet} chosenNet={chosenNet} vias={isOlder ? undefined : assets.board?.vias} onNet={chooseNet} onSelect={onSelect}
      onPad={pad => { if (pad.ref) onSelect(pad.ref); setTarget(pad) }} isCopperShown={layout.isVisible} focus={layout.focus} tracks={tracks} isModelHidden={isOlder} />}
    {!model && !problem && <div className="empty-state viewer-loading" role="status">Loading the 3D model…</div>}
    {problem && <p className="viewer-notice" role="status">{problem}</p>}
    {note && <div className="field-note"><p className="banner" data-tone="info" role="status">{note}</p></div>}
    {target && <FieldPadActions key={`${target.x} ${target.y}`} field={field} target={target} canRun={canRun} onClose={() => setTarget(null)} onConnectGenerator={onConnectGenerator} />}
  </div>
}
