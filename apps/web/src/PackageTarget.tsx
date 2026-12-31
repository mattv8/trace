import { useCallback, useEffect, useRef, useState, type MutableRefObject } from 'react'
import { formatRevision } from './RevisionSelect'
import { ApiError, type createApi } from './api'
import { InlineConfirm } from './accounts/shared'
import { InfoTip } from './InfoTip'
import { MetaRow } from './MetaRow'
import {
  PCBWAY_COLOR_OPTIONS, PCBWAY_COPPER_OPTIONS, PCBWAY_PROCESS_OPTIONS, PROFILE_LABELS, SCOPE_LABELS, fabricationAriaSummary, fabricationSummaryItems,
  isReservedProfileVendor, normalizedPcbwayChoices, resolveFabricationTarget, sameFabricationTarget, undecidedPcbwayChoices,
} from './package'
import type { FabricationProfile, FabricationScope, PcbwayChoices, PcbwayColor, PcbwayProcess, Project, ResolvedFabricationTarget } from './types'

const RESERVED_VENDOR_MESSAGE = 'Choose the matching manufacturer profile instead of naming it as a generic vendor.'
const UNCHANGED_CONFLICT_MESSAGE = 'Another revision was saved while updating. Check the current revision and try again.'
const SCOPE_DESCRIPTIONS: Record<FabricationScope, string> = {
  assembly: 'Gerbers and drill files, plus BOM, placement file and assembly drawing.',
  bare_board: 'Gerbers and drill files only. Assembly checks do not apply.',
}
const PROFILES = Object.keys(PROFILE_LABELS) as FabricationProfile[]

export interface TargetDraft {
  profile: FabricationProfile
  scope: FabricationScope
  vendor: string
  pcbway: PcbwayChoices
  /** The scope to return to when leaving OSH Park, which allows bare boards only. */
  prevScope: FabricationScope
}

export interface PackageTargetSession {
  draft: TargetDraft | null
  isEditing: boolean
  saving: boolean
  dirty: boolean
  /** The draft moves a board from assembly to bare board. */
  becomesBareBoard: boolean
  reservedVendor: boolean
  error: string
  conflict: ResolvedFabricationTarget | null
  confirming: boolean
  statusMessage: string
  /** Where focus should go after the next commit. The component clears it once it has focused. */
  focusRequest: MutableRefObject<'profile' | 'change' | null>
  open: () => void
  close: () => void
  setProfile: (profile: FabricationProfile) => void
  setScope: (scope: FabricationScope) => void
  setVendor: (vendor: string) => void
  setPcbway: (choices: PcbwayChoices) => void
  save: () => void
  keepEditing: () => void
  /** Escape from the page. Returns false when there is no target editor to close. */
  handleEscape: () => boolean
}

interface TargetBody { profile: FabricationProfile; scope: FabricationScope; vendor: string | null; pcbway?: PcbwayChoices }

function bodyOf({ profile, scope, vendor, pcbway }: TargetDraft): TargetBody {
  return { profile, scope, vendor: profile === 'generic' ? vendor.trim() || null : null, ...(profile === 'pcbway' ? { pcbway } : {}) }
}

function changedProfile(current: TargetDraft, profile: FabricationProfile): TargetDraft {
  if (profile === current.profile) return current
  if (profile === 'oshpark') return { ...current, profile, prevScope: current.scope, scope: 'bare_board' }
  return { ...current, profile, scope: current.profile === 'oshpark' ? current.prevScope : current.scope }
}

function messageOf(err: unknown): string {
  return err instanceof Error ? err.message : 'Could not save the manufacturing target.'
}

