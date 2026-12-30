import { useRef, type CSSProperties, type ReactNode } from 'react'
import type { FirmwareRun, FirmwareTimes } from './firmwareLive'
import type { LabFirmwareRun } from './lab'
import { isActive } from './labFirmwareState'
import { chipSecondsText, endedBadge, evidenceLine, lastStep, openBadge, runEnd, runTitle, type RunEnding } from './labRuns'
import { MetaRow } from './MetaRow'
import { RevisionText, type RevisionMeta } from './RevisionSelect'
import { labIoBounds, labRunColumnsBounds } from './panelSizes'
import { ResizeHandle } from './ResizeHandle'
import { useRefusalInView } from './useRefusalInView'
import { useContainerWidthBand, useResizablePane } from './useResizablePane'
import './LabRunDetail.css'

type Props = { revisionMeta?: RevisionMeta; run: FirmwareRun; times?: FirmwareTimes; now: Date; revision: string; history: string[]; problem: string; onRetry(): void; io: ReactNode; serial: ReactNode; pins: ReactNode; experiment: ReactNode; serialReadable: boolean
  namesDevice?: boolean; hideSummary?: boolean; linkedGpios?: ReadonlySet<number>; onHoverGpio?(gpio: number | null): void; pinLabels?: Record<string, { name: string }>
  /** The run in the list of open runs, null once it has ended. */
  open: LabFirmwareRun | null
  ending: RunEnding }

const MIN_SIDE_BY_SIDE_WIDTH_PX = 600

export function canResizeRunColumnsHeight({ isStacked, hasIo, serialReadable }: { isStacked: boolean; hasIo: boolean; serialReadable: boolean }): boolean {
  return serialReadable || (!isStacked && hasIo)
}

