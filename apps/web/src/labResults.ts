import type { FieldRunState } from './fieldApi'
import type { BenchPurpose, LabCheck } from './lab'
import { signalName } from './labGenerator'

type Tone = 'pass' | 'fail' | 'warning' | 'info' | 'neutral'
type Checks = { pass: number; fail: number; unknown: number }
type Settings = Record<string, string | number> | null

export const SOURCE_WORDS: Record<'page' | 'agent' | 'cli', string> = {
  page: 'From the page',
  agent: 'From an agent',
  cli: 'From the command line',
}

export function checkWords(checks: Checks): string[] {
  return [`${checks.fail} fail`, `${checks.unknown} not verified`, `${checks.pass} pass`]
}

export function resultTitle(summary: { settings: Settings; fault_case?: string }): string {
  const fault = summary.fault_case && `fault ${summary.fault_case}`
  return [settingsTitle(summary.settings) ?? 'Analysis', signalName(summary.settings), fault].filter(Boolean).join(', ')
}

function settingsTitle(settings: Settings): string | undefined {
  if (!settings) return undefined
  if (hasValue(settings.scenario)) return String(settings.scenario)
  if (hasValue(settings.bench)) return hasValue(settings.corner) ? `${settings.bench}, ${settings.corner}` : String(settings.bench)
  if (hasValue(settings.mode)) return String(settings.mode)
  return undefined
}

export function faultReplayNotice(faultCase: string): string {
  return `Experimental fault replay, case ${faultCase}. No physical validation. Cannot qualify a board for export.`
}

function hasValue(value: string | number | undefined): value is string | number {
  return value !== undefined && value !== ''
}

// A simulated result has no badge: nearly every result is one, so the badge would say nothing.
const STATUS_BADGES: Record<string, { word: string; tone: Tone }> = {
  partial: { word: 'Partial', tone: 'warning' },
  unavailable: { word: 'Unavailable', tone: 'neutral' },
}

type ResultBadge = { word: string; tone: Tone; variant?: 'tag' }

export function resultBadges(summary: { status: string | null; checks: Checks; fault_case?: string; purpose?: BenchPurpose }): ResultBadge[] {
  const badges: ResultBadge[] = []
  if (summary.purpose === 'diagnostic') badges.push({ word: 'Diagnostic', tone: 'neutral', variant: 'tag' })
  if (summary.status && summary.status !== 'simulated') badges.push(STATUS_BADGES[summary.status] ?? { word: summary.status, tone: 'neutral' })
  if (summary.fault_case) badges.push({ word: 'Experimental', tone: 'warning', variant: 'tag' })
  const count = countBadge(summary.checks)
  if (count) badges.push(count)
  return badges
}

const FIELD_WORDS: Record<FieldRunState, string> = {
  none: 'No fields', waiting: 'Fields waiting', recording: 'Calculating fields', calculating: 'Calculating fields',
  ready: '', evicted: 'Fields expired', failed: 'Fields failed', refused: 'No fields',
}

/** Why a result has no fields, where the server says it: the same words for a result whose fields were removed or replaced. */
const CODE_WORDS: Partial<Record<string, string>> = { STOPPED: 'Fields stopped', EVICTED: 'Fields expired', REPLACED: 'Fields replaced' }

/** What the list says about the fields of a result. Nothing when they are ready or cannot exist. */
export function fieldWords({ status, fields, fields_code: code }: { status: string | null; fields?: FieldRunState; fields_code?: string | null }): string {
  if (fields === 'none' && code && CODE_WORDS[code]) return CODE_WORDS[code]
  return fields && status !== 'unavailable' ? FIELD_WORDS[fields] : ''
}

/** The counts of a result's checks, with the names of the failed ones. */
export type CheckTally = Checks & { failed: string[] }

export function tallyChecks(checks: LabCheck[]): CheckTally {
  const count = (status: LabCheck['status']) => checks.filter(check => check.status === status).length
  return { pass: count('pass'), fail: count('fail'), unknown: count('unknown'), failed: checks.filter(check => check.status === 'fail').map(check => check.name) }
}

/** The one count that matters most: what failed, else what is not verified, else what passed. */
export function countBadge(checks: Checks): { word: string; tone: Tone } | undefined {
  if (checks.fail > 0) return { word: `${checks.fail} fail`, tone: 'fail' }
  if (checks.unknown > 0) return { word: `${checks.unknown} not verified`, tone: 'warning' }
  if (checks.pass > 0) return { word: `${checks.pass} pass`, tone: 'pass' }
  return undefined
}

export function groupResults<T extends { revision: string }>(results: T[], revision: string): { current: T[]; older: T[] } {
  return {
    current: results.filter((result) => result.revision === revision),
    older: results.filter((result) => result.revision !== revision),
  }
}

type Comparable = { id: string; revision: string; created: string; settings: unknown; fault_case?: string; stimulus_sha256?: string | null; purpose?: BenchPurpose; diagnostic_suite_digest?: string | null }

export function previousResult<T extends Comparable>(results: T[], current: T): T | undefined {
  const currentTime = Date.parse(current.created)
  const key = canonicalJson(current.settings)
  return results
    .filter((result) => result.revision === current.revision && Date.parse(result.created) < currentTime && canonicalJson(result.settings) === key && sameRunIdentity(result, current))
    .reduce<T | undefined>((newest, result) => (!newest || Date.parse(result.created) > Date.parse(newest.created) ? result : newest), undefined)
}

function sameRunIdentity(a: Comparable, b: Comparable): boolean {
  if (b.fault_case && !b.stimulus_sha256) return false
  return (a.purpose ?? 'release') === (b.purpose ?? 'release') && (a.diagnostic_suite_digest ?? null) === (b.diagnostic_suite_digest ?? null) && (a.fault_case ?? null) === (b.fault_case ?? null) && (a.stimulus_sha256 ?? null) === (b.stimulus_sha256 ?? null)
}

// Key order does not change the key, so settings that differ only in order compare equal.
function canonicalJson(value: unknown): string {
  return JSON.stringify(value, (_key, item: unknown) => (isPlainObject(item) ? sortKeys(item) : item))
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function sortKeys(object: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.keys(object).sort().map((key) => [key, object[key]]))
}

export function changedChecks(before: Record<string, string>, after: Record<string, string>): string[] {
  const names = new Set([...Object.keys(before), ...Object.keys(after)])
  return [...names].filter((name) => before[name] !== after[name]).sort()
}

export function comparisonLine(previous: { check_status: Record<string, string> } | undefined, current: { check_status: Record<string, string>; fault_case?: string }): string {
  if (!previous) return ''
  const changed = changedChecks(previous.check_status, current.check_status)
  const prefix = current.fault_case
    ? `Previous fault replay of case ${current.fault_case} with this trace and these settings:`
    : 'Previous result with these settings:'
  if (changed.length === 0) return `${prefix} no check changed.`
  const noun = changed.length === 1 ? 'check' : 'checks'
  return `${prefix} ${changed.length} ${noun} changed (${changed.join(', ')}).`
}
