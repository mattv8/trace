import type { FirmwareSerial, SessionPhase } from './firmwareLive'
import type { LiveSession } from './liveSession'
import { serialNote } from './labSerial'

export function lastEventTime(events: { at_ns: number }[]): number {
  return events.reduce((latest, event) => Math.max(latest, event.at_ns), 0)
}

export function axisEnd(run: { kind: string; scenario: { end_ns: number } }, events: { at_ns: number }[]): number {
  return run.kind === 'live' ? Math.max(1_000_000_000, lastEventTime(events)) : run.scenario.end_ns
}

export function pressBlock(input: { canWrite: boolean; current: boolean; phase: SessionPhase; injectable: number[]; gpio: number | null }): string {
  if (!input.canWrite) return 'Only owners and editors can press buttons.'
  if (!input.current) return 'The design changed. Power off and on again to press buttons.'
  if (input.phase !== 'on') return 'The device is not on yet.'
  if (input.gpio === null || !input.injectable.includes(input.gpio)) return `Can't be pressed now: the firmware isn't reading ${input.gpio === null ? 'this pin' : `GPIO${input.gpio}`}.`
  return ''
}

export function serialView({ session, serial, status, loading }: { session: LiveSession | null; serial: FirmwareSerial | null; status: string; loading: boolean }): { text?: string; pieces?: Uint8Array[]; live: boolean; caption: string; note: string } {
  if (session && session.phase !== 'off') return {
    pieces: session.pieces, live: true, caption: 'As the firmware prints it',
    note: session.serialTruncated ? 'Only the first 256 KiB are kept.' : serialNote(session.serialBytes, session.serialBytes, false, true),
  }
  if (serial) return {
    text: serial.text, live: false, caption: serial.truncated ? 'First part of the text, not on the time axis' : 'Complete text, not on the time axis',
    note: serialNote(new TextEncoder().encode(serial.text).length, serial.bytes, serial.truncated, false),
  }
  const caption = 'Complete text, not on the time axis'
  if (session && loading) return { pieces: session.pieces, live: false, caption, note: '' }
  if (loading) return { text: '', live: false, caption, note: '' }
  if (status === 'queued' || status === 'running') return { text: '', live: false, caption, note: 'Serial output appears when the run has finished.' }
  return { text: '', live: false, caption, note: serialNote(0, 0, false, false) }
}
