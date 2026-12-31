import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { BoardModel, type ModelControls } from './BoardModel'
import { CanvasLayers } from './CanvasLayers'
import { Icon } from './EditorShell'
import { formatRevision } from './RevisionSelect'
import { FieldStrip } from './FieldStrip'
import { FieldPadActions, type GeneratorTarget, type PadTarget } from './FieldPadActions'
import { boardTracks, boardView, needsFocus, resultTracks, toScreen } from './boardView'
import { FieldTraces, olderNote } from './FieldTraces'
import { hasResults, type FieldView } from './useFieldView'
import { useFieldPicture } from './useFieldPicture'
import { useNetChoice } from './useNetChoice'
import { DRAG_THRESHOLD_PX, fitToRegion, linkedNets, zoomAt, type Insets, type Viewport } from './geometry'
import { LayoutCanvas, useLayerAssets } from './LayoutCanvas'
import { withPlanes, type LayoutView } from './useLayoutView'
import { MetaRow } from './MetaRow'
import { useTheme } from './theme'
import type { Project, RoutedPathResult } from './types'
import { RoutePair, routeTone, routeWord } from './routedPathUi'
import { needsRender, type RenderState } from './renderStatus'
import './viewer.css'

interface Props {
  tab: string
  project: Project
  selected: string
  onSelect: (ref: string) => void
  /** Selects a part without opening Inspect. */
  onMark?: (ref: string) => void
  load: (jobId: string, file: string) => Promise<Blob>
  highlightedRefs?: string[]
  objectsOpen?: boolean
  layersOpen?: boolean
  onToggleObjects?: () => void
  onToggleLayers?: () => void
  onCloseLayers?: () => void
  onLayersAvailableChange?: (available: boolean) => void
  onOpenLab?: () => void
  onOpenSimulation?: () => void
  layout: LayoutView
  latest: boolean
  selectedNet: string
  /** The selected net if the person chose it, not a place. */
  chosenNet: string
  onNet: (net: string) => void
  field?: FieldView
  canRun?: boolean
  renderState?: RenderState
  renderStarting?: boolean
  unreachable?: boolean
  onUpdateRenders?: () => void
  onConnectGenerator?: (target: GeneratorTarget) => void
  /** Opens Visualization in the inspector, where the result is chosen. */
  onOpenResults?: () => void
  /** The route the person chose to show on Layout. */
  route?: RoutedPathResult | null
  /** Whether the Inspector is open. On phones the route hint shows regardless. */
  inspectorOpen?: boolean
  onRouteDetails?: () => void
  onClearRoute?: () => void
}

const cameras = [{ id: 'camera-top', label: 'Top', from: 'top' }, { id: 'camera-bottom', label: 'Bottom', from: 'bottom' }, { id: 'camera-3d', label: '3D', from: 'corner' }] as const

const zoomLimits = (tab: string) => ({ min: 0.25, max: tab === 'PCB' ? 40 : 8 })
/** A chosen place keeps this distance from the edges of the free canvas. */
const PLACE_MARGIN_PX = 32
const homeViewport: Viewport = { zoom: 1, x: 0, y: 0 }
const renderPills = {
  outdated: { text: 'Render out of date', tone: 'warning', updating: false },
  missing: { text: 'No render yet', tone: 'warning', updating: false },
  failed: { text: 'Render failed', tone: 'fail', updating: false },
  queued: { text: 'Queued', tone: 'info', updating: true },
  running: { text: 'Rendering', tone: 'info', updating: true },
} as const

export function routeAnnouncement(previous: { route: RoutedPathResult | null; name: string; revision: string }, current: { route: RoutedPathResult | null; name: string; revision: string; selectedNet: string }): string | null {
  if (current.route && current.route !== previous.route) return `Showing route ${current.route.from_pad} to ${current.route.to_pad} on Layout`
  if (!current.route && previous.route && !current.selectedNet && current.name === previous.name && current.revision === previous.revision) return 'Route cleared'
  return null
}

