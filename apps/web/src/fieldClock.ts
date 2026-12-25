import { axisPosition } from './fieldData'

export interface FieldClockState { value: number; phaseDeg: number; playing: boolean }

/** The moment every view shows. It changes up to 60 times a second, so it is a store and not React state. */
export interface FieldClock {
  /** `value` is in the axis unit. The object stays the same until something changes. */
  get(): FieldClockState
  /** Also stops playing. */
  set(value: number): void
  /** Also stops playing. */
  setPhase(deg: number): void
  play(): void
  pause(): void
  subscribe(listener: () => void): () => void
}

/** The side of the clock that only useFieldView uses. */
export interface FieldClockControl extends FieldClock {
  /** A new result: stops and goes to the start of its axis. */
  reset(start: number): void
  /** The simulator's samples; with `turnsPhase` Play turns the phase instead of moving along them. */
  follow(axis: Float64Array, turnsPhase: boolean): void
  limit(window: [number, number] | null): void
  /** Go to the first moment, unless the person has already moved the clock or looks at a part of the run. */
  suggest(value: number): void
}

export interface FrameSource {
  now(): number
  request(callback: () => void): number
  cancel(id: number): void
}

const ROUND_MS = 4000
const browserFrames: FrameSource = {
  now: () => performance.now(),
  request: callback => requestAnimationFrame(callback),
  cancel: id => cancelAnimationFrame(id),
}

function sampleValue(axis: Float64Array, position: number): number {
  const low = Math.min(Math.floor(position), axis.length - 1), high = Math.min(low + 1, axis.length - 1)
  return axis[low] + (axis[high] - axis[low]) * (position - low)
}

const turn = (deg: number) => ((deg % 360) + 360) % 360

export function createFieldClock(frames: FrameSource = browserFrames): FieldClockControl {
  const listeners = new Set<() => void>()
  let state: FieldClockState = { value: 0, phaseDeg: 0, playing: false }
  let axis: Float64Array = new Float64Array()
  let turnsPhase = false
  let window: [number, number] | null = null
  let moved = false
  let frame = 0
  let shownAt = 0
  /** Where Play stands among the samples; null when it has to be found from the value again. */
  let position: number | null = null

  function change(next: Partial<FieldClockState>) {
    const changed = { ...state, ...next }
    if (changed.value === state.value && changed.phaseDeg === state.phaseDeg && changed.playing === state.playing) return
    state = changed
    listeners.forEach(listener => listener())
  }
  function range(): [number, number] {
    const whole: [number, number] = [0, Math.max(axis.length - 1, 0)]
    if (!window) return whole
    const ends = window.map(value => axisPosition(axis, value)), from = Math.min(...ends), to = Math.max(...ends)
    return to > from ? [from, to] : whole
  }
  function stopFrames() {
    frames.cancel(frame)
    if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', pauseWhenHidden)
  }
  function pause() {
    if (!state.playing) return
    stopFrames()
    change({ playing: false })
  }
  function pauseWhenHidden() { if (document.hidden) pause() }

  function advance() {
    const now = frames.now(), part = (now - shownAt) / ROUND_MS
    shownAt = now
    frame = frames.request(advance)
    if (turnsPhase) {
      change({ phaseDeg: turn(state.phaseDeg + part * 360) })
      return
    }
    const [from, to] = range()
    position ??= axisPosition(axis, state.value)
    if (position < from || position >= to) position = from
    position = from + (position - from + part * (to - from)) % (to - from)
    change({ value: sampleValue(axis, position) })
  }
  const canPlay = () => turnsPhase || axis.length > 1
  function play() {
    if (state.playing || !canPlay()) return
    moved = true
    position = null
    shownAt = frames.now()
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', pauseWhenHidden)
    frame = frames.request(advance)
    change({ playing: true })
  }
  function stopAt(next: Partial<FieldClockState>) {
    if (state.playing) stopFrames()
    change({ ...next, playing: false })
  }

  return {
    get: () => state,
    set: value => { moved = true; stopAt({ value }) },
    setPhase: deg => { moved = true; stopAt({ phaseDeg: turn(deg) }) },
    play, pause,
    subscribe: listener => { listeners.add(listener); return () => { listeners.delete(listener) } },
    reset: start => {
      axis = new Float64Array(); turnsPhase = false; window = null; moved = false
      stopAt({ value: start, phaseDeg: 0 })
    },
    follow: (samples, phase) => {
      axis = samples; turnsPhase = phase; position = null
      if (!canPlay()) pause()
    },
    limit: next => { window = next; position = null },
    suggest: value => { if (!moved && !window) stopAt({ value }) },
  }
}
