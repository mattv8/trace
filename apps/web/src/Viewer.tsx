import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import * as THREE from 'three'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { fitToRegion, linkedNets, zoomAt, type Insets, type Viewport } from './geometry'
import { LayoutCanvas, useLayerAssets } from './LayoutCanvas'
import { LayerPanel } from './LayerPanel'
import type { LayoutView } from './useLayoutView'
import { MetaRow } from './MetaRow'
import { useTheme } from './theme'
import type { Project } from './types'
import './viewer.css'

interface Props {
  tab: string
  project: Project
  selected: string
  onSelect: (ref: string) => void
  load: (jobId: string, file: string) => Promise<Blob>
  highlightedRefs?: string[]
  viewPanel?: HTMLElement | null
  layout: LayoutView
  latest: boolean
  selectedNet: string
  onNet: (net: string) => void
}

function assertEmbeddedGlb(buffer: ArrayBuffer) {
  const view = new DataView(buffer)
  if (view.byteLength < 20 || view.getUint32(0, true) !== 0x46546c67 || view.getUint32(16, true) !== 0x4e4f534a) {
    throw new Error('Invalid GLB file')
  }
  const length = view.getUint32(12, true)
  if (length > buffer.byteLength - 20) throw new Error('Invalid GLB content')
  const json = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 20, length)))
  const hasUri = (value: unknown): boolean => {
    if (!value || typeof value !== 'object') return false
    return Object.entries(value).some(([key, nested]) => key === 'uri' || hasUri(nested))
  }
  if (hasUri(json)) {
    throw new Error('External GLB resources are not supported')
  }
}

function Model({ blob, onError, controlsRef }: { blob: Blob; onError: (message: string) => void; controlsRef: React.RefObject<{ fit: () => void; zoom: (factor: number) => void } | null> }) {
  const container = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const host = container.current
    if (!host) return
    let disposed = false
    let renderer: THREE.WebGLRenderer | undefined
    let frame = 0
    let observer: ResizeObserver | undefined
    let scene: THREE.Scene | undefined
    let controls: OrbitControls | undefined
    const run = async () => {
      const buffer = await blob.arrayBuffer()
      assertEmbeddedGlb(buffer)
      const manager = new THREE.LoadingManager()
      manager.setURLModifier(url => {
        if (url.startsWith('blob:')) return url
        throw new Error('External GLB resources are not supported')
      })
      const gltf = await new GLTFLoader(manager).parseAsync(buffer, '')
      if (disposed) return
      scene = new THREE.Scene()
      scene.add(gltf.scene)
      scene.add(new THREE.HemisphereLight(0xffffff, 0x445050, 2.4))
      const light = new THREE.DirectionalLight(0xffffff, 2)
      light.position.set(2, 5, 4)
      scene.add(light)
      const box = new THREE.Box3().setFromObject(gltf.scene)
      const sphere = box.getBoundingSphere(new THREE.Sphere())
      if (box.isEmpty() || !Number.isFinite(sphere.radius)) throw new Error('Empty 3D model')
      const radius = Math.max(sphere.radius, 0.001)
      const camera = new THREE.PerspectiveCamera(40, 1, radius / 1000, radius * 1000)
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true })
      renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
      host.appendChild(renderer.domElement)
      controls = new OrbitControls(camera, renderer.domElement)
      controls.target.copy(sphere.center)
      controls.minDistance = radius * 0.05
      controls.maxDistance = radius * 100
      renderer.domElement.style.touchAction = 'pan-y'
      const fitModel = () => {
        const vertical = THREE.MathUtils.degToRad(camera.fov / 2)
        const horizontal = Math.atan(Math.tan(vertical) * camera.aspect)
        const distance = radius / Math.sin(Math.min(vertical, horizontal)) * 1.12
        camera.position.copy(sphere.center).add(new THREE.Vector3(1, 1, 1).normalize().multiplyScalar(distance))
        camera.near = radius / 1000
        camera.far = distance + radius * 200
        camera.updateProjectionMatrix()
        controls!.target.copy(sphere.center)
        controls!.update()
      }
      controlsRef.current = { fit: fitModel, zoom: factor => {
        const offset = camera.position.clone().sub(controls!.target).multiplyScalar(1 / factor)
        offset.clampLength(controls!.minDistance, controls!.maxDistance)
        camera.position.copy(controls!.target).add(offset)
        controls!.update()
      } }
      const resize = () => {
        const width = host.clientWidth || 1
        const height = host.clientHeight || 1
        renderer?.setSize(width, height)
        camera.aspect = width / height
        camera.updateProjectionMatrix()
      }
      observer = new ResizeObserver(resize)
      observer.observe(host)
      resize()
      fitModel()
      const draw = () => {
        if (disposed || !renderer || !scene) return
        renderer.render(scene, camera)
        frame = requestAnimationFrame(draw)
      }
      draw()
    }
    run().catch(error => { if (!disposed) onError(error instanceof Error ? error.message : 'Unable to display model') })
    return () => {
      disposed = true
      cancelAnimationFrame(frame)
      observer?.disconnect()
      controlsRef.current = null
      controls?.dispose()
      scene?.traverse(object => {
        if (object instanceof THREE.Mesh) {
          object.geometry.dispose()
          const materials = Array.isArray(object.material) ? object.material : [object.material]
          materials.forEach(material => material.dispose())
        }
      })
      renderer?.dispose()
      renderer?.domElement.remove()
    }
  }, [blob, onError, controlsRef])

  return <div ref={container} className="viewer-model" data-viewer-model="3d" aria-label="KiCad 3D model" />
}

