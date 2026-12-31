import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import * as THREE from 'three'
import { GLTFLoader, type GLTF } from 'three/examples/jsm/loaders/GLTFLoader.js'
import type { BoardGeometry, BoardVia } from './boardGeometry'
import { boardPadsToFieldPads, fallbackModelLayers } from './boardHint'
import { resultTracks } from './boardView'
import type { PadTarget } from './FieldPadActions'
import { layerStrength } from './fieldModelGeometry'
import type { LayerColours } from './fieldModelLayers'
import { BoardScene } from './fieldModelScene'
import { pictureSummary, readFieldColours, type FieldPicture, type FlowTrack } from './fieldPicture'
import { useTheme } from './theme'
import { useFieldPicture } from './useFieldPicture'
import type { FieldView } from './useFieldView'
import './BoardModel.css'

export interface ModelControls {
  fit(): void
  zoom(factor: number): void
  look(from: 'top' | 'bottom' | 'corner'): void
  /** Shows a place, in KiCad page coordinates in mm. */
  reveal(at: [number, number]): void
}

export interface BoardModelProps {
  blob: Blob
  onError: (message: string) => void
  controlsRef: React.RefObject<ModelControls | null>
  field?: FieldView
  tab: '3D' | 'Lab'
  selected?: string
  selectedNet?: string
  /** The selected net if the person chose it, not a place. */
  chosenNet?: string
  onNet?: (net: string) => void
  onSelect?: (ref: string) => void
  onPad?: (target: PadTarget) => void
  isCopperShown: (layer: string) => boolean
  focus: string | null
  /** The straight tracks of the board. Without them only tracks with an impedance have dashes and lines. */
  tracks?: FlowTrack[]
  vias?: BoardVia[]
  /** The board of the model. Places the highlights of a result without calculated fields. */
  board?: BoardGeometry
  /** The result belongs to another revision than the model. */
  isModelHidden?: boolean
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

async function loadModel(blob: Blob): Promise<GLTF> {
  const buffer = await blob.arrayBuffer()
  assertEmbeddedGlb(buffer)
  const manager = new THREE.LoadingManager()
  manager.setURLModifier(url => {
    if (url.startsWith('blob:')) return url
    throw new Error('External GLB resources are not supported')
  })
  return new GLTFLoader(manager).parseAsync(buffer, '')
}

const NO_FIELD = { shown: null, quantity: 'voltage-drop', sliceMm: 0, scale: 'auto', peak: false, place: null } as const
const NO_VIAS: BoardVia[] = []
const SUMMARY_DELAY_MS = 250

function readColours(element: HTMLElement): LayerColours {
  const style = document.createElement('span')
  element.append(style)
  const read = (token: string) => {
    style.style.color = `var(${token})`
    const [red, green, blue] = getComputedStyle(style).color.match(/[\d.]+/g)!.map(Number)
    // As it is, without a change of colour space.
    return new THREE.Color().setRGB(red / 255, green / 255, blue / 255, THREE.LinearSRGBColorSpace)
  }
  const mark = read('--overlay-mark'), canvas = read('--color-canvas')
  const brightness = ({ r, g, b }: THREE.Color) => r + g + b
  const idle = brightness(mark) < brightness(canvas) ? mark : canvas
  const colours = { field: readFieldColours(element, 'model'), mark, dash: canvas, idle, none: read('--field-none') }
  style.remove()
  return colours
}

function noteFor(picture: FieldPicture, isCopperShown: (layer: string) => boolean, focus: string | null): string {
  if (picture.missing === 'select-net') return 'Select a net to see its return path.'
  const layers = [...picture.surfaces, ...picture.pieces].map(item => item.layer).filter(layer => layer !== null)
  return layers.length && layers.every(layer => layerStrength(layer, focus, isCopperShown) === 0) ? 'Turn on a copper layer to see this result.' : ''
}

/** KiCad's 3D model, and the results of a simulation over it while the tab shows them. */
export function BoardModel({
  blob, onError, controlsRef, field, tab, selected = '', selectedNet = '', chosenNet = '', onNet, onSelect, onPad, isCopperShown, focus, tracks, vias = NO_VIAS, board, isModelHidden = false,
}: BoardModelProps) {
  const container = useRef<HTMLDivElement>(null)
  const [scene, setScene] = useState<BoardScene | null>(null)
  const { resolved } = useTheme()
  const isOn = !!field?.shownIn(tab)
  const picture = useFieldPicture(isOn && field ? field : NO_FIELD, selectedNet)
  const events = useRef({ onNet, onSelect, onPad })
  events.current = { onNet, onSelect, onPad }
  const known = useMemo(() => tracks ?? resultTracks(picture?.data.header.impedance ?? []), [tracks, picture])

  // A layout effect, because the camera controls find their listeners again only while the canvas is still in the page.
  useLayoutEffect(() => {
    const host = container.current
    if (!host) return
    let isGone = false
    let made: BoardScene | undefined
    loadModel(blob).then(gltf => {
      if (isGone) return
      made = new BoardScene(host, gltf, {
        onPart: ref => events.current.onSelect?.(ref), onNet: net => events.current.onNet?.(net), onPad: target => events.current.onPad?.(target),
      }, tab === 'Lab' ? 'top' : 'corner')
      controlsRef.current = made
      setScene(made)
    }).catch(error => { if (!isGone) onError(error instanceof Error ? error.message : 'Unable to display model') })
    return () => {
      isGone = true
      controlsRef.current = null
      setScene(null)
      made?.dispose()
    }
  }, [blob, onError, controlsRef, tab])

  useEffect(() => {
    if (!scene) return
    const header = picture?.data.header
    scene.setHintContext(isOn ? {
      pads: header?.pads ?? boardPadsToFieldPads(board?.pads ?? []), parts: board?.parts ?? [], tracks: known,
      layers: header?.layers ?? fallbackModelLayers(board), data: picture?.data ?? null,
    } : null)
  }, [scene, picture, board, known, isOn])

  const { clock, display, channels, place = null, peak: isPeak = false } = field ?? {}
  useEffect(() => {
    scene?.setModelVisibility(tab === '3D'
      ? { board: display?.board ?? true, components: display?.components ?? true }
      : { board: true, components: true })
  }, [scene, tab, display?.board, display?.components])

  useEffect(() => {
    if (!scene) return
    const isDrawn = picture && clock && display && !picture.missing
    scene.show(isDrawn ? {
      picture, clock, isPeak, part: selected, selectedNet, chosenNet, isCopperShown, focus, tracks: known, vias,
      channels: display.probes ? channels ?? [] : null, arePlacesShown: display.places, place: display.places ? place : null, isFlowShown: display.flow,
      model: { opacity: display.modelOpacity, board: display.board && !isModelHidden, components: display.components && !isModelHidden },
      colours: readColours(container.current!),
    } : null)
  }, [scene, picture, clock, display, channels, place, isPeak, selected, selectedNet, chosenNet, isCopperShown, focus, known, vias, isModelHidden, resolved])

  useEffect(() => {
    if (!scene) return
    const store = field?.hint
    const update = () => scene.setHint(isOn ? store?.get() ?? null : null)
    update()
    const unsubscribe = store?.subscribe(update)
    return () => { unsubscribe?.(); scene.setHint(null) }
  }, [scene, field?.hint, isOn])

  const chosenPlace = field?.isPlaceChosen ? place : null
  const lastChosen = useRef(chosenPlace)
  useEffect(() => {
    if (chosenPlace === lastChosen.current) return
    lastChosen.current = chosenPlace
    const at = field?.shown?.data?.header.places.find(entry => entry.id === chosenPlace)?.at_mm
    if (at) scene?.reveal(at)
  }, [scene, chosenPlace, field?.shown?.data])

  useEffect(() => {
    if (!picture || !clock) return
    let timer = 0
    const describe = () => {
      clearTimeout(timer)
      if (clock.get().playing) return
      timer = window.setTimeout(() => container.current?.setAttribute('aria-description', pictureSummary(picture, isPeak ? null : clock.get())), SUMMARY_DELAY_MS)
    }
    describe()
    const stop = clock.subscribe(describe)
    return () => { stop(); clearTimeout(timer); container.current?.removeAttribute('aria-description') }
  }, [picture, clock, isPeak])

  const note = picture ? noteFor(picture, isCopperShown, focus) : ''
  return <div ref={container} className="viewer-model" data-viewer-model="3d" role={isOn ? 'group' : undefined} aria-label="KiCad 3D model">
    {note && <p className="board-model-note">{note}</p>}
  </div>
}
