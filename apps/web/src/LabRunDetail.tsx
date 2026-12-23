import type { ReactNode } from 'react'
import type { FirmwareRun, FirmwareTimes } from './firmwareLive'
import { evidenceLine, relativeTime, runBadge, runTitle, sessionEnd } from './labRuns'
import { MetaRow } from './MetaRow'
import './LabRunDetail.css'

type Props = { run: FirmwareRun; times?: FirmwareTimes; now: Date; revision: string; history: string[]; problem: string; onRetry(): void; io: ReactNode; serial: ReactNode; pins: ReactNode; experiment: ReactNode }

export function LabRunDetail({ run, times, now, revision, history, problem, onRetry, io, serial, pins, experiment }: Props) {
  const badge = runBadge(run)
  const date = times?.finished ?? times?.submitted
  const ending = sessionEnd(run)
  const age = relativeTime(date, now)
  const runIndex = history.indexOf(run.revision)
  const revisionIndex = history.indexOf(revision)
  const isOlder = runIndex >= 0 && revisionIndex >= 0 && runIndex > revisionIndex
  const checks = run.checks.filter(check => check.kind !== 'session')
  const detail = run.checks[0]?.detail.replace(/\.+$/, '')
  return <section id="firmware-run-detail" aria-labelledby="firmware-run-title" className="lab-run-detail">
    <header id="firmware-run-summary" className="panel">
      <h2 id="firmware-run-title" className="section-title" tabIndex={-1}>{runTitle(run)}</h2>
      <div className="toolbar"><span className="badge" data-status={badge.tone} data-variant="tag">{badge.word}</span>
        <MetaRow items={[<span className="mono">{run.ref}</span>, <>Firmware <span className="mono">{run.image.slice(0, 12)}</span></>, ...(date && age ? [<time dateTime={date} title={new Date(date).toLocaleString()}>{age}</time>] : [])]} />
      </div>
      <p className="muted">{evidenceLine(run.kind)}</p>
      {ending && <p>{ending}</p>}
    {run.revision !== revision && <div className="banner" data-tone="info"><span>This run used revision <span className="mono">{run.revision.slice(0, 12)}</span>, {isOlder ? 'before the latest design change. Its results may not hold now.' : 'not the one shown.'}</span></div>}
    {run.status === 'error' && <div role="alert" className="banner" data-tone="error"><span>The run ended with an error. It is not a result{detail ? `: ${detail}` : ''}.</span></div>}
    {problem && <div role="alert" className="banner" data-tone="error"><span>{problem}</span> <button className="btn" data-variant="link" type="button" onClick={onRetry}>Retry</button></div>}
    {!io && <p className="muted">Lamps, buttons and relays are shown only for runs of this revision.</p>}
    </header>
    <div className={`lab-run-columns${io ? '' : ' lab-run-columns-single'}`} data-firmware-run-columns>{io}{serial}</div>
    {pins}
    {run.kind !== 'start' && run.kind !== 'live' && run.status !== 'error' && <section id="firmware-checks" className="panel">
      <h3 className="section-title">Checks</h3>
      {checks.length ? checks.map((check, index) => {
        const tone = check.status === 'pass' ? 'pass' : check.status === 'fail' || check.status === 'error' ? 'fail' : 'warning'
        const word = check.status === 'pass' ? 'Pass' : check.status === 'fail' ? 'Failed' : check.status === 'error' ? 'Error' : 'Not verified'
        return <div className="record-row" data-firmware-check={check.detail} key={`${check.detail}-${index}`}><span><span className="badge" data-status={tone}>{word}</span></span> {check.detail}</div>
      }) : <p>No checks reported.</p>}
    </section>}
    {experiment}
  </section>
}
