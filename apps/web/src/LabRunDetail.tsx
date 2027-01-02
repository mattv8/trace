import { useRef, type CSSProperties, type ReactNode } from 'react'
import type { FirmwareRun, FirmwareTimes } from './firmwareLive'
import type { LabFirmwareRun } from './lab'
import { isActive } from './labFirmwareState'
import { canResizeFirmwareColumns, canResizeFirmwareHeight, firmwareRunLayout, firmwareSideBySideRowHeight, type FirmwareSerialMode } from './labRunLayout'
import { chipSecondsText, endedBadge, evidenceLine, lastStep, openBadge, runEnd, runTitle, type RunEnding } from './labRuns'
import { MetaRow } from './MetaRow'
import { RevisionText, type RevisionMeta } from './RevisionSelect'
import { FIRMWARE_IO_SPLIT_PX, FIRMWARE_SIGNALS_SPLIT_PX, FIRMWARE_ULTRAWIDE_PX, GUTTER_PX, firmwarePinsColPx, labIoBounds, labRunColumnsBounds } from './panelSizes'
import { ResizeHandle } from './ResizeHandle'
import { useRefusalInView } from './useRefusalInView'
import { useContainerWidthBand, useIsomorphicLayoutEffect, useResizablePane } from './useResizablePane'
import './LabRunDetail.css'
import { formatFirmwarePin, formatFirmwarePinSpeech, isPortNamedTarget } from './firmwarePins'

const STM32_PORT_PIN = /\bP([A-H])(1[0-5]|[0-9])\b/i
const NRF52_PORT_PIN = /\bP([01])\.(0[0-9]|[12][0-9]|3[01])\b/i

/** Inverts formatFirmwarePin for a pin name written in the detail text of a check. */
function gpioFromPortName(target: string, detail: string): number | undefined {
  if (target.startsWith('stm32')) {
    const match = STM32_PORT_PIN.exec(detail)
    return match ? 'ABCDEFGH'.indexOf(match[1].toUpperCase()) * 16 + Number(match[2]) : undefined
  }
  if (target.startsWith('nrf52')) {
    const match = NRF52_PORT_PIN.exec(detail)
    return match ? Number(match[1]) * 32 + Number(match[2]) : undefined
  }
  return undefined
}

type Props = { revisionMeta?: RevisionMeta; run: FirmwareRun; times?: FirmwareTimes; now: Date; revision: string; history: string[]; problem: string; onRetry(): void; io: ReactNode; serial: ReactNode; pins: ReactNode; experiment: ReactNode; serialReadable: boolean
  ioCount?: number; serialMode?: FirmwareSerialMode; namesDevice?: boolean; hideSummary?: boolean; linkedGpios?: ReadonlySet<number>; onHoverGpio?(gpio: number | null): void; pinLabels?: Record<string, { name: string }>
  /** The run in the list of open runs, null once it has ended. */
  open: LabFirmwareRun | null
  ending: RunEnding }

