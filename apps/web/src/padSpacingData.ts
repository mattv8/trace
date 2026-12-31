import { PCBWAY_COLOR_OPTIONS, PCBWAY_COPPER_OPTIONS, PCBWAY_PROCESS_OPTIONS, undecidedPcbwayChoices } from './package'
import type { PcbwayChoices } from './types'

export const PAD_SPACING_CODE = 'pcbway_pad_spacing'
export type Status = 'below' | 'depends' | 'unverified'
export type Pair = { pads: [string, string]; side: 'top' | 'bottom'; gap_mm: number; exact: boolean; status: Status }
export type Limit = { process: string; outer_copper_oz: number; colors: string[]; minimum_mm: number }
export type Spacing = {
  status: Status; pairs: Pair[]; unmeasured_pads: string[]; choices: PcbwayChoices
  minimum_mm: number | null; limits: Limit[]; compatible_colors: string[]; source: string; verified_on: string
}

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
const strings = (value: unknown): value is string[] => Array.isArray(value) && value.every(item => typeof item === 'string')
const number = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0
const isStatus = (value: unknown): value is Status => value === 'below' || value === 'depends' || value === 'unverified'
export const colorLabel = (color: string) => PCBWAY_COLOR_OPTIONS.find(([value]) => value === color)?.[1] ?? color

function isChoices(value: unknown): value is PcbwayChoices {
  if (!isRecord(value)) return false
  return (value.process === null || PCBWAY_PROCESS_OPTIONS.some(([option]) => option === value.process))
    && (value.outer_copper_oz === null || PCBWAY_COPPER_OPTIONS.some(option => option === value.outer_copper_oz))
    && (value.solder_mask_color === null || PCBWAY_COLOR_OPTIONS.some(([option]) => option === value.solder_mask_color))
}

export function isPadSpacing(value: unknown): value is Spacing {
  if (!isRecord(value) || !isStatus(value.status)) return false
  return isChoices(value.choices)
    && Array.isArray(value.pairs) && value.pairs.every(pair => isRecord(pair) && strings(pair.pads) && pair.pads.length === 2
      && (pair.side === 'top' || pair.side === 'bottom') && number(pair.gap_mm) && typeof pair.exact === 'boolean' && isStatus(pair.status))
    && strings(value.unmeasured_pads) && (value.minimum_mm === null || number(value.minimum_mm))
    && Array.isArray(value.limits) && value.limits.every(limit => isRecord(limit) && typeof limit.process === 'string'
      && number(limit.outer_copper_oz) && strings(limit.colors) && number(limit.minimum_mm))
    && strings(value.compatible_colors) && typeof value.source === 'string' && /^https:\/\//.test(value.source)
    && typeof value.verified_on === 'string'
}

export function padSpacingLead(finding: { code: string; message: string; pad_spacing?: unknown }): string {
  if (finding.code !== PAD_SPACING_CODE || !isPadSpacing(finding.pad_spacing)) return finding.message
  const end = finding.message.indexOf('. ')
  return end < 0 ? finding.message : finding.message.slice(0, end + 1)
}

export function gap(value: number): string {
  const truncated = Math.floor(value * 10000 + 1e-8) / 10000
  const [whole, decimal = ''] = truncated.toFixed(4).split('.')
  return `${whole}.${decimal.replace(/0+$/, '').padEnd(2, '0')} mm`
}

const listed = (names: string[], conjunction: string) => [names.slice(0, -1).join(', '), ...names.slice(-1)].filter(Boolean).join(` ${conjunction} `)

export function nextStep(value: Spacing): string {
  const undecided = undecidedPcbwayChoices(value.choices)
  if (value.status === 'depends' && undecided.length) return `Decide the ${listed(undecided, 'and')}.`
  if (value.status === 'below' && value.compatible_colors.length) {
    return `Choose a ${listed(value.compatible_colors.map(color => colorLabel(color).toLowerCase()), 'or')} mask, or ask PCBWay to review the part.`
  }
  return 'Ask PCBWay to review the part.'
}
