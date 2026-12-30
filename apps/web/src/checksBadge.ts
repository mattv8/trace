import { errorFindingCount, type GroupedFindings, type PackageView } from './package'
import type { EngineeringReviewState } from './useEngineeringReview'

export type ChecksStage = 'kicad' | 'review' | 'package'

export interface ActionBadge {
  count: number
  tone: 'fail' | 'warning' | 'info'
  label: string
  noticeText: string
}

interface ChecksState {
  review: Pick<EngineeringReviewState, 'status' | 'review'>
  pkg: PackageView | null
  groupedFindings: GroupedFindings
}

function plural(count: number, singular: string): string {
  return `${count} ${singular}${count === 1 ? '' : 's'}`
}

function openReviewCount({ review }: ChecksState['review']): number | null {
  return review ? review.items.filter(item => item.state === 'open').length : null
}

function releaseBadge(count: number): ActionBadge | null {
  return count ? { count, tone: 'fail', label: plural(count, 'open release blocker'), noticeText: plural(count, 'blocker') } : null
}

function errorBadge(count: number): ActionBadge | null {
  return count ? { count, tone: 'fail', label: plural(count, 'error finding'), noticeText: plural(count, 'error') } : null
}

function findingsBadge(count: number, errorCount: number): ActionBadge | null {
  return count ? { count, tone: errorCount ? 'fail' : 'warning', label: plural(count, 'unique finding'), noticeText: plural(count, 'finding') } : null
}

export function checksActionBadge({ review, blockerCount, groupedFindings }: Omit<ChecksState, 'pkg'> & { blockerCount: number }): ActionBadge | null {
  const openReview = openReviewCount(review)
  const errorCount = errorFindingCount(groupedFindings)
  if (openReview) return { count: openReview, tone: 'warning', label: plural(openReview, 'open review item'), noticeText: plural(openReview, 'open review item') }
  if (openReview === 0) return releaseBadge(blockerCount) ?? errorBadge(errorCount)
  if (review.status === 'loading') return errorBadge(errorCount) ?? releaseBadge(blockerCount) ?? findingsBadge(groupedFindings.length, errorCount)
  if (review.status === 'error') return findingsBadge(groupedFindings.length, errorCount)
  return null
}

export function defaultChecksStage({ review, pkg, groupedFindings, hasRouteRule = false }: ChecksState & { hasRouteRule?: boolean }): ChecksStage {
  const kicadState = review.review?.kicad.state
  const hasNoResults = kicadState === 'unknown' && !groupedFindings.length && (!pkg || pkg.state === 'idle')
  if (hasRouteRule || errorFindingCount(groupedFindings) || kicadState === 'findings' || hasNoResults) return 'kicad'
  return openReviewCount(review) ? 'review' : 'package'
}
