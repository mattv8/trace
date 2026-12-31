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

function releaseBadge(count: number): ActionBadge | null {
  return count ? { count, tone: 'fail', label: plural(count, 'open release blocker'), noticeText: plural(count, 'blocker') } : null
}

function errorBadge(count: number): ActionBadge | null {
  return count ? { count, tone: 'fail', label: plural(count, 'error finding'), noticeText: plural(count, 'error') } : null
}

export function checksActionBadge({ blockerCount, groupedFindings }: Pick<ChecksState, 'groupedFindings'> & { blockerCount: number }): ActionBadge | null {
  return releaseBadge(blockerCount) ?? errorBadge(errorFindingCount(groupedFindings))
}

export function defaultChecksStage({ review, pkg, groupedFindings, hasRouteRule = false }: ChecksState & { hasRouteRule?: boolean }): ChecksStage {
  const kicadState = review.review?.kicad.state
  const hasNoResults = kicadState === 'unknown' && !groupedFindings.length && (!pkg || pkg.state === 'idle')
  if (hasRouteRule || errorFindingCount(groupedFindings) || kicadState === 'findings' || hasNoResults) return 'kicad'
  return 'package'
}
