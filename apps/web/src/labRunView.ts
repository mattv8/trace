import type { FirmwareRun, FirmwareSerial, SessionPhase } from './firmwareLive'
import type { LiveSession } from './liveSession'
import { RECORD_WORDS } from './labPins'
import { formatBytes, serialNote } from './labSerial'
import { isOpen, type RunSerial } from './runData'
import { heldBytes, partCount, SERIAL_PART_BYTES, type SerialTail } from './serialTail'
import { formatFirmwarePin } from './firmwarePins'

export function pressBlock(input: { canWrite: boolean; current: boolean; phase: SessionPhase; injectable: number[]; gpio: number | null; target?: string }): string {
  if (!input.canWrite) return 'Only owners and editors can press buttons.'
  if (!input.current) return 'The design changed. Power off and on again to press buttons.'
  if (input.phase !== 'on') return 'The device is not on yet.'
  if (input.gpio === null || !input.injectable.includes(input.gpio)) return `Can't be pressed now: the firmware isn't reading ${input.gpio === null ? 'this pin' : formatFirmwarePin(input.target ?? '', input.gpio)}.`
  return ''
}

const COMPLETE = 'Complete text, not on the time axis'
const AS_PRINTED = 'As the firmware prints it'
const NO_TEXT = { text: '', live: false, caption: COMPLETE, note: '' }

export type SerialText = { text?: string; tail?: SerialTail; live: boolean; caption: string; note: string; isLoading?: boolean }
type SerialInput = { session: LiveSession | null; serial: RunSerial | null; run: Pick<FirmwareRun, 'kind' | 'status'>; loading: boolean; /** Whether the run could not be loaded. */ hasFailed: boolean }

function growingText(tail: SerialTail, bytes: number): SerialText {
  const isCut = (tail.blocks[0]?.from ?? 0) > 0
  return { tail, live: true, caption: AS_PRINTED, note: isCut ? `Showing the last ${formatBytes(Math.min(heldBytes(tail), SERIAL_PART_BYTES))} of ${formatBytes(bytes)}.` : serialNote(heldBytes(tail), bytes, false, true) }
}

function storedText({ text, bytes, truncated }: FirmwareSerial): SerialText {
  return {
    text, live: false, caption: truncated ? 'First part of the text, not on the time axis' : COMPLETE,
    note: serialNote(new TextEncoder().encode(text).length, bytes, truncated, false),
  }
}

/** The text of a run, but for the parts of one that is too long to show at once. */
export function serialView({ session, serial, run, loading, hasFailed }: SerialInput): SerialText {
  const known = session?.isRecordKnown ? session : null
  if (known && known.phase !== 'off') return growingText(known.serial, known.serialBytes)
  if (serial && 'stored' in serial) return storedText(serial.stored)
  if (serial) return isOpen(run) ? growingText(serial.tail, serial.bytes)
    : { tail: serial.tail, live: false, caption: COMPLETE, note: serialNote(heldBytes(serial.tail), serial.bytes, false, false) }
  if (known && (loading || hasFailed)) return { ...growingText(known.serial, known.serialBytes), live: false }
  if (hasFailed) return { ...NO_TEXT, caption: RECORD_WORDS.failed }
  if (session ? !known : loading && run.status !== 'queued') return { ...NO_TEXT, caption: RECORD_WORDS.loading, isLoading: true }
  if (!isOpen(run)) return { ...NO_TEXT, note: serialNote(0, 0, false, false) }
  return run.kind === 'qualification'
    ? { ...NO_TEXT, note: 'Serial output appears when the run has finished.' }
    : { ...NO_TEXT, caption: AS_PRINTED, note: serialNote(0, 0, false, true) }
}

/** How many parts the text of an ended run is read in. */
export function serialParts(serial: RunSerial | null, run: Pick<FirmwareRun, 'status'>): number {
  return serial && 'bytes' in serial && !isOpen(run) ? partCount(serial.bytes) : 1
}
