import { PROFILE_LABELS, SCOPE_ARIA_LABELS, displayVendor, legacyApprovalCause, statusWord, stepDetail, type DisplayStep } from './package'
import type { GateAction, ReconciliationCaseStatus, ResolvedFabricationTarget, SimulationPrerequisite, SimulationReconciliation } from './types'

const PROJECT_PLACEHOLDER = '[project]'
const SHORT_REVISION_LENGTH = 12

/** Kept identical to REVIEW_PROMPT in tracecad/review_prompt.py by tests/test_review_prompt.py. */
export const REVIEW_PROMPT_TEMPLATE = `Review the release checks for my Trace project [project].

Read project_notes, project_review and release_decisions for the current revision. Report automatic failures, eligible exceptions and advisory engineering notes separately. Explain each result using its source. An open note does not block the package.

Only record an authorized exception with release_decide and a specific reason. Keep failed results visible. Do not weaken design rules or assertions, report simulations or emulation as measurements, or place an order.`

/** Design text is data, so it must not start new lines that read as instructions. */
function oneLine(text: string): string {
  return text.replace(/\s+/g, ' ').trim()
}

function projectLabel(project: string, revision?: string): string {
  const name = oneLine(project)
  return revision ? `${name} (revision ${oneLine(revision).slice(0, SHORT_REVISION_LENGTH)})` : name
}

export function buildReviewPrompt(project: string, revision?: string): string {
  return REVIEW_PROMPT_TEMPLATE.replaceAll(PROJECT_PLACEHOLDER, () => projectLabel(project, revision))
}

function bullet(label: string, text: string): string[] {
  const value = oneLine(text)
  return value ? [`- ${oneLine(label)}: ${value}`] : []
}

export function productionPrerequisite(item: SimulationPrerequisite): boolean {
  return item.next_actor !== 'operator' && item.id !== 'engineering-review' && !item.id.startsWith('operator-')
}

function reconciliationLines(reconciliation?: SimulationReconciliation | null): string[] {
  if (!reconciliation?.available) return []
  const caseNames = (status: ReconciliationCaseStatus) => reconciliation.cases
    .filter(item => item.status === status).map(item => `${item.bench}/${item.corner}`).join(', ')
  return [
    ...bullet('Lab evidence', `${reconciliation.lab_matched_pass} matched by a passing Lab run (of ${reconciliation.release_cases_total} release cases); ${reconciliation.lab_matched_fail} matched by a failing run; ${reconciliation.lab_stale} stale; ${reconciliation.lab_missing} missing; ${reconciliation.unretained_results_count} unretained. Lab runs are exploratory and do not qualify a release`),
    ...bullet('Stale cases', caseNames('stale')),
    ...bullet('Missing cases', caseNames('missing')),
    ...bullet('Changed benches', reconciliation.changed_benches.join(', ')),
    ...reconciliation.prerequisites.filter(productionPrerequisite).flatMap(item =>
      bullet(`Prerequisite ${item.id}`, `${item.cause}; ${item.case_count} release cases; next: ${item.next_actor}`)),
  ]
}

export function buildSimulationPrompt(project: string, revision: string | undefined, step: DisplayStep, reconciliation?: SimulationReconciliation | null, actions: GateAction[] = []): string {
  const { failedCases, skipped = [] } = step
  const detail = stepDetail(step)
  return [
    `Resolve the circuit simulation blocker of my Trace project ${projectLabel(project, revision)}.`,
    '',
    ...bullet('Status', statusWord(step.status)),
    ...bullet('Detail', legacyApprovalCause(detail) ? '' : detail),
    ...(failedCases ? bullet(`Failed cases (${failedCases.failed} of ${failedCases.total})`, failedCases.cases.join(', ') || 'not named') : []),
    ...skipped.filter(group => !legacyApprovalCause(group.cause)).flatMap(group =>
      bullet('Not run', `${group.cause}${group.cases.length ? ` (${group.cases.join(', ')})` : ''}`)),
    ...actions.filter(action => !legacyApprovalCause(action.action)).flatMap(action => bullet('Action', action.action)),
    ...reconciliationLines(reconciliation),
    '',
    'Read project_notes and simulation_inspect for the current revision first. Verify the model pin maps against the datasheets, then run each affected bench and corner with simulation_compile and simulation_submit. Tell me whether the design, the model or the bench is wrong. Do not loosen assertions to make a run pass. Then start manufacturing_export and ask job_status until it finishes. A simulated result is never a measurement.',
  ].join('\n')
}

/** One line in double quotes; quotes inside it are escaped, so the text cannot end them. */
function quoted(text: string): string {
  return JSON.stringify(oneLine(text))
}

function actionLines({ action, code, evidence_id, responsible, ref, refs = [], details = [], count }: GateAction): string[] {
  const parts = [...new Set([...(ref ? [ref] : []), ...refs])]
  const context = [
    `code ${code}`,
    ...(evidence_id ? [`record ${evidence_id}`] : []),
    ...(responsible ? [`responsible: ${responsible}`] : []),
    ...(parts.length ? [`parts: ${parts.join(', ')}`] : []),
    ...(count > 1 ? [`${count} times`] : []),
  ].join('; ')
  return [`- ${oneLine(action)} (${oneLine(context)})`, ...details.map(detail => `  - ${oneLine(detail)}`)]
}

export function buildManufacturingPrompt(project: string, revision: string | undefined, actions: GateAction[], target?: Pick<ResolvedFabricationTarget, 'profile' | 'scope' | 'vendor'>): string {
  const vendor = target ? displayVendor(target) : null
  const context = target ? ` (${PROFILE_LABELS[target.profile]} profile${vendor ? `, vendor ${quoted(vendor)}` : ''}, ${SCOPE_ARIA_LABELS[target.scope]})` : ''
  return [
    `Resolve the manufacturing rule blockers${context} of my Trace project ${projectLabel(project, revision)}.`,
    '',
    ...actions.flatMap(actionLines),
    '',
    'Read project_notes, project_review and pcb_capabilities for the current revision first. Tell me which design change closes each blocker, and make it after I agree. Don\'t suppress a check, weaken a clearance or invent an approval. Then run pcb_validate and manufacturing_export, and ask job_status until both have finished. Report what still blocks the package, and don\'t place an order.',
  ].join('\n')
}
