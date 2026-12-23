export type FirmwareExceptionRequest = {
  expected: string
  ref: string
  scenario: string
  kind: 'hardware' | 'risk'
  reason: string
  fingerprint: string
}

export type FirmwareQualification = {
  status: 'pass' | 'blocked' | 'exception' | 'not-applicable'
  rows: { ref: string; scenario: string; image: string; status: string; detail: string; exception: Record<string, unknown> | null; can_except: boolean }[]
  blockers: string[]
  fingerprint: string
  can_review: boolean
}

export type FirmwareEvent = { at_ns: number; kind: string; gpio?: number; level?: number | 'Z' | 'X'; detail?: string }
export type FirmwareScenario = { id: string; end_ns: number; inputs: { at_ns: number; gpio: number; level: number }[]; feedback: { output: number; input: number; delay_ns: number; inverted: boolean }[]; pulls: Record<string, number> }
export type FirmwareRun = { id: string; revision: string; ref: string; target: string; image: string; scenario: FirmwareScenario; kind: 'qualification' | 'experiment'; origin: 'hosted' | 'local'; status: string; checks: { status: string; detail: string }[]; injectable?: number[] }
export type FirmwareCapabilities = { revision: string; origin: 'hosted' | 'local'; available?: boolean; mcus: { ref: string; target: string; pins: Record<string, string>; issues: string[] }[]; runs: FirmwareRun[] }

export const FIRMWARE_UNAVAILABLE = 'Firmware runs are not available on this server.'

export function firmwareUnavailableReason(capabilities: Pick<FirmwareCapabilities, 'available'> | null): string {
  return capabilities?.available === false ? FIRMWARE_UNAVAILABLE : ''
}
export type FirmwareTrace = { events: FirmwareEvent[]; next: number; more: boolean }

export function isCurrentLabRevision(requested: string, loaded: string, history: string[]): boolean {
  return !!history[0] && requested === history[0] && loaded === history[0]
}

export function isSelectedRun(selected: string, run: { id: string } | null): boolean {
  return !!selected && run?.id === selected
}

export function injectablePins(run: { kind: FirmwareRun['kind']; injectable?: number[] }): number[] {
  return run.kind === 'experiment' ? run.injectable ?? [] : []
}

export function groupVisibleEvents(events: FirmwareEvent[], until: number) {
  const channels = new Map<string, { gpio: number; kind: string; events: FirmwareEvent[] }>()
  const messages: FirmwareEvent[] = []
  for (const event of [...events].sort((a, b) => a.at_ns - b.at_ns)) {
    if (event.at_ns > until) break
    if (event.gpio !== undefined) {
      const key = `${event.gpio}:${event.kind}`
      const channel = channels.get(key) ?? { gpio: event.gpio, kind: event.kind, events: [] }
      channel.events.push(event)
      channels.set(key, channel)
    }
    if (event.kind === 'uart' || event.kind === 'reset') messages.push(event)
  }
  return { channels: [...channels.values()], messages }
}

export function waveformPath(events: FirmwareEvent[], endNs: number): string {
  return events.map((event, index) => {
    const x = Math.max(0, Math.min(1000, 1000 * event.at_ns / Math.max(1, endNs)))
    const y = event.level === 1 ? 4 : event.level === 0 ? 28 : event.level === 'Z' ? 12 : 20
    return index ? `H ${x} V ${y}` : `M ${x} ${y}`
  }).join(' ')
}
