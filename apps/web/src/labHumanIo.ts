import type { HumanIoPart } from './firmwareLive'
import { formatScaledVoltage, levelAt, voltageAt, type PinEvent } from './labPins'
import { formatFirmwarePin } from './firmwarePins'

export type IoState = 'on' | 'off' | 'unknown' | 'set'
export type IoReading = { part: HumanIoPart; state: IoState; word: string; line: string; mv?: number; scaled?: string | null; scopeIndex?: 1 | 2 | 3 | 4 }

const LOADING = 'Loading…'

/** The events are null until those at the place are loaded. */
export function readParts(parts: HumanIoPart[], mcuRef: string, events: PinEvent[] | 'failed' | null, atNs: number, target = ''): IoReading[] {
  let analogIndex = 0
  return parts.filter(part => part.traced && part.mcu === mcuRef).map(part => {
    if (part.kind === 'analog') {
      const scopeIndex = part.gpio === null ? undefined : (analogIndex++ % 4 + 1) as 1 | 2 | 3 | 4
      const mv = (part.gpio !== null && events && events !== 'failed' ? voltageAt(events, part.gpio, atNs) : undefined) ?? part.default_mv ?? undefined
      const scaled = mv === undefined ? null : formatScaledVoltage(mv, part.scale)
      return { part, state: mv === undefined ? 'unknown' : 'set', word: mv === undefined ? 'Unknown' : `${mv} mV`, line: '', mv, scaled, scopeIndex }
    }
    if (part.kind === 'reset') return { part, state: 'off', word: '', line: 'Switches the device off and on' }
    const level = part.gpio === null || !events || events === 'failed' ? undefined : levelAt(events, part.gpio, atNs, part.kind === 'button' ? 'input' : 'gpio')
    const state: IoState = (level !== 0 && level !== 1) || part.active === null ? 'unknown'
      : level === part.active ? 'on' : part.kind !== 'button' || level === part.released ? 'off' : 'unknown'
    const word = !events ? LOADING : events === 'failed' ? 'Unknown' : part.kind === 'button' ? (state === 'on' ? 'Pressed' : state === 'off' ? 'Released' : 'Not used in this run')
      : part.kind === 'relay' ? (state === 'on' ? 'Closed' : state === 'off' ? 'Open' : 'Unknown')
        : (state === 'on' ? 'On' : state === 'off' ? 'Off' : 'Unknown')
    const direction = part.active === 1 ? 'high' : 'low'
    const pin = part.gpio === null ? 'GPIOnull' : formatFirmwarePin(target, part.gpio)
    const line = part.kind === 'button' ? `Pulls ${pin} ${direction}`
      : `${part.kind === 'led' ? 'On' : 'Closed'} when ${pin} is ${direction}`
    return { part, state, word, line }
  })
}