/** The target editor's state. It lives above Checks, which remounts with each revision. */
export function usePackageTargetSession(project: Project | null, api: ReturnType<typeof createApi>, isHistorical: boolean, onProjectUpdated: (saved: Project) => void, requestedRevision?: string): PackageTargetSession {
  const [draft, setDraft] = useState<TargetDraft | null>(null)
  const [baseline, setBaseline] = useState<ResolvedFabricationTarget | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState<ResolvedFabricationTarget | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [statusMessage, setStatusMessage] = useState('')
  const focusRequest = useRef<'profile' | 'change' | null>(null)
  /** The save in flight. Closing the editor or switching project or revision aborts it, so a late answer changes nothing. */
  const pendingSave = useRef<AbortController | null>(null)
  const sessionName = useRef<string | null>(null)
  sessionName.current = project?.name ?? null
  const projectName = project?.name ?? null
  const headRevision = project?.revision

  const cancelPendingSave = useCallback(() => {
    pendingSave.current?.abort()
    pendingSave.current = null
  }, [])

  const closeDraft = useCallback(() => {
    cancelPendingSave()
    setDraft(null); setBaseline(null); setSaving(false); setConfirming(false); setError(''); setConflict(null)
  }, [cancelPendingSave])

  // A target editor belongs to one project, so leaving it, even for none, drops its draft and its status.
  useEffect(() => {
    closeDraft()
    setStatusMessage('')
    focusRequest.current = null
  }, [projectName, closeDraft])

  // A background poll that moves the head keeps the draft; only a historical or explicitly chosen revision closes it.
  useEffect(() => {
    if (!isHistorical && requestedRevision === headRevision) return
    closeDraft()
  }, [isHistorical, requestedRevision, headRevision, closeDraft])

  useEffect(() => () => cancelPendingSave(), [cancelPendingSave])

  const dirty = !!draft && !!baseline && !sameFabricationTarget(bodyOf(draft), baseline)
  const becomesBareBoard = !!draft && draft.scope === 'bare_board' && baseline?.scope !== 'bare_board'
  const reservedVendor = !!draft && draft.profile === 'generic' && isReservedProfileVendor(draft.vendor)

  function fail(err: unknown) {
    setSaving(false)
    setError(messageOf(err))
  }

  function finish(saved: Project) {
    onProjectUpdated(saved)
    closeDraft()
    setStatusMessage(`Target saved as ${formatRevision(saved, saved.revision)}.`)
    focusRequest.current = 'change'
  }

  async function submit(name: string, body: TargetBody, expected: string, base: ResolvedFabricationTarget, mayRetry: boolean, signal: AbortSignal): Promise<void> {
    const live = () => !signal.aborted && sessionName.current === name
    try {
      const saved = await api.updateFabrication(name, { ...body, expected }, signal)
      if (live()) finish(saved)
    } catch (err) {
      if (!live()) return
      if (!(err instanceof ApiError && err.status === 409)) return fail(err)
      try {
        const latest = await api.project(name)
        if (!live()) return
        const latestTarget = resolveFabricationTarget(latest.design)
        const unchanged = sameFabricationTarget(latestTarget, base)
        if (unchanged && mayRetry) return submit(name, body, latest.revision, base, false, signal)
        onProjectUpdated(latest)
        setBaseline(latestTarget)
        setSaving(false)
        if (unchanged) return setError(UNCHANGED_CONFLICT_MESSAGE)
        setConflict(latestTarget)
      } catch (lookupError) {
        if (live()) fail(lookupError)
      }
    }
  }

  const open = () => {
    if (!project || isHistorical) return
    const saved = resolveFabricationTarget(project.design)
    setBaseline(saved)
    setDraft({ profile: saved.profile, scope: saved.scope, vendor: saved.vendor ?? '', pcbway: normalizedPcbwayChoices(saved.pcbway), prevScope: saved.profile === 'oshpark' ? 'assembly' : saved.scope })
    setError(''); setConflict(null); setConfirming(false); setStatusMessage('')
    focusRequest.current = 'profile'
  }

  const close = () => {
    closeDraft()
    focusRequest.current = 'change'
  }

  const keepEditing = () => {
    setConfirming(false)
    focusRequest.current = 'profile'
  }

  const save = () => {
    if (!draft || !baseline || !project || !dirty || reservedVendor || saving || confirming) return
    const controller = new AbortController()
    pendingSave.current = controller
    setSaving(true); setError(''); setConflict(null)
    void submit(project.name, bodyOf(draft), project.revision, baseline, true, controller.signal)
  }

  const handleEscape = () => {
    if (confirming) { keepEditing(); return true }
    if (!draft) return false
    if (dirty) { setConfirming(true); return true }
    close()
    return true
  }

  return {
    draft, isEditing: draft !== null, saving, dirty, becomesBareBoard, reservedVendor, error, conflict, confirming, statusMessage, focusRequest,
    open, close, keepEditing, save, handleEscape,
    setProfile: profile => setDraft(current => current && changedProfile(current, profile)),
    setScope: scope => setDraft(current => current && current.profile !== 'oshpark' ? { ...current, scope } : current),
    setVendor: vendor => setDraft(current => current && { ...current, vendor }),
    setPcbway: pcbway => setDraft(current => current && { ...current, pcbway: { ...current.pcbway, ...pcbway } }),
  }
}

