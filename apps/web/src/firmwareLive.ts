import type { LabFirmwareRun, LabRunReasonCode } from './lab'

export type FirmwareQualification = {
  status: 'pass' | 'blocked' | 'exception' | 'not-applicable'
  rows: { ref: string; scenario: string; image: string; status: string; detail: string; exception: Record<string, unknown> | null; can_except: boolean }[]
  blockers: string[]
  fingerprint: string
  can_review: boolean
}

export type FirmwareEvent = { at_ns: number; kind: string; gpio?: number; pin?: number; mv?: number; level?: number | 'Z' | 'X'; detail?: string }
export type FirmwareScenario = { id: string; end_ns: number; inputs?: { at_ns: number; gpio: number; level: number }[]; feedback?: { output: number; input: number; delay_ns: number; inverted: boolean }[]; pulls?: Record<string, number>; coupled?: { coupling: string; corner: string }; network?: { hostname: string; path: string; message: string; gpio: number; level: number }; uart?: { at_ns: number; uart: number; baud: number; hex: string }[]; observe_from_ns?: number; analog?: { at_ns: number; gpio: number; mv: number }[]; checks?: ({ kind: 'pulse' | 'quiet' | 'level'; gpio: number; level?: 0 | 1; min_ns?: number; max_ns?: number } | { kind: 'serial'; contains?: string; excludes?: string; after_ns?: number })[] }
export type FirmwareRunKind = 'qualification' | 'experiment' | 'start' | 'live'
export type FirmwareRun = { /** Its place in the order in which the project's runs were made. */ seq?: number; id: string; revision: string; ref: string; target: string; image: string; scenario: FirmwareScenario; digest?: string; kind: FirmwareRunKind; origin: 'hosted' | 'local'; status: string; checks: { status: string; detail: string; kind?: string; gpio?: number; elapsed_ms?: number; report?: Record<string, unknown> }[]; injectable?: number[]
  /** Only in the answer for one run, null for a run from before the time limit. */
  work?: LabFirmwareRun | null }
