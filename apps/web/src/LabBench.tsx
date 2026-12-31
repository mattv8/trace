import { useCallback, useRef, useState, type CSSProperties } from 'react'
import { FieldBoard } from './FieldBoard'
import { FieldStatus } from './FieldStatus'
import type { FieldBoardProps } from './FieldBoard'
import type { LabReport, TraceDisplayMeta } from './lab'
import { benchLayout, type BenchLayout } from './labBenchLayout'
import { areFieldsPending } from './labCircuitState'
import { readLabState, writeLabState } from './labPart'
import type { BoardMode } from './labPart'
import { isOperatingPointTable } from './labScope'
import { LabScope } from './LabScope.tsx'
import { BENCH_ULTRAWIDE_PX, labBenchBounds, labBenchEventsBounds, labBenchHeightBounds, labBoardHeightBounds, labPlacesHeightBounds, labScopeHeightBounds, readPanelSize } from './panelSizes'
import { ResizeHandle } from './ResizeHandle'
import { useMedia } from './useMedia'
import { useContainerWidthBand, useIsomorphicLayoutEffect, useResizablePane, type ResizablePaneState } from './useResizablePane'
import { hasWebGl } from './webGl'
import './LabBench.css'

/** What Lab hands through to the board of its bench. */
export type BenchBoard = Pick<FieldBoardProps, 'field' | 'layout' | 'load' | 'selected' | 'onSelect' | 'selectedNet' | 'chosenNet' | 'onNet' | 'onPlaceNet' | 'onOpen' | 'onChangeLimit'> & {
  /** False while Lab or its Circuit part is hidden: no canvas and no field ids exist then. */
  visible: boolean
}

type LabBenchProps = Pick<FieldBoardProps, 'project' | 'canRun' | 'onConnectGenerator'> & {
  board: BenchBoard
  report: LabReport
  traceMeta?: Record<string, TraceDisplayMeta>
  /** False for a run that is not stored, which never gets fields. */
  canHaveFields: boolean
  /** The first moment after a run of this page. */
  isStarting: boolean
  storageKey: string
}

/** From this width on, the board stands beside the scope. The same number is in LabBench.css. */
const SIDE_BY_SIDE_PX = 960
/** Says why the places are gone, and with them their dividers. */
const STATUS_LINE = '#lab-field-status .field-status'

