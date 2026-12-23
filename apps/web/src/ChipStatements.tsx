import { useEffect, useRef } from 'react'
import type { ReactNode } from 'react'
import { MetaRow } from './MetaRow'
import { openAncestorDetails } from './openDetails'
import { bestSupplierMatch, chipElementId, compareRefs, selectedChipCount, supplierButtonLabel } from './chips'
import type {
  AcceptedChip, CatalogMatch, ChipDraft, ChipEntry, ChipFieldErrors, ChipKind, ChipSave, ChipsAnswer,
  ChipsState, StatedChip, SupplierAnswer, SupplierLookup, SupplierMatch,
} from './chips'
import type { ChipsActions } from './useChips'

type Access = 'write' | 'viewer' | 'older'

interface Ctx {
  state: ChipsState
  actions: ChipsActions
  answer: ChipsAnswer
  access: Access
}

export interface ChipStatementsProps {
  state: ChipsState
  actions: ChipsActions
  access: Access
  assignedFirmware: string[]
}

const INTRO = "Does the maker deliver this chip ready to use, or do you have to load a program into it? Tick each chip that this design uses as delivered; a chip may carry the maker's own firmware, like a USB bridge, as long as you load nothing into it."
const MCU_NOTE = 'Microcontrollers are not listed here; they need firmware evidence below.'
const NO_LIBRARY = "KiCad's library is not installed on this server, so Trace cannot accept or prepare chips by itself. Add a link and a sentence for each chip."
const VIEWER_NOTE = 'Viewers cannot confirm statements.'
const OLDER_NOTE = 'This is an older revision. Statements can only be added to the latest one.'
const CONSEQUENCE = 'Confirming saves a new revision. Its pin and PCBWay reviews start again, and firmware assignments and tests do not carry over, so confirm chips before you assign firmware.'
const REASON_HINT = 'One sentence in your own words.'
const KIND_BADGE: Record<ChipKind, { tone: string; word: string }> = {
  prepared: { tone: 'info', word: 'Prepared' },
  missing: { tone: 'warning', word: 'Needs link' },
  blocked: { tone: 'neutral', word: 'Check' },
}
const MATCH_WORD = { exact: 'exact match', pattern: 'pattern match', base: 'base match' } as const

const isWebLink = (source: string) => /^https?:\/\//.test(source.trim())
const describedBy = (...ids: (string | undefined)[]) => ids.filter(Boolean).join(' ') || undefined
const refsOf = (entry: ChipEntry) => entry.chips.map(chip => chip.ref).join(', ')
const isFilled = (draft: ChipDraft | undefined) => !!draft && draft.reason.trim() !== '' && draft.source.trim() !== ''

