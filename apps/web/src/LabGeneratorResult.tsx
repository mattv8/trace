import type { LabReport } from './lab'
import { fitsForm } from './labGenerator'

/** The line in the header of a result that ran with a signal generator. */
export function LabGeneratorResult({ report, onReuse }: { report: LabReport; onReuse?: () => void }) {
  if (!report.generator) return null
  const replaced = report.settings.gen_replaces
  return <div id="lab-result-generator" className="lab-summary-facts">
    <span><span className="muted">Generator:</span> {report.generator.text}{replaced !== undefined && `. It stands in for ${replaced}.`}</span>
    {onReuse && fitsForm(report.settings) && <button id="lab-generator-reuse" type="button" className="btn" data-variant="link" onClick={onReuse}>Use these generator settings</button>}
  </div>
}

export function LabGeneratorCaveat({ report }: { report: LabReport }) {
  if (!report.generator) return null
  return <p id="lab-generator-caveat" className="muted">Run with a generator. These checks do not count as evidence for the design.</p>
}