/** The dividers of a bench: board and scope, the board and what is below it, places and scope, the bench and what follows, and the events. */
function useBenchDividers(layout: BenchLayout, hasEvents: boolean, isVisible: boolean, showsPlaces: boolean, boardHasNote: boolean, report: LabReport) {
  const grid = useRef<HTMLDivElement>(null)
  const board = useRef<HTMLElement>(null)
  const placesPane = useRef<HTMLDivElement>(null)
  const eventsPane = useRef<HTMLDivElement>(null)
  const band = useContainerWidthBand(grid, SIDE_BY_SIDE_PX)
  const wideBand = useContainerWidthBand(grid, BENCH_ULTRAWIDE_PX)
  const isSideBySide = band === 'wide'
  const isUltrawide = wideBand === 'wide'
  const isStacked = band === 'narrow'
  const isA5 = isUltrawide && (layout === 'band' || layout === 'paired')
  const naturalA5Height = useRef(0)
  const lastA5Key = useRef('')
  const lastReportRef = useRef(report)
  const isHeightResizedRef = useRef(readPanelSize('lab-scope-height-resize:row') !== undefined)
  const a5Key = isA5 ? layout : ''
  if (lastA5Key.current !== a5Key || lastReportRef.current !== report) {
    naturalA5Height.current = 0
    lastA5Key.current = a5Key
    lastReportRef.current = report
  }
  const isCompactSideBySide = isSideBySide && layout === 'compact'
  const isRowSplitInside = isSideBySide && !isUltrawide && (layout === 'band' || layout === 'paired')
  const isEventsInGrid = isSideBySide && layout === 'paired'
  const isPhone = useMedia('(max-width: 719px)')
  const containerWidth = () => grid.current?.clientWidth ?? 0
  const room = () => ({ containerWidth: containerWidth(), viewportWidth: window.innerWidth, viewportHeight: window.innerHeight })
  const scopeHeight = () => grid.current?.querySelector('#lab-scope-grid')?.getBoundingClientRect().height ?? 0
  const boardCanvasHeight = () => board.current?.querySelector('.field-board-canvas > .viewer-canvas')?.getBoundingClientRect().height ?? 0
  const boardChrome = () => [...(board.current?.children ?? [])].reduce((sum, el) => {
    if (el.classList.contains('field-board-canvas')) return sum
    const style = getComputedStyle(el)
    return sum + (el as HTMLElement).offsetHeight + (parseFloat(style.marginTop) || 0) + (parseFloat(style.marginBottom) || 0)
  }, 2)
  const columns = useResizablePane({
    id: 'lab-bench-resize', unit: 'percent', enabled: true, containerRef: grid,
    measureKey: String(isA5), measureBounds: () => labBenchBounds({ containerWidth: containerWidth(), hasPlacesColumn: isA5 }),
  })
  const height = useResizablePane({
    id: 'lab-scope-height-resize', storageId: isSideBySide ? 'lab-scope-height-resize:row' : 'lab-scope-height-resize:scope',
    unit: 'pixels', enabled: !isCompactSideBySide, containerRef: grid, observeRef: board, measureKey: `${isVisible}:${layout}:${isSideBySide}:${isUltrawide}:${boardHasNote}`,
    measureCurrent: () => isA5 ? grid.current?.getBoundingClientRect().height ?? 0 : isSideBySide ? Math.max(board.current?.getBoundingClientRect().height ?? 0, scopeHeight()) : scopeHeight(),
    measureBounds: () => {
      const gridHeight = isA5 ? grid.current?.getBoundingClientRect().height ?? 0 : 0
      if (isA5 && !isHeightResizedRef.current) naturalA5Height.current = Math.max(naturalA5Height.current, gridHeight)
      return isSideBySide ? labBenchHeightBounds({ ...room(), boardChrome: boardChrome(), boardVisible: isVisible, hasStackedEventsColumn: isA5 && layout === 'paired', benchHeight: isA5 ? Math.max(naturalA5Height.current, gridHeight) : 0 }) : labScopeHeightBounds(room())
    },
  })
  const wasHeightResized = isHeightResizedRef.current
  isHeightResizedRef.current = height.active ? height.hasCustomSize : readPanelSize(isSideBySide ? 'lab-scope-height-resize:row' : 'lab-scope-height-resize:scope') !== undefined
  if (wasHeightResized && !isHeightResizedRef.current) naturalA5Height.current = 0
  const boardHeight = useResizablePane({
    id: 'lab-board-height-resize', unit: 'pixels', enabled: isVisible && (isStacked || isCompactSideBySide), containerRef: grid, observeRef: board,
    measureKey: `${isVisible}:${layout}:${isSideBySide}`,
    measureCurrent: boardCanvasHeight,
    measureBounds: () => labBoardHeightBounds({ ...room(), isCompactSideBySide }),
  })
  const placesHeight = useResizablePane({
    id: 'lab-places-height-resize', unit: 'pixels', enabled: showsPlaces && isStacked, containerRef: grid, observeRef: placesPane,
    measureKey: `${showsPlaces}:${isStacked}:${isPhone}`,
    measureCurrent: () => placesPane.current?.getBoundingClientRect().height ?? 0,
    measureBounds: () => labPlacesHeightBounds(room()),
  })
  const events = useResizablePane({
    id: 'lab-events-stack-resize', unit: 'pixels', enabled: hasEvents && !isEventsInGrid, containerRef: grid,
    measureCurrent: () => (eventsPane.current?.querySelector('#lab-events') ?? eventsPane.current)?.getBoundingClientRect().height ?? 0,
    measureBounds: () => labBenchEventsBounds({ containerWidth: containerWidth(), viewportWidth: window.innerWidth }),
  })
  return { grid, board, placesPane, eventsPane, isSideBySide, isCompactSideBySide, isStacked, isPhone, isRowSplitInside, isEventsInGrid, columns, height, boardHeight, placesHeight, events }
}

