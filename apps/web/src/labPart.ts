import { fieldQuantities, fieldScales, type FieldChannel, type FieldQuantity, type FieldScale } from './fieldApi'

export type LabPart = 'firmware' | 'circuit'
export type BoardMode = 'traces' | 'model'
export type LabState = {
  part?: LabPart; seenFirmware?: string; seenCircuit?: string
  fieldQuantity?: FieldQuantity; fieldScale?: FieldScale; boardMode?: BoardMode
  /** By bench. */
  channels?: Record<string, FieldChannel[]>
  /** Ended runs whose entry the person has closed. */
  dismissedRuns?: string[]
  /** Results that were on display, the last one at the end. */
  seenResults?: string[]
}

function isChannel(value: unknown): value is FieldChannel {
  if (!value || typeof value !== 'object') return false
  const channel = value as Record<string, unknown>
  return [1, 2, 3, 4].includes(channel.number as number) && typeof channel.shown === 'boolean' &&
    [channel.trace, channel.label, channel.unit].every(text => typeof text === 'string')
}

function savedChannels(value: unknown): LabState['channels'] {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  return Object.fromEntries(Object.entries(value).flatMap(([bench, channels]) => {
    if (!Array.isArray(channels)) return []
    const valid = channels.filter(isChannel).map(({ number, trace, label, unit, shown }) => ({ number, trace, label, unit, shown }))
    return [[bench, valid.filter((channel, index) => valid.findIndex(other => other.number === channel.number) === index)]]
  }))
}

const savedIds = (key: 'dismissedRuns' | 'seenResults', value: unknown): Partial<LabState> =>
  Array.isArray(value) ? { [key]: value.filter(id => typeof id === 'string') } : {}

export function readLabState(key: string): LabState {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(`trace-lab:${key}`) ?? '{}')
    if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
    const state = value as Record<string, unknown>
    const quantity = fieldQuantities.find(item => item === state.fieldQuantity)
    const scale = fieldScales.find(item => item === state.fieldScale)
    const channels = savedChannels(state.channels)
    return {
      ...(state.part === 'firmware' || state.part === 'circuit' ? { part: state.part } : {}),
      ...(typeof state.seenFirmware === 'string' ? { seenFirmware: state.seenFirmware } : {}),
      ...(typeof state.seenCircuit === 'string' ? { seenCircuit: state.seenCircuit } : {}),
      ...(quantity ? { fieldQuantity: quantity } : {}),
      ...(scale ? { fieldScale: scale } : {}),
      ...(state.boardMode === 'traces' || state.boardMode === 'model' ? { boardMode: state.boardMode } : {}),
      ...(channels ? { channels } : {}),
      ...savedIds('dismissedRuns', state.dismissedRuns),
      ...savedIds('seenResults', state.seenResults),
    }
  } catch {
    return {}
  }
}

export function writeLabState(key: string, change: Partial<LabState>): void {
  try {
    localStorage.setItem(`trace-lab:${key}`, JSON.stringify({ ...readLabState(key), ...change }))
  } catch {
    // Storage may be unavailable.
  }
}

export function defaultPart(stored: LabPart | undefined, hasMicrocontroller: boolean): LabPart {
  return stored ?? (hasMicrocontroller ? 'firmware' : 'circuit')
}