function listNames(names: string[]): string {
  if (names.length < 2) return names[0] ?? ''
  return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`
}

function viewOf(state: ChipsState): 'loading' | 'error' | 'empty' | 'ready' {
  if (state.load === 'error') return 'error'
  if (state.load === 'loading' || !state.answer) return 'loading'
  return state.answer.open.length === 0 ? 'empty' : 'ready'
}

/** A request that already waits when the section opens is cleared, not followed: the person may be on another tab. */
export function shouldFocus(focusId: string | null, firstRun: boolean): boolean {
  return !!focusId && !firstRun
}

function ChipFocus({ focusId, focused }: { focusId: string | null; focused: () => void }) {
  const mounted = useRef(false)
  useEffect(() => {
    const firstRun = !mounted.current
    mounted.current = true
    if (!focusId) return
    if (shouldFocus(focusId, firstRun)) {
      const target = document.getElementById(focusId)
      openAncestorDetails(target)
      target?.focus()
    }
    focused()
  }, [focusId, focused])
  return null
}

export function ChipStatements({ state, actions, access, assignedFirmware }: ChipStatementsProps) {
  return <section id="package-chips" data-chips-state={viewOf(state)}>
    <ChipFocus focusId={state.focusId} focused={actions.focused} />
    {state.load === 'loading' && <p id="package-chips-loading" className="empty-state" data-inline>Checking chips…</p>}
    {state.load === 'error' && <ChipLoadError retry={actions.retry} />}
    {state.load === 'ready' && state.answer && <ChipReady ctx={{ state, actions, answer: state.answer, access }} assignedFirmware={assignedFirmware} />}
  </section>
}

export function chipTipContent(state: ChipsState): ReactNode {
  if (state.load !== 'ready' || !state.answer) return null
  const confirmable = state.entries.some(entry => entry.kind !== 'blocked')
  const open = state.answer.open.length > 0
  if (!confirmable && !open) return null
  return <>
    {confirmable && <p id="package-chips-intro">{INTRO}</p>}
    {open && <p id="package-chips-mcu-note" className="muted">{MCU_NOTE}</p>}
  </>
}

function ChipLoadError({ retry }: { retry: () => void }) {
  return <div id="package-chips-error" role="alert">
    <span className="badge" data-status="fail">Error</span>{' Could not load the chips.'}
    <button id="package-chips-retry" type="button" className="btn" data-variant="secondary" onClick={() => retry()}>Retry</button>
  </div>
}

function ChipReady({ ctx, assignedFirmware }: { ctx: Ctx; assignedFirmware: string[] }) {
  const { state, answer, access } = ctx
  const writable = access === 'write'
  const saving = state.save.status === 'saving'
  const confirmable = state.entries.some(entry => entry.kind !== 'blocked')
  const preparedChips = state.entries.filter(entry => entry.kind === 'prepared').reduce((count, entry) => count + entry.chips.length, 0)
  const nothingOpen = answer.open.length === 0
  return <>
    {!nothingOpen && !answer.catalog.available && <div id="package-chips-no-library" className="banner" data-tone="info">{NO_LIBRARY}</div>}
    {!writable && !nothingOpen && <p id="package-chips-read-only" className="muted">{access === 'older' ? OLDER_NOTE : VIEWER_NOTE}</p>}
    {writable && preparedChips > 0 && <div id="package-chips-toolbar">
      <button id="package-chips-select-prepared" type="button" className="btn" data-variant="link" aria-disabled={saving}
        onClick={() => { if (!saving) ctx.actions.selectPrepared() }}>{`Select all prepared (${preparedChips})`}</button>
    </div>}
    {state.entries.length > 0
      ? <div id="package-chips-open" role="list">{state.entries.map(entry => <ChipEntryRow key={entry.key} entry={entry} ctx={ctx} />)}</div>
      : answer.stated.length === 0 && answer.accepted.length === 0 && <p id="package-chips-none" className="empty-state" data-inline>No chips besides microcontrollers.</p>}
    {writable && confirmable && <ChipActions ctx={ctx} assignedFirmware={assignedFirmware} />}
    {state.save.status === 'failed' && <SaveError save={state.save} actions={ctx.actions} />}
    <ChipAccepted answer={answer} hasOpenEntries={state.entries.length > 0} />
  </>
}

function ChipEntryRow({ entry, ctx }: { entry: ChipEntry; ctx: Ctx }) {
  const { state, actions } = ctx
  const key = entry.key
  const first = entry.chips[0]
  const draft = state.drafts[key]
  const editable = ctx.access === 'write' && entry.kind !== 'blocked'
  const canFold = editable && (entry.kind === 'prepared' || isFilled(draft))
  const open = editable && (!canFold || state.expanded[key] === true)
  const refsId = chipElementId(entry, 'refs')
  const items: ReactNode[] = [<strong id={refsId} className="mono">{refsOf(entry)}</strong>]
  if (first.mpn) items.push(<span className="mono">{first.mpn}</span>)
  const badge = KIND_BADGE[entry.kind]
  const linkSource = !open && draft?.source.trim() ? draft.source : ''
  return <div className="record-row package-chip" role="listitem" data-chip-entry={key} data-chip-kind={entry.kind} aria-labelledby={refsId}>
    <ChipSelect entry={entry} ctx={ctx} draft={draft} editable={editable} />
    <div className="package-chip-body">
      <MetaRow items={items} />
      {first.note && <p data-chip-note={key}>{first.note}</p>}
      {!open && !!draft?.reason.trim() && <p>{draft?.reason}</p>}
      {(linkSource || canFold) && <div className="package-chip-links">
        {linkSource && <SourceLink hook={key} source={linkSource} />}
        {canFold && <button type="button" className="btn" data-variant="link" data-chip-edit={key} aria-expanded={open}
          aria-controls={open ? chipElementId(entry, 'fields') : undefined} onClick={() => actions.toggleExpanded(key)}>Edit</button>}
      </div>}
      {open && <ChipFields entry={entry} ctx={ctx} draft={draft} />}
    </div>
    <span className="badge" data-status={badge.tone}>{badge.word}</span>
  </div>
}

function ChipSelect({ entry, ctx, draft, editable }: { entry: ChipEntry; ctx: Ctx; draft: ChipDraft | undefined; editable: boolean }) {
  if (!editable || !draft) return <span className="package-chip-select" />
  const mpn = entry.chips[0].mpn
  const label = `${refsOf(entry)}${mpn ? ` ${mpn}` : ''} needs no program`
  return <label className="package-chip-select">
    <input type="checkbox" data-chip-select={entry.key} aria-label={label} checked={draft.selected}
      disabled={ctx.state.save.status === 'saving'} onChange={() => ctx.actions.toggle(entry.key)} />
    <span>No program</span>
  </label>
}

function SourceLink({ hook, source }: { hook: string; source: string }) {
  const url = source.trim()
  if (!isWebLink(url)) return <span data-chip-source={hook}>{url}</span>
  return <a className="btn" data-variant="link" data-chip-source={hook} href={url} target="_blank" rel="noreferrer" title={url}>Datasheet ↗</a>
}

function ChipFields({ entry, ctx, draft }: { entry: ChipEntry; ctx: Ctx; draft: ChipDraft | undefined }) {
  if (!draft) return null
  const { state, actions, answer } = ctx
  const key = entry.key
  const saving = state.save.status === 'saving'
  const errors: ChipFieldErrors = state.errors[key] ?? { reason: null, source: null }
  const reasonErrorId = chipElementId(entry, 'reason-error')
  const sourceErrorId = chipElementId(entry, 'source-error')
  const hintId = chipElementId(entry, 'reason-hint')
  return <div id={chipElementId(entry, 'fields')} data-chip-fields className="package-chip-fields">
    {entry.kind === 'missing' && <p data-chip-missing={key}>{answer.catalog.available
      ? "Not in KiCad's library. Add the datasheet link and one sentence." : 'Add the datasheet link and one sentence.'}</p>}
    {entry.chips[0].found && <ChipFacts entry={entry} found={entry.chips[0].found} catalog={answer.catalog} />}
    {entry.kind === 'missing' && answer.suppliers.length > 0 && <SupplierLookup entry={entry} ctx={ctx} />}
    <label className="field-label">Why it needs no program
      <textarea id={chipElementId(entry, 'reason')} className="field-control package-chip-reason" data-chip-field="reason" rows={3} maxLength={256}
        placeholder="Solid-state relay with no memory." value={draft.reason} disabled={saving} aria-invalid={errors.reason ? true : undefined}
        aria-describedby={describedBy(hintId, errors.reason ? reasonErrorId : undefined)}
        onChange={event => actions.edit(key, 'reason', event.target.value)} />
    </label>
    <p id={hintId} className="muted">{REASON_HINT}</p>
    {errors.reason && <p id={reasonErrorId}><span className="badge" data-status="fail">Error</span>{` ${errors.reason}`}</p>}
    <label className="field-label">Datasheet or catalog link
      <input id={chipElementId(entry, 'source')} className="field-control" data-chip-field="source" type="url" inputMode="url"
        autoComplete="off" spellCheck={false} placeholder="https://" value={draft.source} disabled={saving}
        aria-invalid={errors.source ? true : undefined} aria-describedby={errors.source ? sourceErrorId : undefined}
        onChange={event => actions.edit(key, 'source', event.target.value)} />
    </label>
    {errors.source && <p id={sourceErrorId}><span className="badge" data-status="fail">Error</span>{` ${errors.source}`}</p>}
  </div>
}

function ChipFacts({ entry, found, catalog }: { entry: ChipEntry; found: CatalogMatch; catalog: ChipsAnswer['catalog'] }) {
  const version = catalog.version ? ` ${catalog.version}` : ''
  return <dl className="kv" data-chip-facts={entry.key}>
    <dt>Catalog</dt><dd>{`${catalog.label}${version}`}</dd>
    <dt>Entry</dt><dd>{`${found.name}, ${MATCH_WORD[found.match]}`}</dd>
    {!!found.category && <><dt>Category</dt><dd>{found.category}</dd></>}
    {!!found.description && <><dt>Description</dt><dd>{found.description}</dd></>}
  </dl>
}

function SupplierLookup({ entry, ctx }: { entry: ChipEntry; ctx: Ctx }) {
  const { state, actions, answer } = ctx
  const key = entry.key
  const lookup = state.lookups[key]
  const disabled = state.save.status === 'saving' || lookup?.status === 'asking'
  const hintId = chipElementId(entry, 'suppliers-hint')
  const label = lookup?.status === 'asking' ? 'Asking…' : lookup ? 'Ask again' : supplierButtonLabel(answer.suppliers)
  return <div className="package-chip-lookup">
    <button type="button" className="btn" data-variant="secondary" data-chip-suppliers={key} aria-disabled={disabled}
      aria-describedby={lookup ? undefined : hintId} onClick={() => { if (!disabled) actions.askSuppliers(key) }}>{label}</button>
    {!lookup && <p id={hintId} className="muted">{'Sends the part number. Counts against your lookup limit.'}</p>}
    <div id={chipElementId(entry, 'suppliers')} data-chip-suppliers-result aria-live="polite">
      <SupplierResult entry={entry} ctx={ctx} lookup={lookup} />
    </div>
  </div>
}

function SupplierResult({ entry, ctx, lookup }: { entry: ChipEntry; ctx: Ctx; lookup: SupplierLookup | undefined }) {
  const names = listNames(ctx.answer.suppliers)
  if (!lookup) return null
  if (lookup.status === 'asking') return <p>{`Asking ${names}…`}</p>
  if (lookup.status === 'failed') return <p><span className="badge" data-status="fail">Error</span>{` Could not ask ${names}. Try again later.`}</p>
  return <SupplierFound entry={entry} ctx={ctx} answer={lookup.answer} linkFilled={lookup.linkFilled} />
}

function SupplierFound({ entry, ctx, answer, linkFilled }: { entry: ChipEntry; ctx: Ctx; answer: SupplierAnswer; linkFilled: boolean }) {
  const best = bestSupplierMatch(answer)
  const failed = answer.sources.filter(source => source.status !== 'ok')
  const more = answer.matches.length - 1
  return <>
    {best
      ? <BestMatch entry={entry} ctx={ctx} match={best} linkFilled={linkFilled} />
      : failed.length === 0 && <p>{`${listNames(ctx.answer.suppliers)} ${ctx.answer.suppliers.length > 1 ? 'have' : 'has'} no entry for ${answer.mpn}.`}</p>}
    {failed.map(source => <p key={source.label}>
      <span className="badge" data-status="warning">Not answered</span>
      {` ${source.message ? `${source.label}: ${source.message}` : source.label}`}
    </p>)}
    {more > 0 && <p className="muted">{`${more} more matches`}</p>}
  </>
}

function BestMatch({ entry, ctx, match, linkFilled }: { entry: ChipEntry; ctx: Ctx; match: SupplierMatch; linkFilled: boolean }) {
  const saving = ctx.state.save.status === 'saving'
  return <>
    <dl className="kv">
      <dt>Supplier</dt><dd>{match.catalog}</dd>
      <dt>Part</dt><dd>{[match.manufacturer, match.name].filter(Boolean).join(' ')}</dd>
      {!!match.category && <><dt>Category</dt><dd>{match.category}</dd></>}
      {!!match.description && <><dt>Description</dt><dd>{match.description}</dd></>}
    </dl>
    <p className="muted">{`Text from ${match.catalog}, shown for reading only. Write the sentence yourself.`}</p>
    {match.link && (linkFilled
      ? <p className="muted" data-chip-link-filled={entry.key}>{`Link filled in from ${match.catalog}.`}</p>
      : <button type="button" className="btn" data-variant="link" data-chip-use-link={entry.key} aria-disabled={saving}
        onClick={() => { if (!saving) ctx.actions.useSupplierLink(entry.key) }}>{`Use ${match.catalog}'s link`}</button>)}
  </>
}

