import { useEffect, useMemo, useRef, useState } from 'react'
import type { Dispatch } from 'react'
import type { createApi } from './api'
import {
  chipsReducer, initialChipsState, selectionErrors, statementsForSelection,
} from './chips'
import type { ChipEntry, ChipsAction, ChipsState } from './chips'
import type { Project } from './types'

export interface ChipsActions {
  retry(): void
  toggle(key: string): void
  selectPrepared(): void
  toggleExpanded(key: string): void
  edit(key: string, field: 'reason' | 'source', value: string): void
  askSuppliers(key: string): void
  useSupplierLink(key: string): void
  confirm(): void
  loadLatest(): void
  focused(): void
}

type ChipsApi = Pick<ReturnType<typeof createApi>, 'firmwareChips' | 'firmwareDeclare' | 'firmwareChipSuppliers'>

/** One load, supplier question or save. `isCurrent` says whether its answer still belongs to the shown revision. */
export async function loadChips(api: ChipsApi, name: string, revision: string, isCurrent: () => boolean, dispatch: Dispatch<ChipsAction>): Promise<void> {
  dispatch({ type: 'loading' })
  try {
    const answer = await api.firmwareChips(name, revision)
    if (isCurrent()) dispatch({ type: 'loaded', answer })
  } catch {
    if (isCurrent()) dispatch({ type: 'loadFailed' })
  }
}

/** "Load latest": shows the head revision and asks for the list again, even when the head is already shown. */
export function requestLatest(showLatest: (revision: string | null) => void, reload: () => void): void {
  showLatest(null)
  reload()
}

export function supplierQuestionAllowed(state: ChipsState, entry: ChipEntry): boolean {
  return entry.kind === 'missing' && state.lookups[entry.key]?.status !== 'asking'
}

export async function askChipSuppliers(api: ChipsApi, name: string, revision: string, entry: ChipEntry, isCurrent: () => boolean, dispatch: Dispatch<ChipsAction>): Promise<void> {
  if (entry.kind !== 'missing') return
  dispatch({ type: 'suppliersAsked', key: entry.key })
  try {
    const answer = await api.firmwareChipSuppliers(name, entry.chips[0].ref, revision)
    if (isCurrent()) dispatch({ type: 'suppliersAnswered', key: entry.key, answer })
  } catch {
    if (isCurrent()) dispatch({ type: 'suppliersFailed', key: entry.key })
  }
}

export async function confirmChips(api: ChipsApi, name: string, revision: string, state: ChipsState, isCurrent: () => boolean, dispatch: Dispatch<ChipsAction>, onRevision: (revision: string | null) => void): Promise<void> {
  if (state.save.status === 'saving') return
  const errors = selectionErrors(state)
  if (Object.keys(errors).length > 0) {
    dispatch({ type: 'invalid', errors })
    return
  }
  const statements = statementsForSelection(state.entries, state.drafts)
  const count = Object.keys(statements).length
  if (count === 0) return
  dispatch({ type: 'saving' })
  let saved: { revision: string }
  try {
    saved = await api.firmwareDeclare(name, { expected: revision, statements })
  } catch (error) {
    dispatch({ type: 'saveFailed', error })
    return
  }
  dispatch({ type: 'saved', revision: saved.revision, count })
  if (isCurrent()) onRevision(saved.revision)
}

/** Loads again only when the project name, the revision or a retry changes; jobs never do. */
export function chipsLoadKey(project: Pick<Project, 'name' | 'revision'> | null, retries: number): string {
  return JSON.stringify([project?.name ?? '', project?.revision ?? '', retries])
}

export interface ScopedState {
  name: string
  state: ChipsState
}

/** Only `loading` hands the store to another project; actions of a project that no longer owns it are ignored. */
export function reduceScoped(current: ScopedState, owner: string, action: ChipsAction): ScopedState {
  if (action.type === 'loading') {
    const base = current.name === owner ? current.state : initialChipsState
    return { name: owner, state: chipsReducer(base, action) }
  }
  if (current.name !== owner) return current
  return { name: owner, state: chipsReducer(current.state, action) }
}

export function useChips(project: Project | null, api: ChipsApi, enabled: boolean, onRevision: (revision: string | null) => void): { state: ChipsState; actions: ChipsActions } {
  const [store, setStore] = useState<ScopedState>(() => ({ name: '', state: initialChipsState }))
  const [retries, setRetries] = useState(0)
  const name = project?.name ?? ''
  const revision = project?.revision ?? ''
  const loadKey = chipsLoadKey(project, retries)
  const scope = JSON.stringify([name, revision])
  const state = store.name === name ? store.state : initialChipsState
  const latest = useRef(state)
  const scopeRef = useRef(scope)
  const revisionRef = useRef(onRevision)
  const openName = useRef(name)
  const sending = useRef(false)

  useEffect(() => {
    latest.current = state
    scopeRef.current = scope
    openName.current = name
    revisionRef.current = onRevision
  })

  const send = useMemo(() => (owner: string): Dispatch<ChipsAction> => action => setStore(current => reduceScoped(current, owner, action)), [])

  useEffect(() => {
    if (!enabled || !name || !revision) return
    let active = true
    void loadChips(api, name, revision, () => active, send(name))
    return () => { active = false }
  }, [api, enabled, loadKey, name, revision, send])

  const actions = useMemo<ChipsActions>(() => {
    const dispatch = send(name)
    const isCurrent = () => scopeRef.current === scope
    const confirm = async () => {
      if (sending.current) return
      sending.current = true
      try {
        await confirmChips(api, name, revision, latest.current, () => openName.current === name, dispatch, next => revisionRef.current(next))
      } finally {
        sending.current = false
      }
    }
    return {
      retry: () => setRetries(count => count + 1),
      toggle: key => dispatch({ type: 'toggled', key }),
      selectPrepared: () => dispatch({ type: 'preparedSelected' }),
      toggleExpanded: key => dispatch({ type: 'expansionToggled', key }),
      edit: (key, field, value) => dispatch({ type: 'edited', key, field, value }),
      askSuppliers: key => {
        const entry = latest.current.entries.find(item => item.key === key)
        if (!entry || !supplierQuestionAllowed(latest.current, entry)) return
        void askChipSuppliers(api, name, revision, entry, isCurrent, dispatch)
      },
      useSupplierLink: key => dispatch({ type: 'supplierLinkUsed', key }),
      confirm: () => { void confirm() },
      loadLatest: () => requestLatest(revisionRef.current, () => setRetries(count => count + 1)),
      focused: () => dispatch({ type: 'focused' }),
    }
  }, [api, name, revision, scope, send])

  return { state, actions }
}
