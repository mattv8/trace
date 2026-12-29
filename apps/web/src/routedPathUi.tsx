import { MetaRow } from './MetaRow'
import type { RoutedPathResult, RoutedPathReturn } from './types'

export const formatMm = (value: number) => Number(value.toFixed(2)).toString()
export function formatMmPair(value: number, limit: number): [string, string] {
  const pair: [string, string] = [formatMm(value), formatMm(limit)]
  if (value === limit || pair[0] !== pair[1]) return pair
  for (let precision = 3; precision <= 6; precision++) {
    const precise: [string, string] = [Number(value.toFixed(precision)).toString(), Number(limit.toFixed(precision)).toString()]
    if (precise[0] !== precise[1]) return precise
  }
  return [value.toString(), limit.toString()]
}
export const routeWord = (route: RoutedPathResult) => route.status === 'fail' ? 'Fail' : route.status === 'unknown' ? 'Not verified' : 'Pass'
export const routeTone = (route: RoutedPathResult) => route.status === 'fail' ? 'fail' : route.status === 'unknown' ? 'warning' : 'pass'
export const routeForTab = (tab: string, route: RoutedPathResult | null) => tab === 'PCB' ? route : null

export function RoutePair({ from, to }: { from: string; to: string }) {
  return <span className="mono"><span className="sr-only">from </span>{from}<span className="sr-only"> to </span><span aria-hidden="true"> → </span>{to}</span>
}

const UNKNOWN_REASONS: Record<string, string> = {
  missing_pad: 'a pad is missing from the board',
  net_mismatch: 'the pads are on different nets',
  unrouted: 'no routed copper joins these pads',
  unsupported_geometry: 'this copper is outside what Trace measures',
  analysis_budget_exceeded: 'the search ran out of budget',
  missing_plane_fill: 'the plane has no fill here',
  no_plane_copper: 'there is no copper on that plane',
  split_plane: 'the plane is split between the pads',
}

export const routeReasonText = (reason: string | null) => reason ? UNKNOWN_REASONS[reason] ?? reason : 'the route is not measured'

export function RoutedReturn({ path }: { path: RoutedPathReturn }) {
  if (path.status === 'not_requested') return <span className="muted">Not in this rule.</span>
  if (path.status === 'unknown') return <><span className="badge" data-status="warning">Not verified</span> <span>{path.message}</span></>
  const target = 'plane' in path.target ? `${path.target.plane.net} plane (${path.target.plane.layer})` : path.target.pad
  const lengths = 'via_plane' in path ? `${formatMm(path.from_access_length_mm)} mm and ${formatMm(path.to_access_length_mm)} mm access`
    : 'routed_length_mm' in path ? `${formatMm(path.routed_length_mm)} mm routed` : `${formatMm(path.access_length_mm)} mm access`
  return <MetaRow items={[target, lengths, `${path.via_count} ${path.via_count === 1 ? 'via' : 'vias'}`, ...('via_plane' in path ? [`Plane span ${formatMm(path.plane_span_mm)} mm`] : [])]} />
}
