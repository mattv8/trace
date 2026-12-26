import type { HumanIoPart } from './firmwareLive'
import { levelAt, type PinEvent } from './labPins'

export type IoState = 'on' | 'off' | 'unknown' | 'untraced'
export type IoReading = { part: HumanIoPart; state: IoState; word: string; line: string }

const LOADING = 'Loading…'

/** The events are null until those at the place are loaded. */
export function readParts(parts: HumanIoPart[], mcuRef: string, events: PinEvent[] | 'failed' | null, atNs: number): IoReading[] {
  return parts.filter(part => part.mcu === mcuRef || !part.traced).map(part => {
    if (!part.traced) return { part, state: 'untraced', word: 'Not traced', line: part.reason ?? '' }
    if (part.kind === 'reset') return { part, state: 'off', word: '', line: 'Switches the device off and on' }
    const level = part.gpio === null || !events || events === 'failed' ? undefined : levelAt(events, part.gpio, atNs, part.kind === 'button' ? 'input' : 'gpio')
    const state: IoState = (level !== 0 && level !== 1) || part.active === null ? 'unknown'
      : level === part.active ? 'on' : part.kind !== 'button' || level === part.released ? 'off' : 'unknown'
    const word = !events ? LOADING : events === 'failed' ? 'Unknown' : part.kind === 'button' ? (state === 'on' ? 'Pressed' : state === 'off' ? 'Released' : 'Not used in this run')
      : part.kind === 'relay' ? (state === 'on' ? 'Closed' : state === 'off' ? 'Open' : 'Unknown')
        : (state === 'on' ? 'On' : state === 'off' ? 'Off' : 'Unknown')
    const direction = part.active === 1 ? 'high' : 'low'
    const line = part.kind === 'button' ? `Pulls GPIO${part.gpio} ${direction}`
      : `${part.kind === 'led' ? 'On' : 'Closed'} when GPIO${part.gpio} is ${direction}`
    return { part, state, word, line }
  })
}
