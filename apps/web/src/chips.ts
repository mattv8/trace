import type { Finding } from './types'
import type { FirmwareQualification } from './firmwareLive'
import { ApiError, NetworkError } from './api'

export interface ChipStatement { reason: string; source: string }
export interface StatedChip extends ChipStatement { ref: string; mpn: string }
export interface AcceptedChip {
  ref: string; mpn: string; catalog: string; version: string | null
  category: string; entry: string; description: string | null; source: string
}
export interface CatalogMatch {
  name: string; match: 'exact' | 'pattern' | 'base'; category: string | null
  description: string | null; datasheet: string | null
}
export interface OpenChip {
  ref: string; mpn: string | null; value: string | null; can_declare: boolean
  found: CatalogMatch | null; statement: ChipStatement | null; note: string | null
}
export interface ChipsAnswer {
  revision: string
  catalog: { label: string; version: string | null; available: boolean }
  suppliers: string[]; stated: StatedChip[]; accepted: AcceptedChip[]; open: OpenChip[]
}
export interface DeclareChipsRequest { expected: string; statements: Record<string, ChipStatement> }
export interface DeclareChipsAnswer { revision: string; findings: Finding[] }
export interface SupplierMatch {
  catalog: string; name: string; match: 'exact' | 'pattern' | 'base'
  manufacturer: string | null; category: string | null; description: string | null; link: string | null
}
export interface SupplierAnswer {
  mpn: string; matches: SupplierMatch[]
  sources: { label: string; status: string; message: string | null }[]
}

export type ChipKind = 'prepared' | 'missing' | 'blocked'
export interface ChipEntry { key: string; kind: ChipKind; chips: OpenChip[] }
export interface ChipDraft extends ChipStatement { selected: boolean }

export type SupplierLookup =
  | { status: 'asking' }
  | { status: 'answered'; answer: SupplierAnswer; linkFilled: boolean }
  | { status: 'failed' }
export interface ChipFieldErrors { reason: string | null; source: string | null }
export type ChipSave =
  | { status: 'idle' }
  | { status: 'saving' }
  | { status: 'saved' }
  | { status: 'failed'; message: string; conflict: boolean }
export interface ChipsState {
  load: 'loading' | 'ready' | 'error'
  answer: ChipsAnswer | null
  entries: ChipEntry[]
  drafts: Record<string, ChipDraft>
  expanded: Record<string, boolean>
  lookups: Record<string, SupplierLookup>
  errors: Record<string, ChipFieldErrors>
  save: ChipSave
  announcement: string
  focusId: string | null
}
export type ChipsAction =
  | { type: 'loading' }
  | { type: 'loaded'; answer: ChipsAnswer }
  | { type: 'loadFailed' }
  | { type: 'toggled'; key: string }
  | { type: 'preparedSelected' }
  | { type: 'expansionToggled'; key: string }
  | { type: 'edited'; key: string; field: 'reason' | 'source'; value: string }
  | { type: 'suppliersAsked'; key: string }
  | { type: 'suppliersAnswered'; key: string; answer: SupplierAnswer }
  | { type: 'suppliersFailed'; key: string }
  | { type: 'supplierLinkUsed'; key: string }
  | { type: 'invalid'; errors: Record<string, ChipFieldErrors> }
  | { type: 'saving' }
  | { type: 'saved'; revision: string; count: number }
  | { type: 'saveFailed'; error: unknown }
  | { type: 'focused' }

export const initialChipsState: ChipsState = {
  load: 'loading', answer: null, entries: [], drafts: {}, expanded: {}, lookups: {},
  errors: {}, save: { status: 'idle' }, announcement: '', focusId: null,
}
export function selectedChipCount(state: ChipsState): number {
  return state.entries.reduce((count, entry) => count + (entry.kind !== 'blocked' && state.drafts[entry.key]?.selected ? entry.chips.length : 0), 0)
}

export function selectionErrors(state: ChipsState): Record<string, ChipFieldErrors> {
  const errors: Record<string, ChipFieldErrors> = {}
  for (const entry of state.entries) {
    const draft = state.drafts[entry.key]
    if (entry.kind === 'blocked' || !draft?.selected) continue
    const reason = reasonError(draft.reason)
    const source = sourceError(draft.source)
    if (reason || source) errors[entry.key] = { reason, source }
  }
  return errors
}

export function chipElementId(entry: ChipEntry, part: 'refs' | 'fields' | 'reason' | 'reason-hint' | 'reason-error' | 'source' | 'source-error' | 'suppliers' | 'suppliers-hint'): string {
  return `package-chip-${entry.chips[0].ref}-${part}`
}

