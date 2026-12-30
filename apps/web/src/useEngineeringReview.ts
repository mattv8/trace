import { useCallback, useEffect, useState } from 'react'
import type { Dispatch } from 'react'
import type { createApi } from './api'
import type { ProjectReview, ReviewStatus } from './engineeringReview'
import type { Project } from './types'

export type ReviewApi = Pick<ReturnType<typeof createApi>, 'projectReview'>
export interface EngineeringReviewState {
  status: ReviewStatus
  review: ProjectReview | null
  /** The item the person chose in this project; a newer review may no longer have it. */
  chosen: string | null
  choose: (id: string) => void
  retry: () => void
}
export interface ReviewLoad { name: string; revision: string; status: ReviewStatus; review: ProjectReview | null }
export type ReviewLoadAction =
  | { type: 'loading' | 'failed'; name: string; revision: string }
  | { type: 'loaded'; name: string; revision: string; review: ProjectReview }
export interface ReviewChoice { name: string; id: string }

export const initialReviewLoad: ReviewLoad = { name: '', revision: '', status: 'loading', review: null }

export function reviewLoadReducer(state: ReviewLoad, action: ReviewLoadAction): ReviewLoad {
  const sameScope = state.name === action.name && state.revision === action.revision
  if (action.type === 'loading') {
    return sameScope && state.review ? state : { name: action.name, revision: action.revision, status: 'loading', review: null }
  }
  if (!sameScope) return state
  if (action.type === 'loaded' && action.review.revision === action.revision) {
    return { name: action.name, revision: action.revision, status: 'ready', review: action.review }
  }
  return { ...state, status: 'error', review: null }
}

/** Every job of the shown revision, so that a package finishing after the checks also reloads the review. A visit reloads it too, because a firmware run in Lab is no job. */
export function reviewLoadKey(project: Project | null, retries: number, visits: number): string {
  const jobs = project?.jobs.filter(item => item.revision === project.revision).map(item => `${item.id}:${item.status}`) ?? []
  return JSON.stringify([project?.name ?? '', project?.revision ?? '', jobs, retries, visits])
}

/** The choice is kept per project: a new revision or a switch of mode or tab keeps it. */
export function chosenFor(choice: ReviewChoice | null, name: string): string | null {
  return choice?.name === name ? choice.id : null
}

export async function loadEngineeringReview(
  api: ReviewApi, name: string, revision: string, signal: AbortSignal, dispatch: Dispatch<ReviewLoadAction>,
): Promise<void> {
  dispatch({ type: 'loading', name, revision })
  try {
    const review = await api.projectReview(name, revision, signal)
    if (!signal.aborted) dispatch({ type: 'loaded', name, revision, review })
  } catch {
    if (!signal.aborted) dispatch({ type: 'failed', name, revision })
  }
}

export function useEngineeringReview(project: Project | null, api: ReviewApi, enabled: boolean, visits: number): EngineeringReviewState {
  const [store, setStore] = useState(initialReviewLoad)
  const [retries, setRetries] = useState(0)
  const [choice, setChoice] = useState<ReviewChoice | null>(null)
  const name = project?.name ?? ''
  const revision = project?.revision ?? ''
  const loadKey = reviewLoadKey(project, retries, visits)
  const retry = useCallback(() => setRetries(count => count + 1), [])
  const choose = useCallback((id: string) => setChoice({ name, id }), [name])
  useEffect(() => {
    if (!enabled || !name || !revision) return
    const controller = new AbortController()
    void loadEngineeringReview(api, name, revision, controller.signal, action => setStore(current => reviewLoadReducer(current, action)))
    return () => controller.abort()
  }, [api, enabled, name, revision, loadKey])
  const visible = store.name === name && store.revision === revision ? store : initialReviewLoad
  return { status: visible.status, review: visible.review, chosen: chosenFor(choice, name), choose, retry }
}
