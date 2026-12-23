export type LabPart = 'firmware' | 'circuit'
export type LabState = { part?: LabPart; seenFirmware?: string; seenCircuit?: string }

export function readLabState(key: string): LabState {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(`trace-lab:${key}`) ?? '{}')
    if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
    const state = value as Record<string, unknown>
    return {
      ...(state.part === 'firmware' || state.part === 'circuit' ? { part: state.part } : {}),
      ...(typeof state.seenFirmware === 'string' ? { seenFirmware: state.seenFirmware } : {}),
      ...(typeof state.seenCircuit === 'string' ? { seenCircuit: state.seenCircuit } : {}),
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