function ChipActions({ ctx, assignedFirmware }: { ctx: Ctx; assignedFirmware: string[] }) {
  const { state, actions } = ctx
  const count = selectedChipCount(state)
  const saving = state.save.status === 'saving'
  const disabled = saving || count === 0
  const warned = assignedFirmware.length > 0
  const label = saving ? 'Saving…' : count === 0 ? 'Confirm chips' : count === 1 ? 'Confirm 1 chip' : `Confirm ${count} chips`
  return <div id="package-chips-actions" className="package-chips-actions">
    {warned
      ? <div id="package-chips-firmware-warning" className="banner" data-tone="warning">{`This revision has firmware assigned to ${assignedFirmware.join(', ')}. Confirming starts a new revision without it: you assign the firmware and run the tests again, and the pin and PCBWay reviews reopen.`}</div>
      : <p id="package-chips-consequence">{CONSEQUENCE}</p>}
    <button id="package-chips-confirm" type="button" className="btn" data-variant="secondary" aria-disabled={disabled}
      aria-describedby={describedBy(warned ? 'package-chips-firmware-warning' : 'package-chips-consequence', count === 0 ? 'package-chips-confirm-hint' : undefined)}
      onClick={() => { if (!disabled) actions.confirm() }}>{label}</button>
    {count === 0 && <p id="package-chips-confirm-hint" className="muted">Tick at least one chip.</p>}
  </div>
}

