import { closing, findingText, isCheckItem, itemName } from './engineeringReview'
import type { ReviewItem } from './engineeringReview'
import type { FirmwareQualification } from './firmwareLive'
import { statusWord, stepDetail } from './package'
import type { DisplayStep } from './package'
import type { GateAction, ReconciliationCaseStatus, SimulationReconciliation } from './types'

const PROJECT_PLACEHOLDER = '[project]'
const SHORT_REVISION_LENGTH = 12

/** Kept identical to REVIEW_PROMPT in tracecad/review_prompt.py by tests/test_review_prompt.py. */
export const REVIEW_PROMPT_TEMPLATE = `Review the open engineering items of my Trace project [project].

1. Read project_notes and project_review for the current revision. Report the KiCad checks, the engineering review and the release package separately.
2. If records have no rule, propose evidence rules that say what may close them. After I agree, save them with project_rules together with the existing rules, because it replaces them all.
3. Compare each open record with this revision and the datasheets it cites. If parts changed since it was last resolved, correct its text first.
4. Give every open record a disposition: what it needs, who is responsible and the one action that remains. Add a missing record as open, and set a resolved one that does not count back to open. An item whose id starts with finding: has no record; tell me which design change would close it. Save all records in one project_evidence call.
5. Resolve a record only with a source that applies to this revision, and ask me first. A simulated or emulated result is never a measurement. Never resolve engineering-review yourself.
6. After the last change, copy the firmware with firmware_reuse and run its scenarios if the project has firmware. Then start pcb_validate and manufacturing_export, and ask job_status until both have finished.
7. Read project_review again and leave its handoff as a project_note. If it is too long for one note, leave the open items and the release blockers. Don't change the design to remove a warning, and don't place an order.`

/** Design text is data, so it must not start new lines that read as instructions. */
function oneLine(text: string): string {
  return text.replace(/\s+/g, ' ').trim()
}

/** One line in double quotes; quotes inside it are escaped, so the text cannot end them. */
function quoted(text: string): string {
  return JSON.stringify(oneLine(text))
}

function projectLabel(project: string, revision?: string): string {
  const name = oneLine(project)
  return revision ? `${name} (revision ${oneLine(revision).slice(0, SHORT_REVISION_LENGTH)})` : name
}

function bullet(label: string, text: string | null | undefined): string[] {
  const value = oneLine(text ?? '')
  return value ? [`- ${oneLine(label)}: ${value}`] : []
}

export function buildReviewPrompt(project: string, revision?: string): string {
  return REVIEW_PROMPT_TEMPLATE.replaceAll(PROJECT_PLACEHOLDER, () => projectLabel(project, revision))
}

function buildDesignFixPrompt(label: string, item: ReviewItem): string {
  return [
    `Fix the finding ${quoted(itemName(item))} in my Trace project ${label}.`,
    '',
    ...item.findings.flatMap(finding => bullet(finding.ref ? `${finding.severity}, ${finding.ref}` : finding.severity, finding.message)),
    '',
    'Read project_notes and project_review for the current revision first. This item has no evidence record, so only a design change closes it. Tell me which change you propose and why, and make it after I agree. Then run pcb_validate, wait for job_status and read project_review again. Don\'t suppress the check or weaken a rule to remove the finding.',
  ].join('\n')
}

function buildEvidencePrompt(label: string, item: ReviewItem): string {
  const { record, disposition } = item
  return [
    `Help me close the engineering review item ${quoted(item.id)} of my Trace project ${label}.`,
    '',
    ...bullet('Record', record?.text),
    ...bullet('Source', record?.source),
    ...bullet('Not accepted because', item.refusal),
    ...bullet('Next action', disposition?.action),
    ...bullet('Responsible', disposition?.responsible),
    ...bullet('What closes it', closing(item)?.text),
    ...item.findings.flatMap(finding => bullet('Finding', findingText(item, finding))),
    '',
    'Read project_notes and project_review for the current revision first, and compare the item with the design and the datasheets it cites. Tell me what is still missing. Resolve the record with project_evidence only with a source that applies to this revision, and ask me first. Otherwise keep it open with a disposition: what it needs, who is responsible and the one action that remains. A simulated or emulated result is never a measurement. Never resolve engineering-review yourself.',
  ].join('\n')
}