export function firmwareRefs(qualification: FirmwareQualification | null): string[] {
  return [...new Set(qualification?.rows.filter(row => row.image.trim()).map(row => row.ref) ?? [])].sort(compareRefs)
}

function loadedChips(state: ChipsState, answer: ChipsAnswer): ChipsState {
  const entries = groupChips(answer.open)
  // Drafts of entries that left the answer stay, so their text comes back with the entry.
  const drafts: Record<string, ChipDraft> = { ...state.drafts }
  const expanded: Record<string, boolean> = {}
  for (const entry of entries) {
    expanded[entry.key] = entry.kind === 'missing'
    if (entry.kind !== 'blocked' && !drafts[entry.key]) {
      drafts[entry.key] = {
        reason: entry.chips[0].statement?.reason ?? '',
        source: entry.chips[0].statement?.source ?? '',
        selected: false,
      }
    }
  }
  const count = entries.reduce((sum, entry) => sum + (entry.kind === 'blocked' ? 0 : entry.chips.length), 0)
  return {
    ...state, load: 'ready', answer, entries, drafts, expanded, lookups: {}, errors: {},
    announcement: state.save.status === 'saved' ? state.announcement : `Chips loaded: ${count || 'none'} to confirm.`,
    save: state.save.status === 'saved' ? { status: 'idle' } : state.save,
  }
}

function saveError(error: unknown): ChipSave {
  const fallback = 'The server did not accept these statements. Check each link and sentence, or reload the page: a chip may have changed.'
  const status = error instanceof ApiError ? error.status : null
  const message = error instanceof NetworkError ? 'Trace could not be reached. Try again.'
    : status === 403 ? 'You cannot change this project.'
      : status === 409 ? 'Someone saved a new revision while you were working.' : fallback
  return { status: 'failed', message, conflict: status === 409 }
}

function withSupplierLink(state: ChipsState, key: string, link: string): ChipsState {
  const draft = state.drafts[key]
  if (!draft) return state
  const errors = state.errors[key]
  return {
    ...state, drafts: { ...state.drafts, [key]: { ...draft, source: link, selected: true } },
    errors: errors ? { ...state.errors, [key]: { ...errors, source: null } } : state.errors,
  }
}

export function chipsReducer(state: ChipsState, action: ChipsAction): ChipsState {
  switch (action.type) {
    case 'loading':
      return { ...state, load: 'loading', lookups: {}, errors: {}, save: state.save.status === 'failed' ? { status: 'idle' } : state.save }
    case 'loaded': return loadedChips(state, action.answer)
    case 'loadFailed': return { ...state, load: 'error' }
    case 'toggled': {
      const draft = state.drafts[action.key]
      return draft ? { ...state, drafts: { ...state.drafts, [action.key]: { ...draft, selected: !draft.selected } } } : state
    }
    case 'preparedSelected': {
      const drafts = { ...state.drafts }
      for (const entry of state.entries) {
        if (entry.kind === 'prepared' && drafts[entry.key]) drafts[entry.key] = { ...drafts[entry.key], selected: true }
      }
      return { ...state, drafts }
    }
    case 'expansionToggled':
      return { ...state, expanded: { ...state.expanded, [action.key]: !state.expanded[action.key] } }
    case 'edited': {
      const draft = state.drafts[action.key]
      if (!draft) return state
      const value = action.field === 'reason' ? action.value.replace(/\r\n|\s/g, ' ') : action.value
      const errors = state.errors[action.key]
      return {
        ...state, drafts: { ...state.drafts, [action.key]: { ...draft, [action.field]: value, selected: true } },
        errors: errors ? { ...state.errors, [action.key]: { ...errors, [action.field]: null } } : state.errors,
      }
    }
    case 'suppliersAsked':
      return { ...state, lookups: { ...state.lookups, [action.key]: { status: 'asking' } } }
    case 'suppliersFailed':
      return { ...state, lookups: { ...state.lookups, [action.key]: { status: 'failed' } } }
    case 'suppliersAnswered': {
      const draft = state.drafts[action.key]
      if (!draft) return state
      const link = bestSupplierMatch(action.answer)?.link
      const linkFilled = Boolean(link && !draft.source.trim())
      const next = linkFilled && link ? withSupplierLink(state, action.key, link) : state
      return { ...next, lookups: { ...next.lookups, [action.key]: { status: 'answered', answer: action.answer, linkFilled } } }
    }
    case 'supplierLinkUsed': {
      const lookup = state.lookups[action.key]
      const link = lookup?.status === 'answered' ? bestSupplierMatch(lookup.answer)?.link : null
      return link ? withSupplierLink(state, action.key, link) : state
    }
    case 'invalid': {
      const expanded = { ...state.expanded }
      let focusId: string | null = null
      for (const entry of state.entries) {
        const errors = action.errors[entry.key]
        if (!errors || (!errors.reason && !errors.source)) continue
        expanded[entry.key] = true
        if (!focusId) focusId = chipElementId(entry, errors.reason ? 'reason' : 'source')
      }
      return { ...state, errors: action.errors, expanded, focusId }
    }
    case 'saving': return { ...state, save: { status: 'saving' } }
    case 'saved': {
      const sent = new Set(state.entries.filter(entry => entry.kind !== 'blocked' && state.drafts[entry.key]?.selected).map(entry => entry.key))
      const drafts = Object.fromEntries(Object.entries(state.drafts).filter(([key]) => !sent.has(key)))
      return {
        ...state, drafts, save: { status: 'saved' }, focusId: 'package-chips-title',
        announcement: `Saved statements for ${action.count} ${action.count === 1 ? 'chip' : 'chips'} in revision ${action.revision.slice(0, 12)}.`,
      }
    }
    case 'saveFailed': return { ...state, save: saveError(action.error) }
    case 'focused': return { ...state, focusId: null }
  }
}

