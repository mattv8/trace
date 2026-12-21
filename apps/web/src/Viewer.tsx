import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import * as THREE from 'three'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { linkedNets, parseViewBox } from './geometry'
import { adaptSvgForLightGround } from './kicadColors'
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

export default function Viewer({ tab, project, selected, onSelect, load, highlightedRefs = [], viewPanel }: Props) {
  const { resolved } = useTheme()
  const job = project.jobs.find(item => item.revision === project.revision && item.kind === 'preview' && item.files.length > 0)
  const pcbFiles = job?.files.filter(file => file.toLowerCase().endsWith('.svg') && file.toLowerCase().includes('pcb')) ?? []
  const [layer, setLayer] = useState('')
  const [failedModel, setFailedModel] = useState<{ key: string; message: string }>()
  const pcbFile = pcbFiles.includes(layer) ? layer : pcbFiles.includes('pcb.svg') ? 'pcb.svg' : pcbFiles[0]
  const preferred = tab === 'Schematic' ? 'schematic.svg' : tab === 'PCB' ? pcbFile : 'board.glb'
  const modelKey = `${project.name}:${project.revision}:${job?.id ?? ''}`
  const failModel = useCallback((message: string) => setFailedModel({ key: modelKey, message }), [modelKey])
  const modelFailed = failedModel?.key === modelKey
  const file = preferred && job?.files.includes(preferred) && !(tab === '3D' && modelFailed) ? preferred : tab === '3D' && job?.files.includes('top.png') ? 'top.png' : undefined
  const [asset, setAsset] = useState<{ key: string; blob: Blob; url: string; text?: string; viewBox?: [number, number, number, number] }>()
  const [adaptedAsset, setAdaptedAsset] = useState<{ asset: NonNullable<typeof asset>; url: string }>()
  const [error, setError] = useState('')
  const [zoom, setZoom] = useState(1)
  const [pan, setPan] = useState({ x: 0, y: 0 })
  const [showNets, setShowNets] = useState(true)
  const [showRefs, setShowRefs] = useState(true)
  const [showSelection, setShowSelection] = useState(true)
  const drag = useRef<{ x: number; y: number; panX: number; panY: number } | null>(null)
  const canvasRef = useRef<HTMLDivElement>(null)
  const modelControls = useRef<{ fit: () => void; zoom: (factor: number) => void } | null>(null)
  const key = `${project.name}:${project.revision}:${job?.id ?? ''}:${file ?? ''}`
  const nets = useMemo(() => linkedNets(project.design.components), [project.design.components])

  useEffect(() => {
    let active = true
    let url = ''
    setAsset(undefined)
    setError('')
    if (job && file) {
      load(job.id, file).then(async blob => {
        let viewBox: [number, number, number, number] | undefined
        let text: string | undefined
        if (tab === 'PCB' && file.endsWith('.svg')) {
          text = await blob.text()
          const document = new DOMParser().parseFromString(text, 'image/svg+xml')
          viewBox = parseViewBox(document.documentElement.getAttribute('viewBox') ?? '')
        }
        if (!active) return
        url = URL.createObjectURL(blob)
        setAsset({ key, blob, url, text, viewBox })
      }).catch(reason => {
        if (!active) return
        const message = reason instanceof Error ? reason.message : 'Unable to load artifact'
        if (file === 'board.glb') failModel(message)
        else setError(message)
      })
    }
    return () => { active = false; if (url) URL.revokeObjectURL(url) }
  }, [key, load, failModel])

  useEffect(() => {
    if (!asset?.text || resolved !== 'light') {
      setAdaptedAsset(undefined)
      return
    }
    const adapted = adaptSvgForLightGround(asset.text)
    if (adapted === asset.text) return
    const url = URL.createObjectURL(new Blob([adapted], { type: 'image/svg+xml' }))
    setAdaptedAsset({ asset, url })
    return () => URL.revokeObjectURL(url)
  }, [asset, resolved])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const wheel = (event: WheelEvent) => {
      if (tab === '3D' && modelControls.current) return
      event.preventDefault()
      setZoom(value => Math.min(8, Math.max(0.25, value * (event.deltaY < 0 ? 1.1 : 1 / 1.1))))
    }
    canvas.addEventListener('wheel', wheel, { passive: false })
    return () => canvas.removeEventListener('wheel', wheel)
  }, [tab])

  const showAsset = asset?.key === key && !error
  const fallback = !showAsset && (!file || !!error)
  const adaptedUrl = resolved === 'light' && adaptedAsset && adaptedAsset.asset === asset ? adaptedAsset.url : undefined
  const width = Math.max(project.design.width || 0, 1)
  const height = Math.max(project.design.height || 0, 1)
  const source = showAsset ? (adaptedUrl ? ['KiCad render', 'colours adapted for light mode'] : file === 'board.glb' ? ['KiCad 3D render'] : file === 'top.png' ? ['KiCad top image'] : ['KiCad render']) : fallback ? ['Design diagram', 'not a KiCad render'] : ['Loading render…']
  const componentClass = (ref: string, overlay = false) => [
    'viewer-component',
    overlay && 'viewer-overlay',
    showSelection && (selected === ref || highlightedRefs.includes(ref)) && 'selected',
    showSelection && (selected || highlightedRefs.length > 0) && selected !== ref && !highlightedRefs.includes(ref) && 'dimmed',
  ].filter(Boolean).join(' ')
  const fit = () => { setZoom(1); setPan({ x: 0, y: 0 }); modelControls.current?.fit() }
  const changeZoom = (factor: number) => {
    if (tab === '3D' && modelControls.current) modelControls.current.zoom(factor)
    else setZoom(value => Math.min(8, Math.max(0.25, value * factor)))
  }

  return (
    <section className="trace-viewer" data-viewer={tab.toLowerCase()} data-resolved-theme={resolved} aria-label={`${tab} viewer`}>
      {viewPanel && createPortal(<div className="viewer-options" data-viewer-toolbar="controls">
        {tab === 'PCB' && pcbFiles.length > 0 && <label>Layer <select aria-label="PCB layer" value={pcbFile} onChange={event => setLayer(event.target.value)}>{pcbFiles.map(name => <option key={name} value={name}>{name === 'pcb.svg' ? 'Composite' : name.replace(/^pcb-/, '').replace(/\.svg$/i, '').replace(/_/g, '.')}</option>)}</select></label>}
        <label><input type="checkbox" checked={showNets} onChange={event => setShowNets(event.target.checked)} /> Net lines</label>
        <label><input type="checkbox" checked={showRefs} onChange={event => setShowRefs(event.target.checked)} /> Ref labels</label>
        <label><input type="checkbox" checked={showSelection} onChange={event => setShowSelection(event.target.checked)} /> Selection highlight</label>
        <span className="viewer-source"><MetaRow items={source} /></span>
      </div>, viewPanel)}
      <div ref={canvasRef} className="viewer-canvas" data-viewer-canvas={tab.toLowerCase()} style={{ touchAction: zoom === 1 ? 'pan-y' : 'none' }}
        onPointerDown={event => { if (modelControls.current && tab === '3D' || event.pointerType === 'touch' && zoom === 1 || (event.target as HTMLElement).closest('[data-component-ref]')) return; drag.current = { x: event.clientX, y: event.clientY, panX: pan.x, panY: pan.y }; event.currentTarget.setPointerCapture(event.pointerId) }}
        onPointerMove={event => { if (drag.current) setPan({ x: drag.current.panX + event.clientX - drag.current.x, y: drag.current.panY + event.clientY - drag.current.y }) }}
        onPointerUp={() => { drag.current = null }}
        onPointerCancel={() => { drag.current = null }}>
        <div className="viewer-content" style={{ transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})` }}>
          {showAsset && file === 'board.glb' ? <Model blob={asset.blob} onError={failModel} controlsRef={modelControls} /> : showAsset && tab === 'PCB' && asset.viewBox ? (
            <svg viewBox={asset.viewBox.join(' ')} role="img" aria-label="Interactive KiCad PCB render">
              <image href={adaptedUrl || asset.url} x={asset.viewBox[0]} y={asset.viewBox[1]} width={asset.viewBox[2]} height={asset.viewBox[3]} />
              {project.design.components.map(component => <g key={component.ref} data-component-ref={component.ref} role="button" tabIndex={0} aria-label={`Select ${component.ref}`} onClick={() => onSelect(component.ref)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(component.ref) } }} className={componentClass(component.ref, true)} transform={`translate(${component.x} ${component.y})`}><circle r={Math.max(width, height) * 0.018} /><title>{`${component.ref}: ${component.value}`}</title></g>)}
            </svg>
          ) : showAsset ? <img src={adaptedUrl || asset.url} alt={`${tab} KiCad render`} draggable={false} onError={() => setError('Unable to display render')} /> : fallback ? (
            <svg viewBox={`${-width * 0.12} ${-height * 0.12} ${width * 1.24} ${height * 1.24}`} role="img" aria-label="Interactive design placement and net diagram">
              <rect x="0" y="0" width={width} height={height} className="viewer-board" />
              {showNets && nets.map(({ net, from, to }, index) => <line key={`${net}:${from.ref}:${to.ref}:${index}`} x1={from.x} y1={from.y} x2={to.x} y2={to.y} className="viewer-net"><title>{net}</title></line>)}
              {project.design.components.map(component => <g key={component.ref} data-component-ref={component.ref} role="button" tabIndex={0} aria-label={`Select ${component.ref}`} onClick={() => onSelect(component.ref)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(component.ref) } }} className={componentClass(component.ref)} transform={`translate(${component.x} ${component.y})`}><circle r={Math.max(width, height) * 0.018} />{showRefs && <text y={-Math.max(width, height) * 0.026}>{component.ref}</text>}<title>{`${component.ref}: ${component.value}`}</title></g>)}
            </svg>
          ) : null}
        </div>
        {!showAsset && !fallback && <div className="empty-state viewer-loading" role="status">Loading render…</div>}
        <span className="viewer-canvas-source"><MetaRow items={source} /></span>
        {fallback && <p className="viewer-notice">{error || (tab === '3D' && modelFailed ? failedModel.message : '') || (job ? 'No render available for this view.' : 'No preview job for this revision. Run preview is available from the top bar on the latest revision.')}</p>}
      </div>
      <div id="zoom-controls" className="viewer-actions" role="toolbar" aria-label="Zoom controls">
        <button className="icon-btn" type="button" onClick={fit}>Fit</button>
        <button className="icon-btn" type="button" onClick={() => changeZoom(1 / 1.2)} aria-label="Zoom out">−</button>
        <button className="icon-btn" type="button" onClick={() => changeZoom(1.2)} aria-label="Zoom in">+</button>
        {tab !== '3D' && <span>{Math.round(zoom * 100)}%</span>}
      </div>
    </section>
  )
}