export function buildReviewItemPrompt(project: string, revision: string | undefined, item: ReviewItem): string {
  const label = projectLabel(project, revision)
  return isCheckItem(item) ? buildDesignFixPrompt(label, item) : buildEvidencePrompt(label, item)
}

/** Lists every row it is given; the caller picks the rows that need work. */
export function buildFirmwarePrompt(project: string, revision: string | undefined, rows: FirmwareQualification['rows']): string {
  return [
    `Fix the firmware runs of my Trace project ${projectLabel(project, revision)}.`,
    '',
    ...rows.flatMap(row => bullet([row.ref, row.scenario].filter(Boolean).join(', '), [row.status, row.detail].filter(Boolean).join(': '))),
    '',
    'Read project_notes and firmware_qualification for the current revision first. Find the cause of each run with firmware_results and firmware_trace, and tell me whether the firmware, the scenario or the design is wrong. Fix it after I agree, then repeat the scenarios with firmware_run and follow firmware_status until they finish. Don\'t change a scenario only to make it pass. A run is emulated, never a measurement on hardware.',
  ].join('\n')
}

/** The full Lab and release state for an agent; the Web UI shows only its counts. */
function reconciliationLines(reconciliation: SimulationReconciliation | null | undefined): string[] {
  if (!reconciliation?.available) return []
  const caseNames = (status: ReconciliationCaseStatus) => reconciliation.cases
    .filter(item => item.status === status).map(item => `${item.bench}/${item.corner}`).join(', ')
  return [
    ...bullet('Lab evidence', `${reconciliation.lab_matched_pass} matched by a passing Lab run (of ${reconciliation.release_cases_total} release cases); ${reconciliation.lab_matched_fail} matched by a failing run; ${reconciliation.lab_stale} stale; ${reconciliation.lab_missing} missing; ${reconciliation.unretained_results_count} unretained. Lab runs are exploratory and do not qualify a release`),
    ...bullet('Stale cases', caseNames('stale')),
    ...bullet('Missing cases', caseNames('missing')),
    ...bullet('Changed benches', reconciliation.changed_benches.join(', ')),
    ...reconciliation.prerequisites.flatMap(item => bullet(`Prerequisite ${item.id}`, `${item.cause}; ${item.case_count} release cases; next: ${item.next_actor}`)),
    ...bullet('Operator policy', reconciliation.operator_policy_state),
  ]
}

export function buildSimulationPrompt(project: string, revision: string | undefined, step: DisplayStep, reconciliation?: SimulationReconciliation | null): string {
  const { failedCases, skipped = [] } = step
  return [
    `Resolve the circuit simulation blocker of my Trace project ${projectLabel(project, revision)}.`,
    '',
    ...bullet('Status', statusWord(step.status)),
    ...bullet('Detail', stepDetail(step)),
    ...(failedCases ? bullet(`Failed cases (${failedCases.failed} of ${failedCases.total})`, failedCases.cases.join(', ') || 'not named') : []),
    ...skipped.flatMap(group => bullet('Not run', `${group.cause}${group.cases.length ? ` (${group.cases.join(', ')})` : ''}`)),
    ...reconciliationLines(reconciliation),
    '',
    'Read project_notes and simulation_inspect for the current revision first. Verify the model pin maps against the datasheets, then run each affected bench and corner with simulation_compile and simulation_submit. Tell me whether the design, the model or the bench is wrong, and ask me before you change the design or a limit. Don\'t loosen an assertion only to make it pass. Then start manufacturing_export and ask job_status until it finishes. A simulated result is never a measurement.',
  ].join('\n')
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

export function buildPcbwayPrompt(project: string, revision: string | undefined, actions: GateAction[]): string {
  return [
    `Resolve the PCBWay package blockers of my Trace project ${projectLabel(project, revision)}.`,
    '',
    ...actions.flatMap(actionLines),
    '',
    'Read project_notes, project_review and pcb_capabilities for the current revision first. Tell me which design change closes each blocker, and make it after I agree. Don\'t suppress a check, weaken a clearance or invent an approval. Then run pcb_validate and manufacturing_export, and ask job_status until both have finished. Report what still blocks the package, and don\'t place an order.',
  ].join('\n')
}
