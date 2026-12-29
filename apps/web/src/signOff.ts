import type { PackageView } from './package'
import type { CheckPoint, EvidenceRecord, RecordPoint, SignOffPoint } from './types'

export interface PointGroup { id: 'errors' | 'records' | 'built-board' | 'simulation' | 'firmware' | 'warnings'; title: string; points: SignOffPoint[]; note?: string }

export function brokenPoints(points: SignOffPoint[]): CheckPoint[] {
  return points.filter((point): point is CheckPoint => point.kind === 'broken')
}
export function errorPoints(points: SignOffPoint[]): CheckPoint[] {
  return points.filter((point): point is CheckPoint => point.kind === 'error')
}
export function missingRisks(points: SignOffPoint[]): RecordPoint[] {
  return points.filter((point): point is RecordPoint => (point.kind === 'record' || point.kind === 'built_board') && !point.risk?.trim())
}
export function firstBoardPoints(points: SignOffPoint[]): RecordPoint[] {
  return points.filter((point): point is RecordPoint => point.kind === 'built_board')
}
export function pointKey(point: SignOffPoint): string {
  if ('record' in point) return point.benches === undefined ? point.record : JSON.stringify([point.record, point.benches])
  return point.rule_id === undefined && point.benches === undefined ? JSON.stringify([point.code, point.ref, point.message]) : JSON.stringify([point.code, point.ref, point.message, point.rule_id, point.benches])
}
export function pointGroups(view: Pick<PackageView, 'points' | 'simulation'>): PointGroup[] {
  const definitions: [PointGroup['id'], string, SignOffPoint['kind']][] = [
    ['errors', 'Errors', 'error'], ['records', 'Open points', 'record'], ['built-board', 'Measure on the first board', 'built_board'],
    ['simulation', 'Simulation', 'simulation'], ['firmware', 'Firmware', 'firmware'], ['warnings', 'Warnings', 'warning'],
  ]
  return definitions.map(([id, title, kind]) => {
    const points = view.points.filter(point => point.kind === kind)
    const note = id === 'simulation' && view.simulation?.cases ? `${view.simulation.passed} of ${view.simulation.cases} cases pass.` : undefined
    return { id, title, points, ...(note ? { note } : {}) }
  }).filter(group => group.points.length > 0 || group.note)
}
export function settledRecords(records: EvidenceRecord[] | undefined, points: SignOffPoint[]): EvidenceRecord[] {
  const open = new Set(points.flatMap(point => 'record' in point ? [point.record] : []))
  return (records ?? []).filter(record => record.status === 'resolved' && !open.has(record.id))
}
export function firstSentence(text: string): string {
  return text.match(/^.*?[.!?](?:\s|$)/)?.[0].trim() ?? text
}
export function shortRevision(revision: string): string { return revision.slice(0, 12) }
export function confirmationText(view: PackageView): string {
  const count = view.points.length
  const errors = errorPoints(view.points).length
  const revision = shortRevision(view.evidenceRevision ?? '')
  const opening = count === 0 ? `Nothing is open at revision ${revision}.` : `You accept ${count} ${count === 1 ? 'point' : 'points'} for revision ${revision}${errors ? `, including ${errors} ${errors === 1 ? 'error' : 'errors'}` : ''}.`
  return `${opening} The ZIP is available right away. A design change or a new run ends the sign-off.`
}
export function missingRisksText(count: number): string {
  return `Your agent has to write the risk of ${count} ${count === 1 ? 'point' : 'points'} first.`
}
export function firstBoardText(count: number): string {
  return `This is a first article. Measure ${count === 1 ? 'this point' : `these ${count} points`} on the first board before you order more.`
}
export function signedAt(iso: string): string {
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}
export function endsSignOffText(view: PackageView): string {
  const owner = view.signOff?.name ? `${view.signOff.name}'s` : 'the'
  return `A new run ends ${owner} sign-off. The ZIP is withdrawn until the owner signs off again.`
}
export function whoSignsText(ownerName: string | undefined): string {
  return ownerName ? `Only the project owner, ${ownerName}, can sign off.` : 'Only the project owner can sign off.'
}
export function signOffPrompt(project: string, points: SignOffPoint[]): string {
  const records = missingRisks(points).map(point => point.record).join(', ')
  return `For project ${project}, address these records without a written risk: ${records}. Settle each with a source that applies to this revision, or save a disposition with the risk in one line (what can happen if this is wrong or never done), the action and who does it. Use built-board with the deciding limit if only the finished board can show it. Run manufacturing_export and send me the preview_open link. You cannot sign off.`
}
