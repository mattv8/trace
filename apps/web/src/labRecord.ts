import type { FirmwareCapabilities } from './firmwareLive'
import { minutesText, parseNumber } from './openRunTexts'

export const DEFAULT_CHIP_SECONDS = '10'
const NS_PER_SECOND = 1e9
const LEAST_SECONDS = 0.001
const SECONDS_PER_DAY = 86_400
const MINUTES_FROM_S = 120
/** Runs up to here are short: on a server with one emulator nobody waits long for them. */
const SHORT_SECONDS = 10

type ChipTime = { ns: number; problem?: undefined } | { ns?: undefined; problem: string }

/** The chip time that a typed number of seconds means, or what is wrong with it. */
export function readChipSeconds(text: string, longestNs: number): ChipTime {
  const seconds = parseNumber(text)
  if (seconds === null || seconds < LEAST_SECONDS) return { problem: 'Enter a number of seconds, at least 0.001.' }
  const ns = Math.round(seconds * NS_PER_SECOND)
  if (ns <= longestNs) return { ns }
  const mostSeconds = Math.floor(longestNs / NS_PER_SECOND)
  return { problem: `Enter at most ${mostSeconds} seconds (${Math.floor(mostSeconds / SECONDS_PER_DAY)} days).` }
}

/** The longest chip time that can be recorded, or null: an older server takes no chip time and always records the default one. */
export const longestChipTime = (limits: FirmwareCapabilities['limits']): number | null => limits?.longest_ns ?? null

/** What a start says of its chip time. An older server refuses a request that names one. */
export const chipTimeRequest = (limits: FirmwareCapabilities['limits'], endNs: number): { end_ns?: number } =>
  longestChipTime(limits) === null ? {} : { end_ns: endNs }

/** What Record does, beside its button. */
export function recordNote(ns: number, { isOn, places }: { isOn: boolean; places: number | null }): string {
  const seconds = ns / NS_PER_SECOND
  return [
    `Runs the firmware from power-on for ${seconds} s${seconds >= MINUTES_FROM_S ? ` (${minutesText(seconds)})` : ''} of the chip's own time, as fast as the emulator can, to replay.`,
    ...(isOn ? ['The device that is on stays on.'] : []),
    ...(places === 1 && seconds > SHORT_SECONDS ? ['Everything else waits for it, because this server has one emulator.'] : []),
    'Not evidence.',
  ].join(' ')
}