export function chipKind(chip: OpenChip): ChipKind {
  if (!chip.can_declare) return 'blocked'
  return chip.statement ? 'prepared' : 'missing'
}

export const compareRefs = (a: string, b: string) => a.localeCompare(b, undefined, { numeric: true })
const kindOrder: Record<ChipKind, number> = { prepared: 0, missing: 1, blocked: 2 }

/**
 * A key from the entry alone: the MPN; the MPN with its first ref when it has a note; the ref without MPN.
 * Prepared and blocked entries add their kind, so a missing and a prepared chip with one MPN never share a key.
 */
function entryKey(entry: ChipEntry): string {
  const first = entry.chips[0]
  if (!first.mpn) return `ref:${first.ref}`
  if (first.note) return `${first.mpn}:${first.ref}`
  return entry.kind === 'missing' ? first.mpn : `${first.mpn}:${entry.kind}`
}

export function groupChips(chips: OpenChip[]): ChipEntry[] {
  const groups = new Map<string, ChipEntry>()
  for (const chip of [...chips].sort((a, b) => compareRefs(a.ref, b.ref))) {
    const kind = chipKind(chip)
    const identity = JSON.stringify([chip.mpn || null, kind, chip.note, chip.mpn ? null : chip.ref])
    const group = groups.get(identity)
    if (group) group.chips.push(chip)
    else groups.set(identity, { key: '', kind, chips: [chip] })
  }
  const entries = [...groups.values()].sort((a, b) =>
    kindOrder[a.kind] - kindOrder[b.kind] || compareRefs(a.chips[0].ref, b.chips[0].ref))
  for (const entry of entries) entry.key = entryKey(entry)
  return entries
}

export function reasonError(value: string): string | null {
  const reason = value.trim()
  if (!reason) return 'Write one sentence.'
  if (reason.length > 256) return 'Keep it under 256 characters.'
  if (/[\p{C}\p{Zl}\p{Zp}]/u.test(value)) return 'Use one line of plain text.'
  return null
}

export function sourceError(value: string): string | null {
  const source = value.trim()
  if (source.length > 1024) return 'Use a link of at most 1024 characters.'
  const invalid = 'Enter an https:// link to the datasheet or catalog page.'
  if (!/^https:\/\/[^/?#]/.test(source) || /[\s\p{C}<>"`\\]/u.test(source)) return invalid
  try {
    const { username, password } = new URL(source)
    return username || password ? invalid : null
  } catch {
    return invalid
  }
}

export function statementsForSelection(entries: ChipEntry[], drafts: Record<string, ChipDraft>): Record<string, ChipStatement> {
  const statements: Record<string, ChipStatement> = {}
  for (const entry of entries) {
    const draft = drafts[entry.key]
    if (!draft?.selected || entry.kind === 'blocked') continue
    for (const chip of entry.chips) statements[chip.ref] = { reason: draft.reason.trim(), source: draft.source.trim() }
  }
  return statements
}

export function supplierButtonLabel(suppliers: string[]): string {
  if (suppliers.length < 2) return `Look up at ${suppliers[0] ?? ''}`
  return `Look up at ${suppliers.slice(0, -1).join(', ')} and ${suppliers[suppliers.length - 1]}`
}

export function bestSupplierMatch(answer: SupplierAnswer): SupplierMatch | null {
  return answer.matches[0] ?? null
}
