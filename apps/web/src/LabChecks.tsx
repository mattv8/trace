import { checkWords, tallyChecks } from './labResults'
import { LabGeneratorCaveat } from './LabGeneratorResult.tsx'
import { MetaRow } from './MetaRow.tsx'
import { format, formatSi, SI_UNITS } from './labScope'
import type { LabCheck, LabReport } from './lab'
import './LabChecks.css'

const VALUE_DIGITS = 4
const MARGIN_DIGITS = 3
export const NO_VALUE = '—'
const NO_RESULT_NOTE = 'No assertions. Exploration only; nothing is verified.'
/** The server's stock details for a check with a value. The table already says what they add, so they are left out. */
const STOCK_DETAILS: readonly string[] = ['measurement evaluated', 'no acceptance bounds']

const STATUS: Record<LabCheck['status'], { word: string; tone: string }> = {
  fail: { word: 'Fail', tone: 'fail' },
  unknown: { word: 'Not verified', tone: 'warning' },
  pass: { word: 'Pass', tone: 'pass' },
}
const ORDER: Record<LabCheck['status'], number> = { fail: 0, unknown: 1, pass: 2 }
const CELL = 'lab-checks-cell'
const NUMBER_CELL = `${CELL} lab-checks-number num`
const COLUMNS = [['Check', CELL], ['Value', NUMBER_CELL], ['Allowed', CELL], ['Margin', NUMBER_CELL], ['Requirement', CELL]] as const

type ValuedCheck = LabCheck & { value: number }

/** A number with its unit: SI prefixes where the unit takes them, and no space before an empty unit. */
export function amountText(value: number, unit: string | null | undefined, digits = VALUE_DIGITS): string {
  if (!unit) return format(value, digits).replace(/^-/, '−')
  if (SI_UNITS.includes(unit)) {
    const text = formatSi(value, unit, digits)
    return text.startsWith('-') ? `−${text.slice(1)}` : text
  }
  return `${format(value, digits).replace(/^-/, '−')} ${unit}`
}

function splitAmount(text: string): [number: string, unit: string] {
  const [number, unit = ''] = text.split(/\s/)
  return [number, unit]
}

function rangeText(low: number, high: number, unit: string): string {
  const lowText = amountText(low, unit)
  const highText = amountText(high, unit)
  const [lowNumber, lowUnit] = splitAmount(lowText)
  const [, highUnit] = splitAmount(highText)
  return `${lowUnit === highUnit ? lowNumber : lowText} to ${highText}`
}

function ChargeNote({ check }: { check: LabCheck }) {
  const labels: Record<string, string> = {
    net_charge: 'Net charge', positive_charge: 'Forward charge', reverse_charge: 'Reverse magnitude',
    excess_charge: check.threshold == null ? 'Excess charge' : `Excess above ${amountText(check.threshold, 'A')}`,
    charge_above: check.threshold == null ? 'Charge above threshold' : `Total while above ${amountText(check.threshold, 'A')}`,
  }
  if (!check.metric || !labels[check.metric]) return null
  const items = [labels[check.metric], ...(check.window_s ? [rangeText(...check.window_s, 's')] : []), ...(check.sign_convention ? [check.sign_convention] : [])]
  return <span className="muted lab-checks-note"><MetaRow items={items} /></span>
}

type CrossingCheck = LabCheck & { reference: string; threshold: number; reference_threshold: number; direction: NonNullable<LabCheck['direction']>; reference_direction: NonNullable<LabCheck['reference_direction']> }

/** A delay names both crossings with their directions and a unit. A setting that is not stored is never guessed. */
function hasCrossing(check: LabCheck): check is CrossingCheck {
  return check.reference != null && check.threshold != null && check.reference_threshold != null
    && check.direction != null && check.reference_direction != null && (check.threshold_unit != null || check.unit != null)
}

function DelayNote({ check, x }: { check: LabCheck; x: number[] }) {
  if (check.metric !== 'delay') return null
  if (!hasCrossing(check)) {
    return <span className="muted lab-checks-note" data-check-crossing="unknown">Crossing settings not stored.</span>
  }
  const window = check.window_s
  const narrowed = window && (x.length < 2 || window[0] > 0 || window[0] !== x[0] || window[1] !== x[x.length - 1])
  const unit = check.threshold_unit ?? check.unit
  const items = [
    <>From <span className="mono">{check.reference}</span> {check.reference_direction} at {amountText(check.reference_threshold, check.reference_threshold_unit ?? unit)}{check.reference_threshold_inherited ? <> (from <span className="mono">{check.probe}</span>)</> : null}</>,
    <>to <span className="mono">{check.probe}</span> {check.direction} at {amountText(check.threshold, unit)}</>,
    ...(narrowed && window ? [rangeText(...window, 's')] : []),
  ]
  return <span className="muted lab-checks-note" data-check-crossing="resolved"><MetaRow items={items} /></span>
}

export function allowedText({ minimum, maximum, unit }: LabCheck): string {
  const scale = unit ?? ''
  if (minimum != null && maximum != null) {
    return minimum === maximum ? `exactly ${amountText(minimum, scale)}` : rangeText(minimum, maximum, scale)
  }
  if (minimum != null) return `at least ${amountText(minimum, scale)}`
  if (maximum != null) return `at most ${amountText(maximum, scale)}`
  return 'No limits'
}

/** How far inside the limits a value is; a negative margin is how far outside, with a real minus sign. */
export function marginText(check: LabCheck): string {
  if (check.status === 'pass' && check.minimum != null && check.minimum === check.maximum) return 'exact'
  if (typeof check.margin !== 'number') return NO_VALUE
  const text = amountText(check.margin, check.unit, MARGIN_DIGITS)
  return text.startsWith('-') ? `−${text.slice(1)}` : text
}

