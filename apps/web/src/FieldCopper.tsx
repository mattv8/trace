import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { BoardVia } from './boardGeometry'
import type { BoardView } from './boardView'
import { copperScene, ON_CPU, type CopperScene } from './copperScene'
import type { FieldClock } from './fieldClock'
import {
  paint, readFieldColours, showFlow, showMoment, showPeak, trackFlow, type FieldColours, type FieldPicture, type FlowTrack,
} from './fieldPicture'
import { flowMarks, flowMotion, framesInView } from './flowMarks'
import { useTheme } from './theme'
import { drawsInSoftware } from './webGl'
import './FieldCopper.css'

const MAX_RATIO = 2
const MAX_PIXELS = 4e6
/** While the board is moved or zoomed, the last picture moves along; it is drawn sharp again after this pause. */
const SETTLE_MS = 90

interface Appearance { colours: FieldColours; ink: string; ground: string; none: string }

function readAppearance(element: HTMLElement): Appearance {
  const probe = document.createElement('span')
  probe.hidden = true
  element.appendChild(probe)
  const read = (token: string) => {
    probe.style.color = `var(${token})`
    return getComputedStyle(probe).color
  }
  const appearance = { colours: readFieldColours(element), ink: read('--overlay-mark'), ground: read('--color-canvas'), none: read('--field-none') }
  probe.remove()
  return appearance
}

function deviceView(view: BoardView, ratio: number): BoardView {
  return { ...view, width: Math.round(view.width * ratio), height: Math.round(view.height * ratio), scale: view.scale * ratio, x: view.x * ratio, y: view.y * ratio }
}

function ratioFor({ width, height }: BoardView): number {
  return Math.min(window.devicePixelRatio || 1, MAX_RATIO, Math.sqrt(MAX_PIXELS / Math.max(1, width * height)))
}

function useSettled(view: BoardView): BoardView {
  const [settled, setSettled] = useState(view)
  const isSameShape = settled.width === view.width && settled.height === view.height && settled.mirrored === view.mirrored
  if (!isSameShape) setSettled(view)
  useEffect(() => {
    const timer = setTimeout(() => setSettled(view), SETTLE_MS)
    return () => clearTimeout(timer)
  }, [view])
  return isSameShape ? settled : view
}

export interface FieldCopperProps {
  picture: FieldPicture
  view: BoardView
  clock: FieldClock
  peak: boolean
  /** Copper layers with a result, the farthest first. */
  layers: string[]
  focus: string | null
  selectedNet: string
  tracks: FlowTrack[]
  vias: BoardVia[]
}

/** The colours of a result over KiCad's images. The clock draws on the canvas directly and not through React. */
export function FieldCopper({ picture, view, clock, peak, layers, focus, selectedNet, tracks, vias }: FieldCopperProps) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const { resolved } = useTheme()
  const [appearance, setAppearance] = useState<Appearance | null>(null)
  const settled = useSettled(view)
  const ratio = ratioFor(settled)
  const latest = useRef(view)
  latest.current = view
  const redraw = useRef(() => {})

  useLayoutEffect(() => { setAppearance(readAppearance(canvas.current!.parentElement!)) }, [resolved])
  const layerKey = layers.join(' ')
  const scene = useMemo<CopperScene | null>(() => appearance && settled.width > 0
    ? copperScene({ picture, view: deviceView(settled, ratio), ratio, layers, focus, selectedNet, tracks, vias, ...appearance }) : null,
  [picture, settled, ratio, layerKey, focus, selectedNet, tracks, vias, appearance])

  useLayoutEffect(() => {
    const element = canvas.current!
    if (!scene || !appearance) return
    const { width, height } = deviceView(settled, ratio)
    if (element.width !== width) element.width = width
    if (element.height !== height) element.height = height
    const pen = element.getContext('2d', drawsInSoftware() ? ON_CPU : undefined)!
    const draw = () => scene.draw(pen, deviceView(latest.current, ratio))
    const showNow = () => {
      if (peak) showPeak(picture)
      else showMoment(picture, clock.get())
      paint(picture, appearance.colours)
      draw()
    }
    redraw.current = draw
    showNow()
    const frames = framesInView(element, () => {
      showNow()
      return false
    })
    const leave = peak || picture.still ? undefined : clock.subscribe(() => {
      // While it plays, the clock already runs on animation frames, and a second one would halve the rate.
      if (clock.get().playing && frames.isInView) showNow()
      else frames.wake()
    })
    return () => { leave?.(); frames.stop(); redraw.current = () => {} }
  }, [scene, appearance, picture, peak, clock, settled, ratio])
  useLayoutEffect(() => { redraw.current() }, [view])

  return <canvas ref={canvas} className="field-copper" data-field-copper={layerKey} aria-hidden="true" />
}

const LEAST_FLOW = 0.05
const LONGEST_STEP_S = 0.1

export interface FieldFlowProps {
  picture: FieldPicture
  view: BoardView
  clock: FieldClock
  layers: string[]
  tracks: FlowTrack[]
}

/** Dashes that move with the current, or still arrowheads when reduced motion is at rest. */
export function FieldFlow({ picture: { data }, view, clock, layers, tracks }: FieldFlowProps) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const { resolved } = useTheme()
  const latest = useRef(view)
  latest.current = view
  const wake = useRef(() => {})
  const layerKey = layers.join(' ')
  const flow = useMemo(() => trackFlow(data, tracks.filter(track => layers.includes(track.layer))), [data, tracks, layerKey])

  useLayoutEffect(() => {
    const element = canvas.current!
    if (!flow) {
      element.width = 0
      return
    }
    const pen = element.getContext('2d')!
    const colour = getComputedStyle(element).color
    const calm = matchMedia('(prefers-reduced-motion: reduce)')
    const marks = flowMarks(flow.tracks)
    let shownAt = performance.now()
    let wasReducedPlaying = false
    const frames = framesInView(element, now => {
      const seconds = Math.min(LONGEST_STEP_S, (now - shownAt) / 1000)
      shownAt = now
      const seen = latest.current, ratio = ratioFor(seen), device = deviceView(seen, ratio)
      if (element.width !== device.width) element.width = device.width
      if (element.height !== device.height) element.height = device.height
      const instant = clock.get()
      showFlow(flow, instant)
      pen.clearRect(0, 0, device.width, device.height)
      pen.strokeStyle = pen.fillStyle = colour
      const request = { pen, view: device, ratio, amperes: flow.amperes, isMoving: (index: number) => Math.abs(flow.densities[index]) >= LEAST_FLOW * flow.highest }
      const motion = flowMotion({ reduced: calm.matches, playing: instant.playing, analysis: data.header.analysis, sampleCount: data.axis.length })
      const advancing = typeof motion === 'number'
      const reducedSeconds = wasReducedPlaying ? seconds : 0
      wasReducedPlaying = advancing
      if (motion === 'normal') return marks.drawDashes({ ...request, seconds })
      if (advancing) return marks.drawDashes({ ...request, seconds: reducedSeconds, speed: motion })
      marks.drawArrows(request)
      return false
    })
    wake.current = frames.wake
    frames.wake()
    calm.addEventListener('change', frames.wake)
    const leave = clock.subscribe(frames.wake)
    return () => {
      leave()
      calm.removeEventListener('change', frames.wake)
      frames.stop()
      wake.current = () => {}
    }
  }, [flow, clock, resolved, data])
  useLayoutEffect(() => { wake.current() }, [view])
  return <canvas ref={canvas} className="field-flow" aria-hidden="true" data-field-flow />
}