/** Stands in for a session when the package has none, so the saved target still reads at rest. */
export const REST_TARGET_SESSION: PackageTargetSession = {
  draft: null, isEditing: false, saving: false, dirty: false, becomesBareBoard: false, reservedVendor: false, error: '', conflict: null, confirming: false, statusMessage: '',
  focusRequest: { current: null }, open: () => undefined, close: () => undefined, setProfile: () => undefined, setScope: () => undefined, setVendor: () => undefined, setPcbway: () => undefined,
  save: () => undefined, keepEditing: () => undefined, handleEscape: () => false,
}

type PackageTargetProps = {
  project: Project
  session: PackageTargetSession
  /** Whether the caller can edit the current revision's target. */
  canChange: boolean
  /** Why the target cannot change now, while a build or another job runs. Null when it can. */
  busyReason: string | null
}

export function PackageTarget({ project, session, canChange, busyReason }: PackageTargetProps) {
  const saved = resolveFabricationTarget(project.design)
  const changeRef = useRef<HTMLButtonElement>(null)
  const profileRef = useRef<HTMLSelectElement>(null)
  useEffect(() => {
    const request = session.focusRequest
    const element = request.current === 'profile' ? profileRef.current : request.current === 'change' ? changeRef.current : null
    if (!element) return
    request.current = null
    element.focus()
  })

  const state = session.saving ? 'saving' : session.isEditing ? 'editing' : 'rest'
  const draft = session.draft
  const showChange = canChange && !draft
  const errorText = session.reservedVendor ? RESERVED_VENDOR_MESSAGE : session.error
  const saveDisabled = !session.dirty || session.reservedVendor || session.saving
  const saveDescribedBy = session.reservedVendor ? 'package-target-error' : !session.dirty && !errorText ? 'package-target-unchanged' : undefined
  const undecided = saved.profile === 'pcbway' ? undecidedPcbwayChoices(saved.pcbway) : []

  return <section id="package-target" className="package-target" aria-labelledby="package-target-title" data-target-state={state} data-target-profile={saved.profile} data-target-scope={saved.scope}>
    <div className="package-target-heading">
      <h4 id="package-target-title" className="package-panel-title">Manufacturing target</h4>
      <InfoTip id="package-target-about" label="About manufacturing targets">
        <p className="muted">Generic uses Trace's general fabrication limits; a vendor name only labels the package.</p>
      </InfoTip>
    </div>
    {!draft && <div className="package-target-row">
      <p id="package-target-summary" className="muted"><MetaRow items={fabricationSummaryItems(saved, { includeDefault: true })} /></p>
      {!!undecided.length && <p id="package-target-undecided" className="muted">Not decided: {undecided.join(', ')}.</p>}
      {showChange && <button ref={changeRef} id="package-target-change" type="button" className="btn package-target-change" data-variant="link"
        aria-disabled={busyReason ? true : undefined} aria-describedby={busyReason ? 'package-target-busy' : undefined}
        aria-label={`Change manufacturing target, ${fabricationAriaSummary(saved)}`} onClick={() => { if (!busyReason) session.open() }}>Change…</button>}
      {showChange && busyReason && <p id="package-target-busy" className="muted">{busyReason}</p>}
    </div>}
    {draft && <form id="package-target-form" className="package-target-form" onSubmit={event => { event.preventDefault(); session.save() }}>
      <div className="package-target-field">
        <label htmlFor="package-target-profile">Profile</label>
        <select ref={profileRef} id="package-target-profile" className="field-control package-target-control" value={draft.profile} onChange={event => session.setProfile(event.target.value as FabricationProfile)}>
          {PROFILES.map(profile => <option key={profile} value={profile}>{PROFILE_LABELS[profile]}</option>)}
        </select>
      </div>
      {draft.profile === 'pcbway' && <>
        <div className="package-target-field">
          <label htmlFor="package-target-process">Process</label>
          <select id="package-target-process" className="field-control package-target-control" aria-describedby="package-target-pcbway-hint"
            value={draft.pcbway.process ?? ''} onChange={event => session.setPcbway({ process: (event.target.value || null) as PcbwayProcess | null })}>
            <option value="">Not decided</option>
            {PCBWAY_PROCESS_OPTIONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </div>
        <div className="package-target-field">
          <label htmlFor="package-target-copper-weight">Outer copper weight</label>
          <select id="package-target-copper-weight" className="field-control package-target-control" aria-describedby="package-target-pcbway-hint"
            value={draft.pcbway.outer_copper_oz ?? ''} onChange={event => session.setPcbway({ outer_copper_oz: event.target.value ? Number(event.target.value) as 1 | 2 | 3 : null })}>
            <option value="">Not decided</option>
            {PCBWAY_COPPER_OPTIONS.map(weight => <option key={weight} value={weight}>{weight} oz</option>)}
          </select>
        </div>
        <div className="package-target-field">
          <label htmlFor="package-target-mask-color">Solder mask color</label>
          <select id="package-target-mask-color" className="field-control package-target-control" aria-describedby="package-target-pcbway-hint"
            value={draft.pcbway.solder_mask_color ?? ''} onChange={event => session.setPcbway({ solder_mask_color: (event.target.value || null) as PcbwayColor | null })}>
            <option value="">Not decided</option>
            {PCBWAY_COLOR_OPTIONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          <p id="package-target-pcbway-hint" className="muted">Process, copper weight and mask color only decide which PCBWay pad spacing limits apply.</p>
        </div>
      </>}
      {draft.profile === 'generic' && <div className="package-target-field">
        <label htmlFor="package-target-vendor">Vendor name (optional)</label>
        <input id="package-target-vendor" className="field-control package-target-control" type="text" maxLength={60} value={draft.vendor}
          aria-invalid={session.reservedVendor || undefined} aria-describedby={session.reservedVendor ? 'package-target-vendor-hint package-target-error' : 'package-target-vendor-hint'}
          onChange={event => session.setVendor(event.target.value)} />
        <p id="package-target-vendor-hint" className="muted">Labels the package and agent prompts. It does not change the rules.</p>
      </div>}
      <fieldset id="package-target-scope" className="package-target-scope">
        <legend className="package-target-legend">Scope</legend>
        {(['assembly', 'bare_board'] as const).map(scope => {
          const locksScope = scope === 'assembly' && draft.profile === 'oshpark'
          return <label key={scope} className="package-target-option">
            <input id={`package-target-scope-${scope === 'assembly' ? 'assembly' : 'bare-board'}`} type="radio" name="package-target-scope" value={scope}
              data-target-scope-option={scope} checked={draft.scope === scope} disabled={locksScope}
              aria-describedby={locksScope ? 'package-target-scope-hint' : undefined} onChange={() => session.setScope(scope)} />
            <span className="package-target-option-text"><span>{SCOPE_LABELS[scope]}</span><span className="muted">{SCOPE_DESCRIPTIONS[scope]}</span></span>
          </label>
        })}
        {draft.profile === 'oshpark' && <p id="package-target-scope-hint" className="muted">OSH Park makes bare boards only.</p>}
      </fieldset>
      {session.dirty && <p id="package-target-consequence" className="muted">Saving creates a new revision. Its package has to be built again, and review items about fabrication and assembly reopen.{session.becomesBareBoard && ' Assembly review items no longer apply.'}</p>}
      {errorText && <div id="package-target-error" className="banner" data-tone="error" role="alert"><p>{errorText}</p></div>}
      {session.conflict && <div id="package-target-conflict" className="banner" data-tone="warning" role="alert"><p>The target changed to {fabricationAriaSummary(session.conflict)} in a newer revision. Your choice is kept; check it and save again.</p></div>}
      <div className="package-target-actions">
        <button id="package-target-save" type="button" className="btn package-target-action" data-variant="secondary" aria-disabled={saveDisabled || undefined} aria-describedby={saveDescribedBy} onClick={() => session.save()}>{session.saving ? 'Saving…' : 'Save as new revision'}</button>
        <button id="package-target-cancel" type="button" className="btn package-target-action" data-variant="ghost" onClick={() => session.close()}>Cancel</button>
        {!session.dirty && !errorText && <span id="package-target-unchanged" className="muted">No change yet.</span>}
      </div>
      {session.confirming && <InlineConfirm id="package-target-discard" destructive={false} confirmLabel="Discard change" cancelLabel="Keep editing"
        consequence="Discard your target change? The saved target stays." disabled={session.saving} onConfirm={() => session.close()} onCancel={() => session.keepEditing()} />}
    </form>}
  </section>
}