/** The detail to show beside a value, or nothing when the table already says it. */
export function visibleDetail({ detail }: LabCheck): string | undefined {
  return detail && !STOCK_DETAILS.includes(detail) ? detail : undefined
}

function hasValue(check: LabCheck): check is ValuedCheck {
  return typeof check.value === 'number'
}

function hasResult(check: LabCheck): boolean {
  return hasValue(check) || check.minimum != null || check.maximum != null
}

function orderChecks(checks: LabCheck[]): LabCheck[] {
  return [...checks].sort((a, b) => ORDER[a.status] - ORDER[b.status])
}

function CheckTableRow({ check, x }: { check: LabCheck; x: number[] }) {
  const status = STATUS[check.status]
  const detail = hasValue(check) ? visibleDetail(check) : undefined
  return <tr className="lab-checks-row" data-check-name={check.name}>
    <td className={CELL}>
      <span className="badge lab-checks-status" data-status={status.tone}>{status.word}</span> <strong>{check.name}</strong>
      {detail && <span className="muted lab-checks-note">{detail}</span>}
      <ChargeNote check={check} />
      <DelayNote check={check} x={x} />
    </td>
    {hasValue(check) ? <>
      <td className={NUMBER_CELL} data-label="Value">{amountText(check.value, check.unit)}</td>
      <td className={CELL} data-label="Allowed">{allowedText(check)}</td>
      <td className={NUMBER_CELL} data-label="Margin">{marginText(check)}</td>
    </> : <td className={`${CELL} lab-checks-detail`} colSpan={3}>{check.detail}</td>}
    <td className={`${CELL} lab-checks-requirement`} data-label="Requirement">
      {check.requirement && <span className="muted mono">{check.requirement}</span>}
      {check.assumed && <> <span className="badge" data-status="warning" data-variant="tag">Assumed limit</span></>}
      {check.requirement_text && <div>{check.requirement_text}</div>}
    </td>
  </tr>
}

function CheckTable({ checks, x }: { checks: LabCheck[]; x: number[] }) {
  return <div className="lab-checks-scroll">
    <table id="lab-checks-table" className="data-table lab-checks-table" data-reflow="cards">
      <thead><tr>{COLUMNS.map(([name, className]) => <th key={name} scope="col" className={`${className} lab-checks-head`}>{name}</th>)}</tr></thead>
      <tbody>{checks.map((check, index) => <CheckTableRow check={check} x={x} key={`${check.name}-${index}`} />)}</tbody>
    </table>
  </div>
}

/** The rows of a built-in circuit, and of a general run whose checks carry no values. */
function CheckRow({ check, x }: { check: LabCheck; x: number[] }) {
  const status = STATUS[check.status]
  return <div className="record-row" data-check-name={check.name}>
    <span><span className="badge" data-status={status.tone}>{status.word}</span></span>
    <div><strong>{check.name}</strong>{check.requirement && <> <span className="muted mono">{check.requirement}</span></>}{check.assumed && <> <span className="badge" data-status="warning" data-variant="tag">Assumed limit</span></>}{check.requirement_text && <p>{check.requirement_text}</p>}<p>{check.detail}{check.margin !== undefined && ` Margin ${String(check.margin).replace(/^-/, '−')}.`}</p><ChargeNote check={check} /><DelayNote check={check} x={x} /></div>
  </div>
}

function CheckBody({ checks, general, empty, x }: { checks: LabCheck[]; general: boolean; empty: boolean; x: number[] }) {
  if (!checks.length) return general && empty ? <p className="empty-state" data-inline>{NO_RESULT_NOTE}</p> : null
  if (general && checks.some(hasResult)) return <CheckTable checks={orderChecks(checks)} x={x} />
  return <>{orderChecks(checks).map((check, index) => <CheckRow check={check} x={x} key={`${check.name}-${index}`} />)}</>
}

export function LabChecks({ report, general }: { report: LabReport; general: boolean }) {
  const aboveContinuous = (report.device_loading ?? []).filter(item => item.regime === 'above_continuous')
  return <section id="lab-checks" className="panel">
    <h2 className="section-title">Lab checks <span className="muted"><MetaRow items={checkWords(tallyChecks(report.checks))} /></span></h2>
    <LabGeneratorCaveat report={report} />
    <CheckBody checks={report.checks} general={general} empty={report.status !== 'unavailable'} x={report.x ?? []} />
    {aboveContinuous.length > 0 && <section id="lab-device-loading" aria-labelledby="lab-device-loading-title">
      <h3 id="lab-device-loading-title" className="section-title">Device loading <span className="muted">Simulated operating points</span></h3>
      {aboveContinuous.map(item => <div className="record-row" data-loading-ref={item.ref} data-loading-state="above" key={`${item.ref}-${item.observable}`}>
        <span><span className="badge" data-status="warning">Above rating</span></span>
        <div><strong className="mono">{item.ref}</strong>{item.mpn && <> <span className="mono muted">{item.mpn}</span></>}
          <p>{item.steady_value == null ? NO_VALUE : amountText(item.steady_value, item.unit)} steady state vs {item.rating?.max == null ? NO_VALUE : amountText(item.rating.max, item.rating.unit)} continuous rating</p>
          {(item.conditions || item.source) && <span className="muted"><MetaRow items={[item.conditions, item.source].filter(Boolean)} /></span>}
          <p className="muted">Simulated bench load, not a measurement; assertion verdicts unchanged.</p>
        </div>
      </div>)}
    </section>}
  </section>
}