function SaveError({ save, actions }: { save: Extract<ChipSave, { status: 'failed' }>; actions: ChipsActions }) {
  return <div id="package-chips-save-error" role="alert">
    <span className="badge" data-status="fail">Not saved</span>{` ${save.message}`}
    {save.conflict && <button id="package-chips-reload" type="button" className="btn" data-variant="link" onClick={() => actions.loadLatest()}>Load latest and keep my entries</button>}
  </div>
}

function ChipAccepted({ answer, hasOpenEntries }: { answer: ChipsAnswer; hasOpenEntries: boolean }) {
  const rows = [
    ...answer.accepted.map(chip => ({ ref: chip.ref, node: <KicadRow key={`kicad-${chip.ref}`} chip={chip} /> })),
    ...answer.stated.map(chip => ({ ref: chip.ref, node: <StatedRow key={`stated-${chip.ref}`} chip={chip} /> })),
  ].sort((a, b) => compareRefs(a.ref, b.ref))
  if (rows.length === 0) return null
  return <section id="package-chips-accepted">
    {hasOpenEntries && <h5 className="package-panel-title">Accepted <span className="badge" data-status="neutral" data-variant="count">{rows.length}</span></h5>}
    <div id="package-chips-accepted-list" role="list">{rows.map(row => row.node)}</div>
  </section>
}