export function LabRunDetail({ run, times, now, revision, revisionMeta, history, problem, onRetry, io, ioCount, serial, serialMode, pins, experiment, serialReadable, open, ending, namesDevice = true, hideSummary = false, linkedGpios, onHoverGpio, pinLabels }: Props) {
  const detailRef = useRef<HTMLElement>(null)
  const columnsRef = useRef<HTMLDivElement>(null)
  const refusalRef = useRefusalInView(ending.problem, run.id)
  const naturalRowHeight = useRef(0)
  const lastNaturalKey = useRef('')
  const focusedHandle = useRef<'io' | 'row' | null>(null)
  const hasChecks = run.kind !== 'start' && run.kind !== 'live' && run.status !== 'error'
  const resolvedIoCount = ioCount ?? (io ? 1 : 0)
  const resolvedSerialMode: FirmwareSerialMode = serialMode ?? (serialReadable ? 'terminal' : 'viewer')
  const hasIoReadings = Boolean(io) && resolvedIoCount > 0
  const layout = firmwareRunLayout({ hasIoReadings, serialMode: resolvedSerialMode })
  const wideBand = useContainerWidthBand(detailRef, FIRMWARE_IO_SPLIT_PX)
  const signalsBand = useContainerWidthBand(detailRef, FIRMWARE_SIGNALS_SPLIT_PX)
  const ultrawideBand = useContainerWidthBand(detailRef, FIRMWARE_ULTRAWIDE_PX)
  const isWide = wideBand === 'wide'
  const isStacked = wideBand === 'narrow'
  const isSignalsWide = signalsBand === 'wide'
  const isUltrawide = ultrawideBand === 'wide'
  const isUltrawide3Col = isUltrawide && layout === 'row-bento'
  const isTerminalStacked = isStacked || (layout === 'sparse-io' && !isSignalsWide)
  const isSideBySideRow = !isTerminalStacked && canResizeFirmwareHeight({ serialMode: resolvedSerialMode })
  const isRowSplitInside = (isWide && !isUltrawide3Col && layout === 'row-bento') || (isStacked && resolvedSerialMode === 'terminal') || (layout === 'sparse-io' && !isSignalsWide)
  const measureSideBySideRow = () => {
    const columns = columnsRef.current
    if (!columns) return 0
    return firmwareSideBySideRowHeight({
      layout,
      isUltrawide3Col,
      columnsHeight: columns.getBoundingClientRect().height,
      ioHeight: columns.querySelector('#lab-io')?.getBoundingClientRect().height ?? 0,
      serialHeight: columns.querySelector('#firmware-serial')?.getBoundingClientRect().height ?? 0,
      pinsHeight: columns.querySelector('#firmware-gpio-lanes')?.getBoundingClientRect().height ?? 0,
    })
  }
  const ioSplit = useResizablePane({
    id: 'lab-io-resize', unit: 'percent', enabled: canResizeFirmwareColumns({ layout, isWide }), containerRef: columnsRef,
    measureKey: `${layout}:${isUltrawide3Col}`,
    measureCurrent: () => {
      const width = columnsRef.current?.clientWidth ?? 0
      const ioWidth = columnsRef.current?.querySelector('#lab-io')?.getBoundingClientRect().width ?? 0
      const spanPx = isUltrawide3Col ? width - firmwarePinsColPx(width) - GUTTER_PX * 2 : width - GUTTER_PX
      return spanPx > 0 && ioWidth > 0 ? ioWidth / spanPx * 100 : 0
    },
    measureBounds: () => labIoBounds({ containerWidth: columnsRef.current?.clientWidth ?? 0, hasPinsCol: isUltrawide3Col }),
  })
  const naturalKey = `${run.id}:${layout}:${isSignalsWide}:${isUltrawide3Col}`
  const columnsHeightSplit = useResizablePane({
    id: 'lab-run-columns-resize', storageId: isTerminalStacked ? 'lab-run-columns-resize:terminal' : 'lab-run-columns-resize:row',
    unit: 'pixels', enabled: canResizeFirmwareHeight({ serialMode: resolvedSerialMode }), containerRef: detailRef, observeRef: columnsRef,
    measureKey: `${run.id}:${layout}:${isStacked}:${isSignalsWide}:${isUltrawide3Col}:${Boolean(io)}:${resolvedSerialMode}`,
    measureCurrent: () => isTerminalStacked
      ? (columnsRef.current?.querySelector('.lab-serial-terminal')?.getBoundingClientRect().height ?? 0)
      : measureSideBySideRow(),
    measureBounds: () => {
      if (lastNaturalKey.current !== naturalKey) {
        lastNaturalKey.current = naturalKey
        naturalRowHeight.current = 0
      }
      if (isSideBySideRow && !detailRef.current?.hasAttribute('data-columns-resized')) {
        naturalRowHeight.current = measureSideBySideRow()
      }
      return labRunColumnsBounds({
        containerWidth: detailRef.current?.clientWidth ?? 0,
        viewportWidth: window.innerWidth,
        viewportHeight: window.innerHeight,
        naturalHeight: isSideBySideRow ? naturalRowHeight.current : 0,
      })
    },
  })
  useIsomorphicLayoutEffect(() => {
    const tracked = focusedHandle.current
    if (!tracked) return
    const id = tracked === 'io' ? 'lab-io-resize' : 'lab-run-columns-resize'
    const handle = detailRef.current?.querySelector<HTMLElement>(`#${id}`)
    const visible = handle && getComputedStyle(handle).display !== 'none'
    const active = document.activeElement
    if (visible) {
      if (active !== handle && (active === document.body || active?.id === 'firmware-run-title')) handle.focus({ preventScroll: true })
      return
    }
    if (active === document.body) {
      detailRef.current?.querySelector<HTMLElement>('#firmware-run-title')?.focus({ preventScroll: true })
      focusedHandle.current = null
    }
  }, [ioSplit.active, columnsHeightSplit.active, isRowSplitInside, isWide, isSignalsWide, isUltrawide3Col, hideSummary, layout])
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
  const driveNames = [...new Set(drives.map(({ gpio }) => pinLabels?.[String(gpio)]?.name || formatFirmwarePin(run.target ?? '', gpio)))]
  return <section id="firmware-run-detail" ref={detailRef} aria-labelledby="firmware-run-title" className="lab-run-detail"
    onFocusCapture={event => {
      const id = (event.target as Element | null)?.id
      focusedHandle.current = id === 'lab-io-resize' ? 'io' : id === 'lab-run-columns-resize' ? 'row' : null
    }}
    onBlurCapture={event => { if (event.relatedTarget instanceof Node) focusedHandle.current = null }}
    onPointerDownCapture={event => {
      if (!(event.target as Element).closest('#lab-io-resize, #lab-run-columns-resize')) focusedHandle.current = null
    }}
    data-columns-resized={columnsHeightSplit.hasCustomSize || undefined}
    style={columnsHeightSplit.hasCustomSize ? { '--lab-run-columns-height': `${columnsHeightSplit.value}px` } as CSSProperties : undefined}>
    {hideSummary && <h2 id="firmware-run-title" className="sr-only" tabIndex={-1}>{runTitle(run)}</h2>}
    {!hideSummary && <header id="firmware-run-summary" className="panel">
      <div className="lab-run-summary-line"><h2 id="firmware-run-title" className="section-title" tabIndex={-1}>{runTitle(run)}</h2>
      <span className="badge" data-status={badge.tone} data-variant="tag">{badge.word}</span>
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
      <div id="firmware-experiment-provenance-grid" className="lab-provenance-grid">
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
          {typeof networkReport.gpio_at_ns === 'number' && <p>Observed {formatFirmwarePinSpeech(run.target ?? '', run.scenario.network.gpio)} at {chipSecondsText(networkReport.gpio_at_ns)} chip time after the peer message. Timing alone does not establish causation.</p>}
        </div>}
      </div>}
      {!!run.scenario.uart?.length && <div id="firmware-experiment-uart">{run.scenario.uart.map(write => <p key={`${write.uart}-${write.at_ns}`}>UART{write.uart} timed write at {chipSecondsText(write.at_ns)}, {write.baud} baud</p>)}</div>}
      </div>
    </section>}
    <div id="firmware-run-columns" ref={columnsRef} className="lab-run-columns" data-firmware-run-columns data-run-layout={layout}
      data-has-io={Boolean(io) || undefined} data-live={hideSummary || undefined} data-resizable={ioSplit.active ? 'true' : undefined}
      data-io-resized={ioSplit.hasCustomSize ? 'true' : undefined} data-height-resizable={(isRowSplitInside && columnsHeightSplit.active) || undefined}
      style={ioSplit.hasCustomSize ? { '--lab-io-split': `${ioSplit.value}` } as CSSProperties : undefined}>
      {io && <div className="lab-io-col">{io}</div>}
      {ioSplit.active && <ResizeHandle id="lab-io-resize" controls="lab-io" direction="horizontal" ariaLabel="Resize board I/O and serial"
        value={ioSplit.value} defaultValue={ioSplit.defaultValue} min={ioSplit.min} max={ioSplit.max} valueUnit="percent"
        onResize={ioSplit.onResize} onResizeTo={ioSplit.onResizeTo} onResizeEnd={ioSplit.onResizeEnd} onResizeCancel={ioSplit.onResizeCancel} onResizeReset={ioSplit.onResizeReset} heir="#firmware-run-title" stickyGrip />}
      {serial}
      {isRowSplitInside && columnsHeightSplit.active && <ResizeHandle id="lab-run-columns-resize" controls={isTerminalStacked ? 'firmware-serial' : 'firmware-run-columns'} direction="vertical"
        ariaLabel={isTerminalStacked ? 'Resize serial output height' : 'Resize board I/O and serial height'}
        value={columnsHeightSplit.value} defaultValue={columnsHeightSplit.defaultValue} min={columnsHeightSplit.min} max={columnsHeightSplit.max} valueUnit="pixels"
        onResize={columnsHeightSplit.onResize} onResizeTo={columnsHeightSplit.onResizeTo} onResizeEnd={columnsHeightSplit.onResizeEnd} onResizeCancel={columnsHeightSplit.onResizeCancel} onResizeReset={columnsHeightSplit.onResizeReset} heir="#firmware-run-title" />}
      {pins}
    </div>
    {!isRowSplitInside && columnsHeightSplit.active && <ResizeHandle id="lab-run-columns-resize" controls="firmware-run-columns" direction="vertical"
      ariaLabel={layout === 'sparse-io' ? 'Resize serial and pins height' : 'Resize workspace row height'} value={columnsHeightSplit.value} defaultValue={columnsHeightSplit.defaultValue} min={columnsHeightSplit.min} max={columnsHeightSplit.max} valueUnit="pixels"
      onResize={columnsHeightSplit.onResize} onResizeTo={columnsHeightSplit.onResizeTo} onResizeEnd={columnsHeightSplit.onResizeEnd} onResizeCancel={columnsHeightSplit.onResizeCancel} onResizeReset={columnsHeightSplit.onResizeReset} heir="#firmware-run-title" flexGutter />}
    {hasChecks && <section id="firmware-checks" className="panel">
      <h3 className="section-title">Checks</h3>
      {!!driveNames.length && <p className="muted">Scenario drives: {driveNames.join(', ')}.</p>}
      <div id="firmware-checks-list" className="lab-checks-list">{checks.length ? checks.map((check, index) => {
        const tone = check.status === 'pass' ? 'pass' : check.status === 'fail' || check.status === 'error' ? 'fail' : 'warning'
        const word = check.status === 'pass' ? 'Pass' : check.status === 'fail' ? 'Failed' : check.status === 'error' ? 'Error' : 'Not verified'
        const scenarioCheck = run.scenario.checks?.[index]
        const scenarioGpio = scenarioCheck && 'gpio' in scenarioCheck && (!check.kind || check.kind === scenarioCheck.kind) ? scenarioCheck.gpio : undefined
        // A serial check quotes the firmware's output, so its detail names no pin of this device.
        const namesPin = check.kind !== 'serial'
        const onPortTarget = isPortNamedTarget(run.target ?? '')
        const structuredGpio = typeof check.gpio === 'number' ? check.gpio : null
        const detailMatch = namesPin && !onPortTarget ? /\bGPIO\s*(\d+)\b/i.exec(check.detail) : null
        const portGpio = namesPin && onPortTarget ? gpioFromPortName(run.target ?? '', check.detail) : undefined
        const candidate = structuredGpio ?? check.report?.gpio ?? scenarioGpio ?? (detailMatch ? Number(detailMatch[1]) : portGpio)
        const gpio = typeof candidate === 'number' && Number.isInteger(candidate) ? candidate : undefined
        const pinName = gpio !== undefined ? pinLabels?.[String(gpio)]?.name : undefined
        return <div className="record-row" data-firmware-check={check.detail} data-linked={gpio !== undefined && linkedGpios?.has(gpio) ? 'true' : undefined} tabIndex={gpio === undefined ? undefined : 0} key={`${check.detail}-${index}`}
          onMouseEnter={gpio === undefined ? undefined : () => onHoverGpio?.(gpio)} onMouseLeave={gpio === undefined ? undefined : () => onHoverGpio?.(null)}
          onFocus={gpio === undefined ? undefined : () => onHoverGpio?.(gpio)} onBlur={gpio === undefined ? undefined : event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) onHoverGpio?.(null) }}>
          <span><span className="badge" data-status={tone}>{word}</span></span>
          <span>{gpio !== undefined && <>{pinName ? <><strong>{pinName}</strong> <span className="mono muted">{formatFirmwarePin(run.target ?? '', gpio)}</span></> : <span className="mono">{formatFirmwarePin(run.target ?? '', gpio)}</span>}{' '}</>}{check.detail}</span></div>
      }) : <p>{open || isActive(run) ? 'Checked when the run has ended.' : ending.code && ending.code !== 'CRASHED' ? 'Not checked, because the run ended early.' : 'No checks reported.'}</p>}</div>
    </section>}
    {!run.scenario.coupled && !run.scenario.network && experiment}
  </section>
}