export function overlayInsets(canvas: DOMRect): Insets {
  const insets: Insets = { top: 0, right: 0, bottom: 0, left: 0 }
  for (const id of ['drawers', 'inspector', 'zoom-controls', 'canvas-layers']) {
    const overlay = document.getElementById(id)?.getBoundingClientRect()
    if (!overlay || overlay.right <= canvas.left || overlay.left >= canvas.right || overlay.bottom <= canvas.top || overlay.top >= canvas.bottom) continue
    const coversFullWidth = overlay.width > canvas.width * 0.7
    if (id === 'zoom-controls' || coversFullWidth || id === 'canvas-layers' && window.matchMedia?.('(max-width: 719px)').matches) insets.bottom = Math.max(insets.bottom, canvas.bottom - overlay.top)
    else if (id === 'canvas-layers') insets.right = Math.max(insets.right, canvas.right - overlay.left)
    else if (overlay.left <= canvas.left + canvas.width / 2) insets.left = Math.max(insets.left, overlay.right - canvas.left)
    else insets.right = Math.max(insets.right, canvas.right - overlay.left)
  }
  return insets
}

export default function Viewer({ tab, project, selected, onSelect, onMark = onSelect, selectedNet, chosenNet, onNet, layout: savedLayout, latest, load, highlightedRefs = [], objectsOpen = false, layersOpen = false, onToggleObjects, onToggleLayers, onCloseLayers, onLayersAvailableChange, onOpenLab, onOpenSimulation, field, canRun = false, renderState, renderStarting = false, unreachable = false, onUpdateRenders, onConnectGenerator, onOpenResults, route = null, inspectorOpen = false, onRouteDetails, onClearRoute }: Props) {
  const [topNoteHost, setTopNoteHost] = useState<HTMLDivElement | null>(null)
  const [phone, setPhone] = useState(() => typeof window !== 'undefined' && !!window.matchMedia?.('(max-width: 719px)').matches)
  useEffect(() => {
    const media = window.matchMedia('(max-width: 719px)')
    const update = () => setPhone(media.matches)
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])
  const { resolved } = useTheme()
  const job = project.jobs.find(item => item.revision === project.revision && item.kind === 'preview' && item.files.length > 0)
  const fieldTab = tab === 'PCB' || tab === '3D' ? tab : null
  const offersResults = !!field && !!fieldTab && hasResults(field)
  const showsResults = offersResults && field.shownIn(fieldTab)
  const layout = useMemo(() => showsResults ? withPlanes(savedLayout) : savedLayout, [showsResults, savedLayout])
  const layered = tab === 'PCB' && layout.layers.length > 0
  // Once opened, keep the layers loaded so returning to Layout does not flash empty.
  const layoutOpened = useRef(false)
  if (layered) layoutOpened.current = true
  const layers = useLayerAssets({ project, jobId: layoutOpened.current || showsResults ? job?.id : undefined, files: job?.files ?? [], view: layout, load, resolvedTheme: resolved })
  const isOlder = showsResults && field.result!.revision !== project.revision
  // A result brings its own copper, so it needs no renders.
  const hasTraces = tab === 'PCB' && showsResults && !!field.shown?.data
  const picture = useFieldPicture(hasTraces || isOlder ? field : null, selectedNet)
  const [padTarget, setPadTarget] = useState<PadTarget | null>(null)
  useEffect(() => { setPadTarget(null) }, [tab, field?.shown?.data])
  const modelNets = useNetChoice({ components: project.design.components, onNet, scope: `${tab} ${field?.result?.id}` })
  const board = layers.board
  const fieldData = field?.shown?.data
  const tracks = useMemo(() => board && !isOlder ? boardTracks(board) : resultTracks(fieldData?.header.impedance ?? []), [board, fieldData, isOlder])
  const [failedModel, setFailedModel] = useState<{ key: string; message: string }>()
  const modelKey = `${project.name}:${project.revision}:${job?.id ?? ''}`
  const failModel = useCallback((message: string) => setFailedModel({ key: modelKey, message }), [modelKey])
  const modelFailed = failedModel?.key === modelKey
  const preferred = tab === 'Schematic' ? 'schematic.svg' : tab === '3D' ? 'board.glb' : undefined
  const file = preferred && job?.files.includes(preferred) && !(tab === '3D' && modelFailed) ? preferred : tab === '3D' && job?.files.includes('top.png') ? 'top.png' : undefined
  const [asset, setAsset] = useState<{ key: string; blob: Blob; url: string }>()
  const [error, setError] = useState('')
  const [viewports, setViewports] = useState<Record<string, Viewport>>({})
  const viewportKey = `${project.name}:${tab}`
  const viewport = viewports[viewportKey] ?? homeViewport
  const setViewport = useCallback((next: Viewport | ((value: Viewport) => Viewport)) => setViewports(all => ({
    ...all, [viewportKey]: typeof next === 'function' ? next(all[viewportKey] ?? homeViewport) : next,
  })), [viewportKey])
  const { zoom } = viewport
  const [showNets, setShowNets] = useState(true)
  const [showRefs, setShowRefs] = useState(true)
  const [showSelection, setShowSelection] = useState(true)
  const drag = useRef<{ id: number; x: number; y: number; panX: number; panY: number; active: boolean } | null>(null)
  const pointers = useRef(new Map<number, { x: number; y: number }>())
  const pinch = useRef<{ distance: number; x: number; y: number } | null>(null)
  const suppressClick = useRef(false)
  const canvasRef = useRef<HTMLDivElement>(null)
  const effectiveRenderState = latest && renderState ? renderStarting && needsRender(renderState) ? 'queued' : renderState : null
  const pill = effectiveRenderState && effectiveRenderState in renderPills ? renderPills[effectiveRenderState as keyof typeof renderPills] : null
  const renderButtonFocused = useRef(false)
  const hadRenderButton = useRef(!!pill && canRun && !!onUpdateRenders)
  const hasRenderButton = !!pill && canRun && !!onUpdateRenders
  useLayoutEffect(() => {
    if (hadRenderButton.current && !hasRenderButton && renderButtonFocused.current) {
      if (document.activeElement === document.body || !document.activeElement) canvasRef.current?.closest('.viewer-stage')?.querySelector<HTMLElement>('#zoom-controls button')?.focus()
      renderButtonFocused.current = false
    }
    hadRenderButton.current = hasRenderButton
  }, [hasRenderButton])
  const hintRef = useRef<HTMLDivElement>(null)
  const modelControls = useRef<ModelControls | null>(null)
  const key = `${project.name}:${project.revision}:${job?.id ?? ''}:${file ?? ''}`
  const nets = useMemo(() => linkedNets(project.design.components), [project.design.components])
  const movedViews = useRef(new Set<string>())
  const moveViewport = useCallback((next: (value: Viewport) => Viewport) => { movedViews.current.add(viewportKey); setViewport(next) }, [setViewport, viewportKey])
  const limits = zoomLimits(tab)
  const [announcement, setAnnouncement] = useState('')
  const previous = useRef({ focus: layout.focus, preset: layout.preset, points: layout.points.length })

  useEffect(() => {
    let active = true
    let url = ''
    setAsset(undefined); setError('')
    if (job && file) load(job.id, file).then(blob => {
      if (!active) return
      url = URL.createObjectURL(blob)
      setAsset({ key, blob, url })
    }).catch(reason => {
      if (!active) return
      const message = reason instanceof Error ? reason.message : 'Unable to load artifact'
      if (file === 'board.glb') failModel(message)
      else setError(message)
    })
    return () => { active = false; if (url) URL.revokeObjectURL(url) }
  }, [key, load, failModel])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const wheel = (event: WheelEvent) => {
      if (tab === '3D' && modelControls.current) return
      event.preventDefault()
      const rect = canvas.getBoundingClientRect()
      const point = { x: event.clientX - rect.left - rect.width / 2, y: event.clientY - rect.top - rect.height / 2 }
      moveViewport(value => zoomAt(value, event.deltaY < 0 ? 1.1 : 1 / 1.1, point, zoomLimits(tab)))
    }
    canvas.addEventListener('wheel', wheel, { passive: false })
    return () => canvas.removeEventListener('wheel', wheel)
  }, [tab, moveViewport])

  // A route is announced once when it is shown, and once when it is cleared. A net choice clears it too, but says nothing.
  const previousRoute = useRef({ route: null as RoutedPathResult | null, name: project.name, revision: project.revision })
  useEffect(() => {
    const was = previousRoute.current
    previousRoute.current = { route, name: project.name, revision: project.revision }
    const message = routeAnnouncement(was, { route, name: project.name, revision: project.revision, selectedNet })
    if (message) setAnnouncement(message)
  }, [route, selectedNet, project.name, project.revision])

  // A shown route moves the board only when it is out of view.
  useEffect(() => {
    const canvas = canvasRef.current
    const group = canvas?.querySelector<SVGGElement>('[data-route-highlight="true"]')
    if (!canvas || !group || !route) return
    const rect = canvas.getBoundingClientRect(), bounds = group.getBoundingClientRect(), insets = overlayInsets(rect)
    if (bounds.width === 0 && bounds.height === 0) return
    const left = rect.left + insets.left, right = rect.right - insets.right
    const top = rect.top + insets.top, bottom = rect.bottom - insets.bottom
    if (bounds.left >= left && bounds.right <= right && bounds.top >= top && bounds.bottom <= bottom) return
    moveViewport(value => ({
      ...value,
      x: value.x + (left + right - bounds.left - bounds.right) / 2,
      y: value.y + (top + bottom - bounds.top - bounds.bottom) / 2,
    }))
  }, [route, layered, moveViewport])

  useEffect(() => {
    const old = previous.current
    const presetApplied = layout.preset && layout.preset !== old.preset
    if (layout.focus && layout.focus !== old.focus) setAnnouncement(`Focused ${layout.focus}, other layers dimmed`)
    else if (old.focus && !layout.focus && !presetApplied) setAnnouncement('Focus ended')
    else if (layout.preset && presetApplied) setAnnouncement(`${layout.preset[0].toUpperCase()}${layout.preset.slice(1)} layers shown`)
    else if (layout.points.length === 2 && old.points !== 2) {
      const [a, b] = layout.points
      setAnnouncement(`Distance ${Math.hypot(b.x - a.x, b.y - a.y).toFixed(2)} mm`)
    }
    previous.current = { focus: layout.focus, preset: layout.preset, points: layout.points.length }
  }, [layout.focus, layout.preset, layout.points])

  useEffect(() => {
    if (!selected || !layered) return
    const canvas = canvasRef.current
    const part = canvas?.querySelector<SVGGElement>(`[data-component-ref="${CSS.escape(selected)}"]`)
    if (!canvas || !part) return
    const rect = canvas.getBoundingClientRect(), bounds = part.getBoundingClientRect(), insets = overlayInsets(rect)
    const left = rect.left + insets.left, right = rect.right - insets.right
    const top = rect.top + insets.top, bottom = rect.bottom - insets.bottom
    if (bounds.left >= left && bounds.right <= right && bounds.top >= top && bounds.bottom <= bottom) return
    moveViewport(value => ({
      ...value,
      x: value.x + (left + right - bounds.left - bounds.right) / 2,
      y: value.y + (top + bottom - bounds.top - bounds.bottom) / 2,
    }))
  }, [selected, layered, moveViewport])

  const place = hasTraces && field.isPlaceChosen ? field.shown!.data!.header.places.find(item => item.id === field.place) : undefined
  const visitedPlace = useRef<typeof place>(undefined)
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas || !place || visitedPlace.current === place) return
    visitedPlace.current = place
    if (needsFocus(place, layout)) layout.toggleFocus(place.layer)
    const rect = canvas.getBoundingClientRect(), insets = overlayInsets(rect)
    setViewport(value => {
      const [x, y] = toScreen(boardView(rect, layers.viewBox, value, layout.flipped), place.at_mm)
      const left = insets.left + PLACE_MARGIN_PX, right = rect.width - insets.right - PLACE_MARGIN_PX
      const top = insets.top + PLACE_MARGIN_PX, bottom = rect.height - insets.bottom - PLACE_MARGIN_PX
      if (x >= left && x <= right && y >= top && y <= bottom) return value
      return { ...value, x: value.x + (left + right) / 2 - x, y: value.y + (top + bottom) / 2 - y }
    })
  }, [place])

  const shownStates = layered ? layout.layers.filter(layer => layout.isVisible(layer.name)).map(layer => layers.states[layer.name]?.status) : []
  const layersPending = shownStates.length > 0 && shownStates.every(status => status === 'loading' || status === 'idle')
  const layersFailed = shownStates.length > 0 && shownStates.every(status => status === 'failed')
  // The route hint stands in for the Inspector where it is closed, and always on phones, where Inspect is a sheet.
  const routeHint = layered && !!route && (!inspectorOpen || phone)
  const hintVisible = layered && (layout.measuring || !!layout.focus || routeHint)
  // Runs after every render because App owns the panels that can cover the hint.
  useLayoutEffect(() => {
    const canvas = canvasRef.current?.getBoundingClientRect(), hint = hintRef.current
    if (!canvas || !hint) return
    const insets = overlayInsets(canvas)
    hint.style.left = `${(insets.left + canvas.width - insets.right) / 2}px`
    hint.style.bottom = `${insets.bottom}px`
    hint.style.maxWidth = `${canvas.width - insets.left - insets.right}px`
  })

  // Panels at the lower edge of the workspace belong to App and must stay clear of the strip, whatever its height.
  useLayoutEffect(() => {
    const root = document.getElementById('workspace'), strip = document.getElementById('field-strip')
    if (!root || !strip) return
    const measure = () => root.style.setProperty('--field-strip-height', `${strip.offsetHeight}px`)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(strip)
    return () => { observer.disconnect(); root.style.removeProperty('--field-strip-height') }
  }, [fieldTab, offersResults, showsResults])

  const showAsset = asset?.key === key && !error
  const isBare = hasTraces && !layered
  const fallback = !layered && !hasTraces && !showAsset && (!file || !!error)
  const hasGlb = tab === '3D' && showAsset && file === 'board.glb'
  const hasLayersControl = tab === 'Schematic' ? fallback : tab === 'PCB' ? layered || offersResults || fallback : tab === '3D'
  useEffect(() => {
    onLayersAvailableChange?.(hasLayersControl)
    if (!hasLayersControl && layersOpen) onCloseLayers?.()
  }, [hasLayersControl, layersOpen, onLayersAvailableChange, onCloseLayers])
  const width = Math.max(project.design.width || 0, 1), height = Math.max(project.design.height || 0, 1)
  const missingRenders = job ? 'No render available for this view.' : latest ? 'No renders for this revision.' : 'No renders for this revision. Return to the latest revision to update renders.'
  const kicadSource = isBare ? [] : layered ? ['KiCad render', ...(layers.adapted ? ['colours adapted for light mode'] : []), ...(layout.flipped ? ['Bottom view, mirrored'] : [])] : showAsset ? [file === 'board.glb' ? 'KiCad 3D render' : file === 'top.png' ? 'KiCad top image' : 'KiCad render'] : fallback ? ['Design diagram', 'not a KiCad render'] : ['Loading render…']
  const drawsResults = hasTraces || showsResults && showAsset && file === 'board.glb'
  const hidesKicad = tab === '3D' ? drawsResults && !!picture && !picture.missing : hasTraces && layered
  const revisionNote = isOlder ? olderNote(field.result!.revision, project, hidesKicad) : undefined
  const source = [...(drawsResults && isOlder ? [] : kicadSource), ...(field?.shown?.data && drawsResults ? ['Calculated, not measured', ...(field.shown.data.header.stack.assumed ? ['Stack assumed'] : [])] : [])]
  const componentClass = (ref: string) => ['viewer-component', showSelection && (selected === ref || highlightedRefs.includes(ref)) && 'selected', showSelection && (selected || highlightedRefs.length > 0) && selected !== ref && !highlightedRefs.includes(ref) && 'dimmed'].filter(Boolean).join(' ')
  const fit = () => {
    if (tab === '3D' && modelControls.current) { modelControls.current.fit(); return }
    const canvas = canvasRef.current
    if (!canvas) return
    const rect = canvas.getBoundingClientRect()
    const image = canvas.querySelector<HTMLImageElement>('.viewer-content img')
    const aspect = layered ? layers.viewBox[2] / layers.viewBox[3] : image?.naturalWidth ? image.naturalWidth / image.naturalHeight : width / height
    movedViews.current.delete(viewportKey)
    setViewport(fitToRegion({ width: rect.width, height: rect.height }, aspect, overlayInsets(rect)))
  }
  // Below 1024px the panels cover the canvas, so keep an untouched board inside what is left.
  useEffect(() => {
    if (layered && !movedViews.current.has(viewportKey) && window.matchMedia('(max-width: 1023px)').matches) fit()
  }, [layersOpen, objectsOpen, layered, viewportKey])
  const changeZoom = (factor: number) => {
    if (tab === '3D' && modelControls.current) modelControls.current.zoom(factor)
    else moveViewport(value => zoomAt(value, factor, { x: 0, y: 0 }, limits))
  }
  const toggleMeasure = () => layout.measuring ? layout.stopMeasure() : layout.startMeasure()
  const distance = layout.points.length === 2 ? { x: Math.abs(layout.points[1].x - layout.points[0].x), y: Math.abs(layout.points[1].y - layout.points[0].y) } : null

  return <section className="trace-viewer" data-viewer={tab.toLowerCase()} data-resolved-theme={resolved} data-field-state={!offersResults ? undefined : !showsResults ? 'off' : isOlder ? 'older' : field.state} aria-label={`${tab} viewer`}>
    {isBare && !isOlder && <p className="banner field-board-note" data-tone="info">{missingRenders}</p>}
    <div className="viewer-stage" data-viewer-stage>
    <div ref={canvasRef} className="viewer-canvas" data-viewer-canvas={tab.toLowerCase()} tabIndex={-1} style={{ touchAction: layered || zoom !== 1 ? 'none' : 'pan-y' }}
      onPointerDownCapture={event => {
        if (tab === '3D' && modelControls.current || (event.target as Element).closest('.popover, #viewer-render-update, #model-hidden-note')) return
        pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY })
        if (pointers.current.size === 2) {
          const [a, b] = [...pointers.current.values()]
          pinch.current = { distance: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
          drag.current = null; suppressClick.current = true
        } else if (event.button === 0 || event.button === 1) {
          suppressClick.current = false
          drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY, panX: viewport.x, panY: viewport.y, active: false }
        }
      }}
      onPointerMoveCapture={event => {
        if (!pointers.current.has(event.pointerId)) return
        pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY })
        if (pinch.current && pointers.current.size === 2) {
          const [a, b] = [...pointers.current.values()], old = pinch.current
          const distance = Math.hypot(a.x - b.x, a.y - b.y), x = (a.x + b.x) / 2, y = (a.y + b.y) / 2
          const rect = event.currentTarget.getBoundingClientRect()
          moveViewport(value => { const next = zoomAt(value, distance / old.distance, { x: old.x - rect.left - rect.width / 2, y: old.y - rect.top - rect.height / 2 }, limits); return { ...next, x: next.x + x - old.x, y: next.y + y - old.y } })
          pinch.current = { distance, x, y }; return
        }
        const start = drag.current
        if (!start || start.id !== event.pointerId || !layered && event.pointerType === 'touch' && zoom === 1) return
        const dx = event.clientX - start.x, dy = event.clientY - start.y
        if (!start.active && Math.hypot(dx, dy) >= DRAG_THRESHOLD_PX) { start.active = true; suppressClick.current = true; event.currentTarget.setPointerCapture(event.pointerId) }
        if (start.active) moveViewport(value => ({ ...value, x: start.panX + dx, y: start.panY + dy }))
      }}
      onPointerUpCapture={event => { pointers.current.delete(event.pointerId); pinch.current = null; drag.current = null }}
      onPointerCancelCapture={event => { pointers.current.delete(event.pointerId); pinch.current = null; drag.current = null }}
      onClickCapture={event => { modelNets.clearNote(); if (suppressClick.current) { event.preventDefault(); event.stopPropagation(); suppressClick.current = false } }}>
      {hasTraces ? <FieldTraces noteHost={topNoteHost} field={field} picture={picture} assets={layers} layout={layout} components={project.design.components} viewport={viewport} selected={selected} onSelect={onSelect} onMark={onMark} selectedNet={selectedNet} chosenNet={chosenNet} onNet={onNet} route={route}
        highlightedRefs={highlightedRefs} showSelection={showSelection} canRun={canRun} onConnectGenerator={onConnectGenerator!} isOlder={isOlder} revisionNote={revisionNote} />
      : <div className="viewer-content" style={{ transform: `translate(${viewport.x}px, ${viewport.y}px) scale(${zoom})` }}>
        {layered ? <LayoutCanvas assets={layers} view={layout} components={project.design.components} selected={selected} selectedNet={selectedNet} route={route} highlightedRefs={highlightedRefs} showSelection={showSelection} zoom={zoom} onSelect={onSelect} onNet={onNet} /> : showAsset && file === 'board.glb' ? <BoardModel blob={asset.blob} onError={failModel} controlsRef={modelControls} field={field} tab="3D" selected={selected} selectedNet={selectedNet} chosenNet={chosenNet} vias={isOlder ? undefined : board?.vias} onNet={modelNets.chooseNet} onSelect={onSelect} onPad={pad => { if (pad.ref) onMark(pad.ref); setPadTarget(pad) }}
          isCopperShown={layout.isVisible} focus={layout.focus} tracks={tracks} isModelHidden={isOlder} /> : showAsset ? <img src={asset.url} alt={`${tab} KiCad render`} draggable={false} onError={() => setError('Unable to display render')} /> : fallback ? <svg viewBox={`${-width * 0.12} ${-height * 0.12} ${width * 1.24} ${height * 1.24}`} role="img" aria-label="Interactive design placement and net diagram">
          <rect x="0" y="0" width={width} height={height} className="viewer-board" />
          {showNets && nets.map(({ net, from, to }, index) => <line key={`${net}:${from.ref}:${to.ref}:${index}`} x1={from.x} y1={from.y} x2={to.x} y2={to.y} className="viewer-net"><title>{net}</title></line>)}
          {project.design.components.map(component => <g key={component.ref} data-component-ref={component.ref} role="button" tabIndex={0} aria-label={`Select ${component.ref}`} onClick={() => onSelect(component.ref)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(component.ref) } }} className={componentClass(component.ref)} transform={`translate(${component.x} ${component.y})`}><circle r={Math.max(width, height) * 0.018} />{showRefs && <text y={-Math.max(width, height) * 0.026}>{component.ref}</text>}<title>{`${component.ref}: ${component.value}`}</title></g>)}
        </svg> : null}
      </div>}
      {layersPending && <div className="empty-state viewer-loading" role="status">Loading render…</div>}
      {layersFailed && <p className="viewer-notice" role="status">Could not load the board layers. Retry them in Layers.</p>}
      {!layered && !hasTraces && !showAsset && !fallback && <div className="empty-state viewer-loading" role="status">Loading render…</div>}
      {hasGlb && !showsResults && field && !field.display.board && !field.display.components && <div id="model-hidden-note" className="model-hidden-note">Board and components are hidden.<button id="model-show-both" type="button" className="btn" data-variant="secondary" onClick={() => field.setDisplay({ board: true, components: true })}>Show both</button></div>}
      <div className="canvas-top-stack">
      <div id="canvas-status" className="canvas-status">
      {pill && (hasRenderButton ? <button id="viewer-render-update" type="button" className="render-update viewer-render-update"
        data-viewer-render-update={effectiveRenderState} data-rendering={pill.updating ? 'true' : undefined}
        aria-disabled={pill.updating || unreachable}
        aria-label={pill.updating ? `${pill.text} ${project.name}` : unreachable ? `${pill.text}, can’t reach server` : `${pill.text}, update renders for ${project.name}`}
        title={pill.updating ? `${pill.text} ${project.name}` : unreachable ? 'Can’t reach server' : `Update renders for ${project.name}`}
        onFocus={() => { renderButtonFocused.current = true }}
        onBlur={event => {
          if (event.relatedTarget !== null) renderButtonFocused.current = false
          else {
            const button = event.currentTarget
            queueMicrotask(() => { if (hadRenderButton.current && document.activeElement !== button) renderButtonFocused.current = false })
          }
        }}
        onClick={() => { if (!pill.updating && !unreachable) onUpdateRenders?.() }}>
        <span className="badge" data-status={pill.tone} data-variant="tag">{pill.updating && <span className="spinner" aria-hidden="true" />}{pill.text}</span>
      </button> : <span id="viewer-render-update" className="viewer-render-pill" data-viewer-render-update={effectiveRenderState}>
        <span className="badge" data-status={pill.tone} data-variant="tag">{pill.updating && <span className="spinner" aria-hidden="true" />}{pill.text}</span>
      </span>)}
      <span className="viewer-canvas-source"><MetaRow items={source} /></span>
      </div>
      <div ref={setTopNoteHost} className="canvas-top-notes" />
      {!hasTraces && (revisionNote || modelNets.note) && <div className="field-note">
        {revisionNote && <p className="banner" data-tone="info">{revisionNote}</p>}
        {modelNets.note && <p className="banner" data-tone="info" role="status">{modelNets.note}</p>}
      </div>}
      </div>
      {tab === '3D' && showsResults && modelFailed && !fallback && <p className="viewer-notice" role="status">{failedModel.message}</p>}
      {fallback && <p className="viewer-notice">{error || (tab === '3D' && modelFailed ? failedModel.message : '') || missingRenders}</p>}
    </div>
    <div id="canvas-tools" className="canvas-tools" role="toolbar" aria-label="Canvas tools">
      <button id="objects-trigger" type="button" className="icon-btn" aria-label="Objects" title="Objects (/)" aria-expanded={objectsOpen} aria-controls="objects-panel" onClick={onToggleObjects}><Icon name="Objects" /><span className="canvas-tools-label">Objects</span></button>
      {hasLayersControl && <button id="layers-trigger" type="button" className="icon-btn" aria-label="Layers" title="Layers" aria-expanded={layersOpen} aria-controls="canvas-layers" onClick={onToggleLayers}><Icon name="Layers" /><span className="canvas-tools-label">Layers</span></button>}
    </div>
    {layersOpen && hasLayersControl && (tab === 'Schematic' || tab === 'PCB' || tab === '3D') && <CanvasLayers tab={tab} field={field} canRun={canRun} layout={layout} layerStates={layers.states} latest={latest} layered={layered} fallback={fallback} hasGlb={hasGlb} modelFailed={modelFailed} isOlder={isOlder} olderRevisionLabel={isOlder && field?.result ? formatRevision(project, field.result.revision) : undefined} showNets={showNets} showRefs={showRefs} showSelection={showSelection} onShowNets={setShowNets} onShowRefs={setShowRefs} onShowSelection={setShowSelection} onRetryLayer={layers.retry} onOpenResults={onOpenResults} onOpenLab={onOpenLab} onOpenSimulation={onOpenSimulation} onClose={() => onCloseLayers?.()} />}
    {hintVisible && <div id="layout-hint" ref={hintRef}>{layout.measuring ? <><MetaRow items={distance ? [<b>{Math.hypot(distance.x, distance.y).toFixed(2)} mm</b>, `x ${distance.x.toFixed(2)} mm`, `y ${distance.y.toFixed(2)} mm`] : ['Click two points']} /><button className="btn" data-variant="ghost" onClick={() => { layout.stopMeasure(); document.getElementById('measure-distance')?.focus() }}>Finish measuring <kbd aria-hidden="true">Esc</kbd></button></>
      : layout.focus ? <><span>Focus {layout.focus}</span><button className="btn" data-variant="ghost" onClick={() => { const row = document.querySelector<HTMLElement>(`[data-layer="${layout.focus}"] .layer-name`); layout.clearFocus(); (row ?? document.getElementById('measure-distance'))?.focus() }}>Exit focus <kbd aria-hidden="true">Esc</kbd></button></>
      : route && <><MetaRow items={[<>Route <RoutePair from={route.from_pad} to={route.to_pad} /></>]} /><span className="badge" data-status={routeTone(route)}>{routeWord(route)}</span><button className="btn" data-variant="ghost" type="button" onClick={onRouteDetails}>Details</button><button className="btn" data-variant="ghost" type="button" onClick={() => { onClearRoute?.(); (document.getElementById('measure-distance') ?? document.getElementById('flip-board'))?.focus() }}>Clear route <kbd aria-hidden="true">Esc</kbd></button></>}</div>}
    <div id="layout-status" className="sr-only" aria-live="polite">{announcement}</div>
    <div id="zoom-controls" className="viewer-actions scroll-quiet" role="toolbar" aria-label="Zoom controls">
      <button className="icon-btn" type="button" onClick={fit}>Fit</button>
      <button className="icon-btn" type="button" onClick={() => changeZoom(1 / 1.2)} aria-label="Zoom out">−</button>
      <button className="icon-btn" type="button" onClick={() => changeZoom(1.2)} aria-label="Zoom in">+</button>
      {tab === '3D' && showsResults && showAsset && file === 'board.glb' && cameras.map(({ id, label, from }) =>
        <button key={id} id={id} className="icon-btn" type="button" onClick={() => modelControls.current?.look(from)}>{label}</button>)}
      {tab !== '3D' && <span className="viewer-zoom-percent">{Math.round(zoom * 100)}%</span>}
      {layered && <>{layout.canFlip && <button id="flip-board" className="icon-btn" title="View from the bottom (B)" aria-pressed={layout.flipped} onClick={() => layout.setFlipped(!layout.flipped)}>Bottom</button>}<button id="measure-distance" className="icon-btn" title="Measure a distance (M)" aria-pressed={layout.measuring} onClick={toggleMeasure}>Measure</button></>}
    </div>
    </div>
    {field && onOpenResults && fieldTab && <FieldStrip field={field} tab={fieldTab} selectedNet={selectedNet} canRun={canRun} onOpenResults={onOpenResults} />}
    {field && padTarget && tab === '3D' && <FieldPadActions key={`${padTarget.x} ${padTarget.y}`} field={field} target={padTarget} canRun={canRun} onClose={() => setPadTarget(null)} onConnectGenerator={onConnectGenerator!} />}
  </section>
}