const zoomLimits = (tab: string) => ({ min: 0.25, max: tab === 'PCB' ? 40 : 8 })
const homeViewport: Viewport = { zoom: 1, x: 0, y: 0 }

function overlayInsets(canvas: DOMRect): Insets {
  const insets: Insets = { top: 0, right: 0, bottom: 0, left: 0 }
  for (const id of ['drawers', 'inspector', 'zoom-controls']) {
    const overlay = document.getElementById(id)?.getBoundingClientRect()
    if (!overlay || overlay.right <= canvas.left || overlay.left >= canvas.right || overlay.bottom <= canvas.top || overlay.top >= canvas.bottom) continue
    const coversFullWidth = overlay.width > canvas.width * 0.7
    if (id === 'zoom-controls' || coversFullWidth) insets.bottom = Math.max(insets.bottom, canvas.bottom - overlay.top)
    else if (overlay.left <= canvas.left + canvas.width / 2) insets.left = Math.max(insets.left, overlay.right - canvas.left)
    else insets.right = Math.max(insets.right, canvas.right - overlay.left)
  }
  return insets
}

export default function Viewer({ tab, project, selected, onSelect, selectedNet, onNet, layout, latest, load, highlightedRefs = [], viewPanel }: Props) {
  const { resolved } = useTheme()
  const job = project.jobs.find(item => item.revision === project.revision && item.kind === 'preview' && item.files.length > 0)
  const layered = tab === 'PCB' && layout.layers.length > 0
  // Once opened, keep the layers loaded so returning to Layout does not flash empty.
  const layoutOpened = useRef(false)
  if (layered) layoutOpened.current = true
  const layers = useLayerAssets({ project, jobId: layoutOpened.current ? job?.id : undefined, files: job?.files ?? [], view: layout, load, resolvedTheme: resolved })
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
  const hintRef = useRef<HTMLDivElement>(null)
  const modelControls = useRef<{ fit: () => void; zoom: (factor: number) => void } | null>(null)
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

  const shownStates = layered ? layout.layers.filter(layer => layout.isVisible(layer.name)).map(layer => layers.states[layer.name]?.status) : []
  const layersPending = shownStates.length > 0 && shownStates.every(status => status === 'loading' || status === 'idle')
  const layersFailed = shownStates.length > 0 && shownStates.every(status => status === 'failed')
  const hintVisible = layered && (layout.measuring || !!layout.focus)
  // Runs after every render because App owns the panels that can cover the hint.
  useLayoutEffect(() => {
    const canvas = canvasRef.current?.getBoundingClientRect(), hint = hintRef.current
    if (!canvas || !hint) return
    const insets = overlayInsets(canvas)
    hint.style.left = `${(insets.left + canvas.width - insets.right) / 2}px`
    hint.style.bottom = `${insets.bottom}px`
    hint.style.maxWidth = `${canvas.width - insets.left - insets.right}px`
  })

  const showAsset = asset?.key === key && !error
  const fallback = !layered && !showAsset && (!file || !!error)
  const width = Math.max(project.design.width || 0, 1), height = Math.max(project.design.height || 0, 1)
  const source = layered ? ['KiCad render', ...(layers.adapted ? ['colours adapted for light mode'] : []), ...(layout.flipped ? ['Bottom view, mirrored'] : [])] : showAsset ? [file === 'board.glb' ? 'KiCad 3D render' : file === 'top.png' ? 'KiCad top image' : 'KiCad render'] : fallback ? ['Design diagram', 'not a KiCad render'] : ['Loading render…']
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
  }, [viewPanel, layered, viewportKey])
  const changeZoom = (factor: number) => {
    if (tab === '3D' && modelControls.current) modelControls.current.zoom(factor)
    else moveViewport(value => zoomAt(value, factor, { x: 0, y: 0 }, limits))
  }
  const toggleMeasure = () => layout.measuring ? layout.stopMeasure() : layout.startMeasure()
  const distance = layout.points.length === 2 ? { x: Math.abs(layout.points[1].x - layout.points[0].x), y: Math.abs(layout.points[1].y - layout.points[0].y) } : null

  return <section className="trace-viewer" data-viewer={tab.toLowerCase()} data-resolved-theme={resolved} aria-label={`${tab} viewer`}>
    {viewPanel && createPortal(<div className="viewer-options" data-viewer-toolbar="controls">
      {layered && <LayerPanel key={project.name} view={layout} states={layers.states} latest={latest} onRetry={layers.retry} />}
      {fallback && <><label><input type="checkbox" checked={showNets} onChange={event => setShowNets(event.target.checked)} /> Net lines</label><label><input type="checkbox" checked={showRefs} onChange={event => setShowRefs(event.target.checked)} /> Ref labels</label></>}
      {(layered || fallback) && <label><input type="checkbox" checked={showSelection} onChange={event => setShowSelection(event.target.checked)} /> Selection highlight</label>}
      <span className="viewer-source"><MetaRow items={source} /></span>
    </div>, viewPanel)}
    <div ref={canvasRef} className="viewer-canvas" data-viewer-canvas={tab.toLowerCase()} style={{ touchAction: layered || zoom !== 1 ? 'none' : 'pan-y' }}
      onPointerDownCapture={event => {
        if (tab === '3D' && modelControls.current) return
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
        if (!start.active && Math.hypot(dx, dy) >= 4) { start.active = true; suppressClick.current = true; event.currentTarget.setPointerCapture(event.pointerId) }
        if (start.active) moveViewport(value => ({ ...value, x: start.panX + dx, y: start.panY + dy }))
      }}
      onPointerUpCapture={event => { pointers.current.delete(event.pointerId); pinch.current = null; drag.current = null }}
      onPointerCancelCapture={event => { pointers.current.delete(event.pointerId); pinch.current = null; drag.current = null }}
      onClickCapture={event => { if (suppressClick.current) { event.preventDefault(); event.stopPropagation(); suppressClick.current = false } }}>
      <div className="viewer-content" style={{ transform: `translate(${viewport.x}px, ${viewport.y}px) scale(${zoom})` }}>
        {layered ? <LayoutCanvas assets={layers} view={layout} components={project.design.components} selected={selected} selectedNet={selectedNet} highlightedRefs={highlightedRefs} showSelection={showSelection} zoom={zoom} onSelect={onSelect} onNet={onNet} /> : showAsset && file === 'board.glb' ? <Model blob={asset.blob} onError={failModel} controlsRef={modelControls} /> : showAsset ? <img src={asset.url} alt={`${tab} KiCad render`} draggable={false} onError={() => setError('Unable to display render')} /> : fallback ? <svg viewBox={`${-width * 0.12} ${-height * 0.12} ${width * 1.24} ${height * 1.24}`} role="img" aria-label="Interactive design placement and net diagram">
          <rect x="0" y="0" width={width} height={height} className="viewer-board" />
          {showNets && nets.map(({ net, from, to }, index) => <line key={`${net}:${from.ref}:${to.ref}:${index}`} x1={from.x} y1={from.y} x2={to.x} y2={to.y} className="viewer-net"><title>{net}</title></line>)}
          {project.design.components.map(component => <g key={component.ref} data-component-ref={component.ref} role="button" tabIndex={0} aria-label={`Select ${component.ref}`} onClick={() => onSelect(component.ref)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(component.ref) } }} className={componentClass(component.ref)} transform={`translate(${component.x} ${component.y})`}><circle r={Math.max(width, height) * 0.018} />{showRefs && <text y={-Math.max(width, height) * 0.026}>{component.ref}</text>}<title>{`${component.ref}: ${component.value}`}</title></g>)}
        </svg> : null}
      </div>
      {layersPending && <div className="empty-state viewer-loading" role="status">Loading render…</div>}
      {layersFailed && <p className="viewer-notice" role="status">Could not load the board layers. Retry them in the View panel.</p>}
      {!layered && !showAsset && !fallback && <div className="empty-state viewer-loading" role="status">Loading render…</div>}
      <span className="viewer-canvas-source"><MetaRow items={source} /></span>
      {fallback && <p className="viewer-notice">{error || (tab === '3D' && modelFailed ? failedModel.message : '') || (job ? 'No render available for this view.' : 'No renders for this revision. Update renders is available from the top bar on the latest revision.')}</p>}
    </div>
    {hintVisible && <div id="layout-hint" ref={hintRef}>{layout.measuring ? <><MetaRow items={distance ? [<b>{Math.hypot(distance.x, distance.y).toFixed(2)} mm</b>, `x ${distance.x.toFixed(2)} mm`, `y ${distance.y.toFixed(2)} mm`] : ['Click two points']} /><button className="btn" data-variant="ghost" onClick={() => { layout.stopMeasure(); document.getElementById('measure-distance')?.focus() }}>Finish measuring <kbd aria-hidden="true">Esc</kbd></button></> : <><span>Focus {layout.focus}</span><button className="btn" data-variant="ghost" onClick={() => { const row = document.querySelector<HTMLElement>(`[data-layer="${layout.focus}"] .layer-name`); layout.clearFocus(); (row ?? document.getElementById('measure-distance'))?.focus() }}>Exit focus <kbd aria-hidden="true">Esc</kbd></button></>}</div>}
    <div id="layout-status" className="sr-only" aria-live="polite">{announcement}</div>
    <div id="zoom-controls" className="viewer-actions" role="toolbar" aria-label="Zoom controls">
      <button className="icon-btn" type="button" onClick={fit}>Fit</button>
      <button className="icon-btn" type="button" onClick={() => changeZoom(1 / 1.2)} aria-label="Zoom out">−</button>
      <button className="icon-btn" type="button" onClick={() => changeZoom(1.2)} aria-label="Zoom in">+</button>
      {tab !== '3D' && <span className="viewer-zoom-percent">{Math.round(zoom * 100)}%</span>}
      {layered && <>{layout.canFlip && <button id="flip-board" className="icon-btn" title="View from the bottom (B)" aria-pressed={layout.flipped} onClick={() => layout.setFlipped(!layout.flipped)}>Bottom</button>}<button id="measure-distance" className="icon-btn" title="Measure a distance (M)" aria-pressed={layout.measuring} onClick={toggleMeasure}>Measure</button></>}
    </div>
  </section>
}