export type FirmwareUpload = { image: string; uploaded: string | null; from_revision?: string | null; source_project?: string; source_revision?: string; source_ref?: string; source_redacted?: boolean }
export type FirmwareTimes = { submitted: string | null; started: string | null; finished: string | null }
export type FirmwareAssignment = { image: string; target: string; ref: string; revision: string }
export type FirmwareSerial = { text: string; bytes: number; truncated: boolean }
/** Bytes in base64. `bytes` is how many there are in all. */
export type FirmwareSerialPage = { data: string; next: number; more: boolean; bytes: number }
/** How runs ended, by their id. */
export type FirmwareEndings = Record<string, LabRunReasonCode>
export type FirmwareHistory = { revision: string; older: FirmwareRun[]; times: Record<string, FirmwareTimes>; endings?: FirmwareEndings; reusable: Record<string, { revision: string; image: string; uploaded: string | null; scenarios: string[] }> }
export type FirmwareReuse = { revision: string; ref: string; target: string; image: string; scenarios?: string[]; copied?: string[]; from_project?: string; from_revision?: string; from_ref?: string; skipped: { id: string; code: string; detail?: string }[] }
export type LedColor = 'red' | 'green' | 'blue' | 'amber'
export type AnalogIoKind = 'pot' | 'divider' | 'thermistor' | 'ldr' | 'cc' | 'sensor' | 'pin'
export type AnalogScale = { unit: string; factor: number; source_net?: string | null }
export type HumanIoPart = { ref: string; kind: 'led' | 'relay' | 'button' | 'reset' | 'analog'; label: string; mcu: string | null; gpio: number | null; net: string | null; active: 0 | 1 | null; released: 0 | 1 | null; pull: boolean | null; via: string | null; strap: boolean; traced: boolean; reason: string | null; color?: LedColor | null; analog_kind?: AnalogIoKind | null; default_mv?: number | null; scale?: AnalogScale | null }
export type LiveSessionState = { began: string | null; elapsed_ms: number | null; limit_ms: number; reached_ns?: number | null; stopping: boolean; ended: string | null; reason: string | null }
export type SessionPhase = 'off' | 'waiting' | 'starting' | 'on' | 'stopping'
export type FirmwareLiveAnswer = { run: Pick<FirmwareRun, 'id' | 'revision' | 'ref' | 'kind' | 'status' | 'checks'>; phase: SessionPhase; session: LiveSessionState | null; events: FirmwareEvent[]; next: number; more: boolean; serial: { data: string; next: number; bytes: number; truncated: boolean } | null; serial_allowed: boolean; injectable: number[]; injectable_analog?: number[] }
export type FirmwareUploadFormatProfile = {
  mode: 'single'
  family: string
  roles: ('elf' | 'raw')[]
  accept: string
  max_flash_bytes: number
  max_transfer_bytes: number
  flash_base?: number
  sram_base?: number
  sram_bytes?: number
}
type FirmwareProfile = { available: boolean; live: boolean; interactive?: boolean; upload?: FirmwareUploadFormatProfile; uart_input?: boolean; analog?: boolean; feedback?: boolean; limitations?: string }
export type FirmwareCapabilities = { revision: string; origin: 'hosted' | 'local'; available?: boolean; profiles?: Record<string, FirmwareProfile>; mcus: { ref: string; target: string; mpn?: string; pins: Record<string, string>; issues: string[] }[]; runs: FirmwareRun[]; targets?: string[]; flash?: Record<string, number>; assignments?: Record<string, { target: string; image: string }>; scenarios?: Record<string, Record<string, { digest: string; scenario: FirmwareScenario }>>; scenario_notes?: Record<string, Record<string, { title?: string | null; summary?: string | null }>>; devices?: string[]; uploads?: Record<string, FirmwareUpload>; times?: Record<string, FirmwareTimes>; endings?: FirmwareEndings; limits?: { start_ns: number; live_seconds: number; serial_bytes: number; longest_ns?: number; qualification_ns?: number }; human_io?: HumanIoPart[] }

export const FIRMWARE_UNAVAILABLE = 'Firmware runs are not available on this server.'
const C6_TARGET = 'esp32-c6-mini-1-n4'

export function firmwareUnavailableReason(capabilities: Partial<Pick<FirmwareCapabilities, 'origin' | 'available' | 'profiles'>> | null, target = ''): string {
  if (!capabilities || capabilities.origin === 'local') return ''
  const available = capabilities.profiles?.[target]?.available ?? (target === C6_TARGET ? false : capabilities.available)
  return available === false ? FIRMWARE_UNAVAILABLE : ''
}

export function firmwareSupportsLive({ profiles }: Pick<FirmwareCapabilities, 'profiles'>, target: string): boolean {
  const profile = profiles?.[target]
  return profile ? profile.live === true : target !== C6_TARGET
}

export function firmwareSupportsInteractive({ profiles }: Pick<FirmwareCapabilities, 'profiles'>, target: string): boolean {
  const profile = profiles?.[target]
  return profile ? profile.interactive === true : target !== C6_TARGET
}
export type FirmwareTrace = {
  events: FirmwareEvent[]; next: number; more: boolean
  /** Only for a page from a chip time: the last events of every pin, and the last reset, before the first event of the page. */
  state?: FirmwareEvent[]
}
export type FirmwareMark = { seq: number; at_ns: number; state: FirmwareEvent[] }
export type FirmwareMarks = { marks: FirmwareMark[]; events: number }

export function isCurrentLabRevision(requested: string, loaded: string, history: string[]): boolean {
  return !!history[0] && requested === history[0] && loaded === history[0]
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
    const y = event.level === 1 ? 4 : event.level === 0 ? 28 : 16
    return index ? `H ${x} V ${y}` : `M ${x} ${y}`
  }).join(' ')
}