export function LabRunDetail({ run, times, now, revision, revisionMeta, history, problem, onRetry, io, serial, pins, experiment, serialReadable, open, ending, namesDevice = true, hideSummary = false, linkedGpios, onHoverGpio, pinLabels }: Props) {
  const detailRef = useRef<HTMLElement>(null)
  const columnsRef = useRef<HTMLDivElement>(null)
  const refusalRef = useRefusalInView(ending.problem, run.id)
  const detailBand = useContainerWidthBand(detailRef, MIN_SIDE_BY_SIDE_WIDTH_PX)
  const isStacked = detailBand === 'narrow'
  const canResizeHeight = canResizeRunColumnsHeight({ isStacked, hasIo: Boolean(io), serialReadable })
  const ioSplit = useResizablePane({
    id: 'lab-io-resize', unit: 'percent', enabled: Boolean(io), containerRef: columnsRef,
    measureBounds: () => labIoBounds({ containerWidth: columnsRef.current?.clientWidth ?? 0 }),
  })
  const columnsHeightSplit = useResizablePane({
    id: 'lab-run-columns-resize', storageId: isStacked ? 'lab-run-columns-resize:terminal' : 'lab-run-columns-resize',
    unit: 'pixels', enabled: canResizeHeight, containerRef: detailRef,
    measureKey: `${isStacked}:${Boolean(io)}:${serialReadable}`,
    measureCurrent: () => isStacked
      ? (columnsRef.current?.querySelector('.lab-serial-terminal')?.getBoundingClientRect().height ?? 0)
      : (columnsRef.current?.getBoundingClientRect().height ?? 0),
    measureBounds: () => labRunColumnsBounds({ containerWidth: detailRef.current?.clientWidth ?? 0, viewportWidth: window.innerWidth, viewportHeight: window.innerHeight }),
  })
  const badge = open ? openBadge(open) : endedBadge(run, ending.code)
  const end = open ? null : runEnd(run, ending)
  const step = lastStep(times, now)
  const runIndex = history.indexOf(run.revision)
  const revisionIndex = history.indexOf(revision)
  const isOlder = runIndex >= 0 && revisionIndex >= 0 && runIndex > revisionIndex
  const checks = run.checks.filter(check => check.kind !== 'session')
  const detail = run.checks[0]?.detail.replace(/\.+$/, '')
  const feedback = run.checks.find(check => check.kind === 'coupled')?.report?.feedback
  const feedbackInput = feedback && typeof feedback === 'object' && 'input' in feedback ? feedback.input : null
  const feedbackTime = feedbackInput && typeof feedbackInput === 'object' && 'at_ns' in feedbackInput ? feedbackInput.at_ns : null
  const feedbackReset = feedback && typeof feedback === 'object' && 'reset' in feedback ? feedback.reset : null
  const resetTime = feedbackReset && typeof feedbackReset === 'object' && 'at_ns' in feedbackReset ? feedbackReset.at_ns : null
  const feedbackResult = feedback && typeof feedback === 'object' && 'output' in feedback ? feedback.output
    : feedback && typeof feedback === 'object' && 'result' in feedback ? feedback.result : feedback
  const responseTime = feedbackResult && typeof feedbackResult === 'object' && 'at_ns' in feedbackResult ? feedbackResult.at_ns : null
  const responseObserved = feedbackResult && typeof feedbackResult === 'object' && 'observed' in feedbackResult ? feedbackResult.observed : undefined
  const networkReport = run.checks.find(check => check.kind === 'network')?.report
  const drives = [...(run.scenario.inputs ?? []), ...(run.scenario.analog ?? [])]
  const driveNames = [...new Set(drives.map(({ gpio }) => pinLabels?.[String(gpio)]?.name || `GPIO${gpio}`))]
  return <section id="firmware-run-detail" ref={detailRef} aria-labelledby="firmware-run-title" className="lab-run-detail"
    data-columns-resized={columnsHeightSplit.hasCustomSize || undefined}
    style={columnsHeightSplit.hasCustomSize ? { '--lab-run-columns-height': `${columnsHeightSplit.value}px` } as CSSProperties : undefined}>
    {hideSummary && <h2 id="firmware-run-title" className="sr-only" tabIndex={-1}>{runTitle(run)}</h2>}
    {!hideSummary && <header id="firmware-run-summary" className="panel">
      <h2 id="firmware-run-title" className="section-title" tabIndex={-1}>{runTitle(run)}</h2>
      <div className="toolbar"><span className="badge" data-status={badge.tone} data-variant="tag">{badge.word}</span>
        <MetaRow items={[...(namesDevice ? [<span className="mono">{run.ref}</span>] : []), <>Firmware <span className="mono">{run.image.slice(0, 12)}</span></>, ...(step ? [<time dateTime={step.date} title={new Date(step.date).toLocaleString()}>{step.text}</time>] : [])]} />
      </div>
      <p className="muted">{evidenceLine(run.kind)}</p>
      {end && <div role={end.isError ? 'alert' : undefined} className={`lab-run-end${end.isError ? ' banner' : ''}`} data-tone={end.isError ? 'error' : undefined}>
        <p>{end.text}</p>
        {end.action && <button type="button" className="btn" data-variant="secondary" data-run-action="again" aria-disabled={ending.isStarting || undefined}
          onClick={() => { if (!ending.isStarting) ending.onAgain(run, end.action!.limitS) }}>{end.action.label}</button>}
      </div>}
      {ending.problem && <p ref={refusalRef} role="alert" className="lab-field-error lab-run-refusal">{ending.problem}</p>}
    {run.revision !== revision && <div className="banner" data-tone="info"><span>This run used <RevisionText meta={revisionMeta} revision={run.revision} />, {isOlder ? 'before the latest design change. Its results may not hold now.' : 'not the one shown.'}</span></div>}
    {run.status === 'error' && !end && !open && <div role="alert" className="banner" data-tone="error"><span>The run ended with an error. It is not a result{detail ? `: ${detail}` : ''}.</span></div>}
    {problem && <div role="alert" className="banner" data-tone="error"><span>{problem}</span> <button className="btn" data-variant="link" type="button" onClick={onRetry}>Retry</button></div>}
    {!io && <p className="muted">Lamps, buttons and relays are shown only for runs of this revision.</p>}
    </header>}
    {run.kind === 'experiment' && (run.scenario.coupled || run.scenario.network || run.scenario.uart?.length) && <section id="firmware-experiment-provenance" className="panel">
      <h3 className="section-title">Experiment provenance</h3>
      <p>These are experiment inputs, not a replay of a physical measurement or qualification evidence.</p>
      {run.scenario.coupled && <div id="firmware-experiment-coupled">
        <strong>Closed loop</strong>
        <p>Coupling {run.scenario.coupled.coupling}, corner {run.scenario.coupled.corner}</p>
        {typeof feedbackTime === 'number' && <p>First feedback input change at {chipSecondsText(feedbackTime)} chip time.</p>}
        {typeof resetTime === 'number' && <p>Reset difference at {chipSecondsText(resetTime)} chip time.</p>}
        {feedback && typeof feedback === 'object' && 'kind' in feedback && feedback.kind === 'comparison'
          ? <p>The histories differ, but the comparison doesn’t isolate a single trigger.</p> : null}
        {typeof responseTime === 'number' && <p>First output difference at {chipSecondsText(responseTime)} chip time{responseObserved === false ? ' (no newer event at that time)' : ''}.</p>}
        {feedbackResult === null && <p>No observed response difference was reported.</p>}
      </div>}
      {run.scenario.network && <div id="firmware-experiment-network">
        <strong>Simulated WebSocket peer</strong>
        <p>Host {run.scenario.network.hostname}</p>
        {networkReport && <div id="firmware-experiment-network-observations">
          {([['dns_count', 'DNS queries'], ['dns_answer_count', 'DNS answers'], ['upgrade_count', 'upgrades'], ['reconnect_count', 'reconnects']] as const).map(([key, label]) =>
            typeof networkReport[key] === 'number' ? <p key={key}>Observed {label}: {networkReport[key]}</p> : null)}
          {typeof networkReport.gpio_at_ns === 'number' && <p>Observed GPIO {run.scenario.network.gpio} at {chipSecondsText(networkReport.gpio_at_ns)} chip time after the peer message. Timing alone does not establish causation.</p>}
        </div>}
      </div>}
      {!!run.scenario.uart?.length && <div id="firmware-experiment-uart">{run.scenario.uart.map(write => <p key={`${write.uart}-${write.at_ns}`}>UART{write.uart} timed write at {chipSecondsText(write.at_ns)}, {write.baud} baud</p>)}</div>}
    </section>}
    {run.kind !== 'start' && run.kind !== 'live' && run.status !== 'error' && <section id="firmware-checks" className="panel">
      <h3 className="section-title">Checks</h3>
      {!!driveNames.length && <p className="muted">Scenario drives: {driveNames.join(', ')}.</p>}
      {checks.length ? checks.map((check, index) => {
        const tone = check.status === 'pass' ? 'pass' : check.status === 'fail' || check.status === 'error' ? 'fail' : 'warning'
        const word = check.status === 'pass' ? 'Pass' : check.status === 'fail' ? 'Failed' : check.status === 'error' ? 'Error' : 'Not verified'
        const scenarioCheck = run.scenario.checks?.[index]
        const scenarioGpio = scenarioCheck && 'gpio' in scenarioCheck && (!check.kind || check.kind === scenarioCheck.kind) ? scenarioCheck.gpio : undefined
        const detailMatch = /\bGPIO\s*(\d+)\b/i.exec(check.detail)
        const candidate = check.gpio ?? check.report?.gpio ?? scenarioGpio ?? (detailMatch ? Number(detailMatch[1]) : undefined)
        const gpio = typeof candidate === 'number' && Number.isInteger(candidate) ? candidate : undefined
        const pinName = gpio !== undefined ? pinLabels?.[String(gpio)]?.name : undefined
        return <div className="record-row" data-firmware-check={check.detail} data-linked={gpio !== undefined && linkedGpios?.has(gpio) ? 'true' : undefined} tabIndex={gpio === undefined ? undefined : 0} key={`${check.detail}-${index}`}
          onMouseEnter={gpio === undefined ? undefined : () => onHoverGpio?.(gpio)} onMouseLeave={gpio === undefined ? undefined : () => onHoverGpio?.(null)}
          onFocus={gpio === undefined ? undefined : () => onHoverGpio?.(gpio)} onBlur={gpio === undefined ? undefined : event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) onHoverGpio?.(null) }}>
          <span><span className="badge" data-status={tone}>{word}</span></span>
          <span>{gpio !== undefined && <>{pinName ? <><strong>{pinName}</strong> <span className="mono muted">GPIO{gpio}</span></> : <span className="mono">GPIO{gpio}</span>}{' '}</>}{check.detail}</span></div>
      }) : <p>{open || isActive(run) ? 'Checked when the run has ended.' : ending.code && ending.code !== 'CRASHED' ? 'Not checked, because the run ended early.' : 'No checks reported.'}</p>}
    </section>}
    <div id="firmware-run-columns" ref={columnsRef} className={`lab-run-columns${io ? '' : ' lab-run-columns-single'}`} data-firmware-run-columns
      data-resizable={io && ioSplit.active ? 'true' : undefined}
      style={io && ioSplit.hasCustomSize ? { '--lab-io-split': `${ioSplit.value}` } as CSSProperties : undefined}>
      {io}
      {Boolean(io) && ioSplit.active && <ResizeHandle id="lab-io-resize" controls="lab-io" direction="horizontal" ariaLabel="Resize board I/O and serial"
        value={ioSplit.value} defaultValue={ioSplit.defaultValue} min={ioSplit.min} max={ioSplit.max} valueUnit="percent"
        onResize={ioSplit.onResize} onResizeTo={ioSplit.onResizeTo} onResizeEnd={ioSplit.onResizeEnd} onResizeCancel={ioSplit.onResizeCancel} onResizeReset={ioSplit.onResizeReset} stickyGrip />}
      {serial}
    </div>
    {columnsHeightSplit.active && <ResizeHandle id="lab-run-columns-resize" controls={isStacked ? 'firmware-serial' : 'firmware-run-columns'} direction="vertical"
      ariaLabel={isStacked ? 'Resize serial output height' : io ? 'Resize board I/O and serial height' : 'Resize serial height'}
      value={columnsHeightSplit.value} defaultValue={columnsHeightSplit.defaultValue} min={columnsHeightSplit.min} max={columnsHeightSplit.max} valueUnit="pixels"
      onResize={columnsHeightSplit.onResize} onResizeTo={columnsHeightSplit.onResizeTo} onResizeEnd={columnsHeightSplit.onResizeEnd} onResizeCancel={columnsHeightSplit.onResizeCancel} onResizeReset={columnsHeightSplit.onResizeReset} flexGutter />}
    {pins}
    {!run.scenario.coupled && !run.scenario.network && experiment}
  </section>
}
