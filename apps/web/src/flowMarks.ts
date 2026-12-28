import { toScreen, type BoardView } from './boardView'
import type { FieldData } from './fieldData'
import type { FlowTrack } from './fieldPicture'

interface MarkRequest {
  pen: CanvasRenderingContext2D
  /** In device pixels. */
  view: BoardView
  ratio: number
  /** Positive from `from` to `to`, in the order of the tracks. */
  amperes: Float32Array
  isMoving: (index: number) => boolean
}

export interface FlowMarks {
  /** Returns whether any dash is on the move in the view. */
  drawDashes(request: MarkRequest & { seconds: number; speed?: number }): boolean
  drawArrows(request: MarkRequest): void
}

const DASH_PX = [4, 9]
const PERIOD_PX = DASH_PX[0] + DASH_PX[1]
const WIDTH_PX = 1.6
/** On narrow tracks thin dashes leave more of the colour. */
const THIN_WIDTH_PX = 1
const NARROW_TRACK_PX = 6
const ARROW_MM = 2
const LEAST_ARROW_PX = 14
const ARROW_PX = 3.5
const FLOW_SPEED_PX_S = 12
const AC_FLOW_SPEED_PX_S = 6

/** Returns a reduced playback speed in CSS px/s, or the normal/still rendering mode. */
export function flowMotion({ reduced, playing, analysis, sampleCount }: {
  reduced: boolean; playing: boolean; analysis: FieldData['header']['analysis']; sampleCount: number
}): 'normal' | 'still' | number {
  if (!reduced) return 'normal'
  if (!playing || analysis === 'op' || (analysis !== 'ac' && sampleCount < 2)) return 'still'
  return analysis === 'ac' ? AC_FLOW_SPEED_PX_S : FLOW_SPEED_PX_S
}

/** Pixels a second. It follows the logarithm of the current, so that small currents still move. */
export function flowSpeed(ampere: number): number {
  return FLOW_SPEED_PX_S + 16 * Math.log10(1 + 20 * Math.abs(ampere))
}

/** Where arrowheads stand along a track, as shares of its length: evenly, and at least one in the middle. */
export function arrowPlaces(length: number, spacing: number): number[] {
  const count = Math.max(1, Math.floor(length / spacing))
  return Array.from({ length: count }, (_, index) => (index + 0.5) / count)
}

export function flowMarks(tracks: FlowTrack[]): FlowMarks {
  const offsets = new Float32Array(tracks.length)
  const reducedOffsets = new Float32Array(tracks.length)

  function eachVisible({ view, isMoving, amperes }: MarkRequest, draw: (index: number, from: number[], to: number[]) => void, fixedOrigin = false) {
    tracks.forEach((track, index) => {
      if (!isMoving(index)) return
      const ends = [toScreen(view, track.from), toScreen(view, track.to)]
      const [from, to] = fixedOrigin || amperes[index] > 0 ? ends : ends.reverse()
      if (Math.max(from[0], to[0]) < 0 || Math.min(from[0], to[0]) > view.width || Math.max(from[1], to[1]) < 0 || Math.min(from[1], to[1]) > view.height) return
      draw(index, from, to)
    })
  }
  return {
    drawDashes(request) {
      const { pen, view, ratio, amperes, seconds, speed } = request
      const reduced = speed !== undefined
      const phase = reduced ? reducedOffsets : offsets
      pen.lineCap = 'round'
      pen.setLineDash(DASH_PX.map(length => length * ratio))
      let isAnyMoving = false
      eachVisible(request, (index, from, to) => {
        isAnyMoving = true
        const rate = reduced ? speed * Math.sign(amperes[index]) : flowSpeed(amperes[index])
        phase[index] = (phase[index] + rate * seconds) % PERIOD_PX
        pen.lineWidth = (tracks[index].widthMm * view.scale < NARROW_TRACK_PX * ratio ? THIN_WIDTH_PX : WIDTH_PX) * ratio
        pen.lineDashOffset = -phase[index] * ratio
        pen.beginPath()
        pen.moveTo(from[0], from[1])
        pen.lineTo(to[0], to[1])
        pen.stroke()
      }, reduced)
      pen.setLineDash([])
      return isAnyMoving
    },
    drawArrows(request) {
      const { pen, view, ratio } = request
      const spacing = Math.max(ARROW_MM * view.scale, LEAST_ARROW_PX * ratio)
      const size = ARROW_PX * ratio
      eachVisible(request, (_, from, to) => {
        const dx = to[0] - from[0], dy = to[1] - from[1], length = Math.hypot(dx, dy)
        if (length < 2 * size) return
        const along = [dx / length * size, dy / length * size]
        for (const share of arrowPlaces(length, spacing)) {
          const x = from[0] + dx * share, y = from[1] + dy * share
          pen.beginPath()
          pen.moveTo(x + along[0], y + along[1])
          pen.lineTo(x - along[0] - along[1], y - along[1] + along[0])
          pen.lineTo(x - along[0] + along[1], y - along[1] - along[0])
          pen.fill()
        }
      })
    },
  }
}

export interface Frames {
  readonly isInView: boolean
  /** Asks for a frame, unless one is on its way. Out of view it comes when the element is back. */
  wake(): void
  stop(): void
}

/** Runs `step` after each wake, then on every frame as long as it returns true, and only while the element is in view. */
export function framesInView(element: Element, step: (now: number) => boolean): Frames {
  let frame = 0
  let isInView = true
  const wake = () => { if (isInView) frame ||= requestAnimationFrame(run) }
  const run = (now: number) => {
    frame = 0
    if (step(now)) wake()
  }
  const rest = () => {
    cancelAnimationFrame(frame)
    frame = 0
  }
  const observer = new IntersectionObserver(entries => {
    const wasInView = isInView
    isInView = entries.at(-1)!.isIntersecting
    if (!isInView) rest()
    else if (!wasInView) wake()
  })
  observer.observe(element)
  return { get isInView() { return isInView }, wake, stop: () => { observer.disconnect(); rest() } }
}