function KicadRow({ chip }: { chip: AcceptedChip }) {
  const version = chip.version ? ` ${chip.version}` : ''
  return <div className="record-row package-chip-accepted" role="listitem" data-chip-accepted={chip.ref}>
    <span className="badge" data-status="pass" data-variant="tag">KiCad</span>
    <div>
      <MetaRow items={[<strong className="mono">{chip.ref}</strong>, <span className="mono">{chip.mpn}</span>, <span>{chip.category}</span>]} />
      <p className="muted">{`Accepted from ${chip.catalog}${version}, ${chip.category} (entry ${chip.entry})`}</p>
      {chip.description && <p>{chip.description}</p>}
      <div className="package-chip-links"><SourceLink hook={chip.ref} source={chip.source} /></div>
    </div>
  </div>
}

function StatedRow({ chip }: { chip: StatedChip }) {
  return <div className="record-row package-chip-accepted" role="listitem" data-chip-accepted={chip.ref}>
    <span className="badge" data-status="pass" data-variant="tag">Stated</span>
    <div>
      <MetaRow items={[<strong className="mono">{chip.ref}</strong>, <span className="mono">{chip.mpn}</span>]} />
      <p>{chip.reason}</p>
      <div className="package-chip-links"><SourceLink hook={chip.ref} source={chip.source} /></div>
      <p className="muted">Stated in the design</p>
    </div>
  </div>
}