const handleProps = ({ value, defaultValue, min, max, onResize, onResizeTo, onResizeEnd, onResizeCancel, onResizeReset }: ResizablePaneState) =>
  ({ value, defaultValue, min, max, onResize, onResizeTo, onResizeEnd, onResizeCancel, onResizeReset })

export function LabBench({ board, report, traceMeta, canHaveFields, isStarting, storageKey, project, canRun, onConnectGenerator }: LabBenchProps) {
  const { field } = board
  const [mode, setMode] = useState<BoardMode>(() => readLabState(storageKey).boardMode ?? 'traces')
  const [placesHost] = useState<HTMLDivElement | null>(() => {
    if (typeof document === 'undefined') return null
    const host = document.createElement('div')
    host.className = 'lab-bench-places-body'
    return host
  })
  const placesSlot = useRef<HTMLDivElement>(null)
  const [eventsHost, setEventsHost] = useState<HTMLElement | null>(null)
  const hasPlaces = !!field.shown
  const isPending = canHaveFields && !hasPlaces && areFieldsPending(field.state)
  const showsPlaces = hasPlaces || isPending
  const hasEvents = report.events.length > 0
  const layout = benchLayout({ report, showsPlaces })
  const shownMode = hasWebGl() ? mode : 'traces'
  const boardHasNote = (!!field.result && field.result.revision !== project.revision) || (!project.jobs.some(item => item.revision === project.revision && item.kind === 'preview' && item.files.length > 0) && shownMode === 'traces')
  const { grid, board: boardPane, placesPane, eventsPane, isSideBySide, isCompactSideBySide, isStacked, isPhone, isRowSplitInside, isEventsInGrid, columns, height, boardHeight, placesHeight, events } = useBenchDividers(layout, hasEvents, board.visible, showsPlaces, boardHasNote, report)
  const placesInPair = isStacked && !isPhone
  const active = typeof document === 'undefined' ? null : document.activeElement as HTMLElement | null
  const focusedPlace = placesHost?.contains(active) ? active : null
  const isHeightHandleFocused = active?.id === 'lab-scope-height-resize'
  useIsomorphicLayoutEffect(() => {
    if (placesSlot.current && placesHost) {
      if (placesHost.parentNode !== placesSlot.current) placesSlot.current.appendChild(placesHost)
      if (focusedPlace && document.activeElement !== focusedPlace) focusedPlace.focus({ preventScroll: true })
    }
  }, [placesHost, placesInPair])
  useIsomorphicLayoutEffect(() => {
    if (isHeightHandleFocused) document.getElementById('lab-scope-height-resize')?.focus({ preventScroll: true })
  }, [isRowSplitInside])
  const stackedHeightLabel = hasEvents ? 'Resize scope and events' : 'Resize scope and checks'
  const sizes = {
    ...(columns.hasCustomSize && { '--lab-bench-board': `${columns.value}` }),
    ...(height.hasCustomSize && { '--lab-scope-height': `${height.value}px` }),
    ...(boardHeight.hasCustomSize && { '--lab-board-height': `${boardHeight.value}px` }),
    ...(placesHeight.hasCustomSize && { '--lab-places-height': `${placesHeight.value}px` }),
  } as CSSProperties
  const showEventsHost = useCallback((host: HTMLDivElement | null) => {
    eventsPane.current = host
    setEventsHost(host)
  }, [eventsPane])

  function changeMode(next: BoardMode) {
    setMode(next)
    writeLabState(storageKey, { boardMode: next })
  }
  // Stacked desktop puts places before scope; all other layouts put them after scope.
  const places = <>
    <div id="lab-bench-places" ref={placesPane} className="panel" hidden={!showsPlaces}>
      {isPending && <div className="lab-bench-pending"><h3>Places</h3><p className="muted">They appear when the fields are calculated.</p></div>}
      <div ref={placesSlot} className="lab-bench-places-slot" />
    </div>
    {placesHeight.active && <ResizeHandle id="lab-places-height-resize" controls="lab-bench-places" direction="vertical" ariaLabel="Resize places and scope" valueUnit="pixels" {...handleProps(placesHeight)} heir={STATUS_LINE} />}
  </>
  const eventsContainer = <div id="lab-bench-events" ref={showEventsHost} data-resized={(!isEventsInGrid && events.hasCustomSize) || undefined}
    style={!isEventsInGrid && events.hasCustomSize ? { '--lab-events-stack-height': `${events.value}px` } as CSSProperties : undefined} />
  return <>
    <div id="lab-bench-grid" className="lab-bench-grid" ref={grid} data-bench-layout={layout} data-resizable={columns.active || undefined}
      data-field-operating-point={isOperatingPointTable(report, true) || undefined}
      data-height-resizable={(isRowSplitInside && height.active) || undefined}
      data-columns-resized={columns.hasCustomSize || undefined} data-height-resized={height.hasCustomSize || undefined}
      data-has-places={showsPlaces || undefined} data-board-resizable={boardHeight.active || undefined} data-board-resized={boardHeight.hasCustomSize || undefined}
      data-places-resizable={placesHeight.active || undefined} data-places-resized={placesHeight.hasCustomSize || undefined} style={sizes}>
      <div className="lab-bench-pair">
        <div className="lab-bench-board-col">
          <FieldBoard {...board} project={project} canRun={canRun} onConnectGenerator={onConnectGenerator}
            mode={mode} onMode={changeMode} placesHost={placesHost} paneRef={boardPane}
            statusLine={canHaveFields ? <FieldStatus field={field} canRun={canRun} isStarting={isStarting} /> : <p className="muted">This result is not stored, so it has no fields.</p>} />
          {boardHeight.active && <ResizeHandle id="lab-board-height-resize" controls="lab-bench-board" direction="vertical" ariaLabel={isCompactSideBySide ? 'Resize board height' : showsPlaces ? 'Resize board and places' : 'Resize board and scope'} valueUnit="pixels" {...handleProps(boardHeight)} heir={STATUS_LINE} />}
        </div>
        {placesInPair && places}
        {columns.active && <ResizeHandle id="lab-bench-resize" controls="lab-bench-board" direction="horizontal" ariaLabel="Resize board and scope" valueUnit="percent" {...handleProps(columns)} stickyGrip />}
        <LabScope report={report} traceMeta={traceMeta} field={field} general eventsHost={eventsHost} />
      </div>
      {isRowSplitInside && height.active && <ResizeHandle id="lab-scope-height-resize" controls="lab-bench-grid" direction="vertical" ariaLabel="Resize board and scope row" valueUnit="pixels" {...handleProps(height)} heir={STATUS_LINE} />}
      {!placesInPair && places}
      {isEventsInGrid && eventsContainer}
    </div>
    {!isRowSplitInside && height.active && <ResizeHandle id="lab-scope-height-resize" controls={isSideBySide ? 'lab-bench-grid' : 'lab-scope-grid'} direction="vertical" ariaLabel={isSideBySide ? 'Resize bench height' : stackedHeightLabel} valueUnit="pixels" {...handleProps(height)} heir={STATUS_LINE} flexGutter />}
    {!isEventsInGrid && eventsContainer}
    {!isEventsInGrid && events.active && <ResizeHandle id="lab-events-stack-resize" controls="lab-events" direction="vertical" ariaLabel="Resize events and checks" valueUnit="pixels" {...handleProps(events)} flexGutter />}
  </>
}
