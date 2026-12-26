import { useCallback, useRef, useState, type CSSProperties } from 'react'
import { FieldBoard } from './FieldBoard'
import type { FieldBoardProps } from './FieldBoard'
import type { LabReport } from './lab'
import { areFieldsPending } from './labCircuitState'
import { readLabState, writeLabState } from './labPart'
import type { BoardMode } from './labPart'
import { LabScope } from './LabScope.tsx'
import { labBenchBoardFloor, labBenchBounds, labBenchEventsBounds, labBenchHeightBounds, labBoardHeightBounds, labPlacesHeightBounds, labScopeHeightBounds } from './panelSizes'
import { ResizeHandle } from './ResizeHandle'
import { useMedia } from './useMedia'
import { useContainerWidthBand, useResizablePane, type ResizablePaneState } from './useResizablePane'
import './LabBench.css'

/** What Lab hands through to the board of its bench. */
export type BenchBoard = Pick<FieldBoardProps, 'field' | 'layout' | 'load' | 'selected' | 'onSelect' | 'selectedNet' | 'chosenNet' | 'onNet' | 'onPlaceNet' | 'onOpen' | 'onChangeLimit'> & {
  /** False while Lab or its Circuit part is hidden: no canvas and no field ids exist then. */
  visible: boolean
}

type LabBenchProps = Pick<FieldBoardProps, 'project' | 'canRun' | 'onConnectGenerator'> & {
  board: BenchBoard
  report: LabReport
  /** False for a run that is not stored, which never gets fields. */
  canHaveFields: boolean
  storageKey: string
}

/** From this width on, the board stands beside the scope. The same number is in LabBench.css. */
const SIDE_BY_SIDE_PX = 960
/** Says why the places are gone, and with them their dividers. */
const STATUS_LINE = '#lab-field-status .field-status'

/** The dividers of a bench: board and scope, the board and what is below it, places and scope, the bench and what follows, and the events. */
function useBenchDividers(hasEvents: boolean, isVisible: boolean, showsPlaces: boolean) {
  const grid = useRef<HTMLDivElement>(null)
  const board = useRef<HTMLElement>(null)
  const placesPane = useRef<HTMLDivElement>(null)
  const eventsPane = useRef<HTMLDivElement>(null)
  const band = useContainerWidthBand(grid, SIDE_BY_SIDE_PX)
  const isSideBySide = band === 'wide'
  const isStacked = band === 'narrow'
  const isPhone = useMedia('(max-width: 719px)')
  const containerWidth = () => grid.current?.clientWidth ?? 0
  const room = () => ({ containerWidth: containerWidth(), viewportWidth: window.innerWidth, viewportHeight: window.innerHeight })
  const scopeHeight = () => grid.current?.querySelector('#lab-scope-grid')?.getBoundingClientRect().height ?? 0
  const boardCanvasHeight = () => board.current?.querySelector('.field-board-canvas > .viewer-canvas')?.getBoundingClientRect().height ?? 0
  const boardChrome = () => Math.max(0, (board.current?.offsetHeight ?? 0) - boardCanvasHeight())
  const boardBounds = (benchHeight?: number) => labBoardHeightBounds({ ...room(), boardChrome: boardChrome(), benchHeight, hasPlaces: showsPlaces })
  // The board's divider needs its range in every bench height. Without it the divider would go away, the board
  // would take its own height, the bench would grow, and the divider would come back, without end.
  const boardFloor = () => labBenchBoardFloor({ boardHeight: board.current?.offsetHeight ?? 0, boardChrome: boardChrome(), hasPlaces: showsPlaces, boardVisible: isVisible })
  const columns = useResizablePane({
    id: 'lab-bench-resize', unit: 'percent', enabled: true, containerRef: grid,
    measureBounds: () => labBenchBounds({ containerWidth: containerWidth() }),
  })
  const height = useResizablePane({
    id: 'lab-scope-height-resize', storageId: isSideBySide ? 'lab-scope-height-resize' : 'lab-scope-height-resize:scope',
    unit: 'pixels', enabled: true, containerRef: grid, observeRef: board, measureKey: `${isVisible}:${showsPlaces}:${isSideBySide}`,
    measureCurrent: () => isSideBySide ? grid.current?.getBoundingClientRect().height ?? 0 : scopeHeight(),
    measureBounds: () => isSideBySide ? labBenchHeightBounds({ ...room(), boardHeight: boardFloor(), hasPlaces: showsPlaces }) : labScopeHeightBounds(room()),
  })
  const boardHeight = useResizablePane({
    id: 'lab-board-height-resize', unit: 'pixels', enabled: isVisible && (showsPlaces || isStacked), containerRef: grid, observeRef: board,
    measureKey: `${isVisible}:${showsPlaces}:${isSideBySide}:${height.hasCustomSize ? Math.round(height.value) : 0}`,
    measureCurrent: boardCanvasHeight,
    measureBounds: () => boardBounds(isSideBySide && height.hasCustomSize ? height.value : undefined),
  })
  const placesHeight = useResizablePane({
    id: 'lab-places-height-resize', unit: 'pixels', enabled: showsPlaces && isStacked, containerRef: grid, observeRef: placesPane,
    measureKey: `${showsPlaces}:${isStacked}:${isPhone}`,
    measureCurrent: () => placesPane.current?.getBoundingClientRect().height ?? 0,
    measureBounds: () => labPlacesHeightBounds(room()),
  })
  const events = useResizablePane({
    id: 'lab-events-stack-resize', unit: 'pixels', enabled: hasEvents, containerRef: grid,
    measureCurrent: () => (eventsPane.current?.querySelector('#lab-events') ?? eventsPane.current)?.getBoundingClientRect().height ?? 0,
    measureBounds: () => labBenchEventsBounds({ containerWidth: containerWidth(), viewportWidth: window.innerWidth }),
  })
  return { grid, board, placesPane, eventsPane, isSideBySide, isPhone, columns, height, boardHeight, placesHeight, events }
}

/** The height of the places while the fields of the same result are calculated again, so that the scope below stays where it is. */
function useHeldHeight(pane: React.RefObject<HTMLDivElement | null>, result: string | undefined, hasPlaces: boolean, isPending: boolean) {
  const shownFor = useRef<string>(undefined)
  const height = useRef<number>(undefined)
  if (hasPlaces) {
    shownFor.current = result
    height.current = undefined
  } else if (isPending && shownFor.current === result) {
    // Until this render reaches the page, the places that go now are still there to be measured.
    height.current ??= pane.current?.offsetHeight || undefined
  }
  return isPending && shownFor.current === result ? height.current : undefined
}

const handleProps = ({ value, defaultValue, min, max, onResize, onResizeTo, onResizeEnd, onResizeCancel, onResizeReset }: ResizablePaneState) =>
  ({ value, defaultValue, min, max, onResize, onResizeTo, onResizeEnd, onResizeCancel, onResizeReset })

export function LabBench({ board, report, canHaveFields, storageKey, project, canRun, onConnectGenerator }: LabBenchProps) {
  const { field } = board
  const [mode, setMode] = useState<BoardMode>(() => readLabState(storageKey).boardMode ?? 'traces')
  const [placesHost, setPlacesHost] = useState<HTMLElement | null>(null)
  const [eventsHost, setEventsHost] = useState<HTMLElement | null>(null)
  const hasPlaces = !!(field.data ?? field.summary)
  const isPending = canHaveFields && !hasPlaces && areFieldsPending(field.state)
  const showsPlaces = hasPlaces || isPending
  const hasEvents = report.events.length > 0
  const { grid, board: boardPane, placesPane, eventsPane, isSideBySide, isPhone, columns, height, boardHeight, placesHeight, events } = useBenchDividers(hasEvents, board.visible, showsPlaces)
  const heldHeight = useHeldHeight(placesPane, field.result?.id, hasPlaces, isPending)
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
  // The Tab order follows the layout: places stand before the scope, but on a phone below the pair with the sticky board.
  const places = <>
    <div id="lab-bench-places" ref={placesPane} className="panel" hidden={!showsPlaces} style={{ minHeight: placesHeight.hasCustomSize || isSideBySide && height.hasCustomSize ? undefined : heldHeight }}>
      {isPending && <div className="lab-bench-pending"><h3>Places</h3><p className="muted">They appear when the fields are calculated.</p></div>}
      <div ref={setPlacesHost} />
    </div>
    {placesHeight.active && <ResizeHandle id="lab-places-height-resize" controls="lab-bench-places" direction="vertical" ariaLabel="Resize places and scope" valueUnit="pixels" {...handleProps(placesHeight)} heir={STATUS_LINE} />}
  </>
  return <>
    <div id="lab-bench-grid" className="lab-bench-grid" ref={grid} data-resizable={columns.active || undefined}
      data-columns-resized={columns.hasCustomSize || undefined} data-height-resized={height.hasCustomSize || undefined}
      data-has-places={showsPlaces || undefined} data-board-resizable={boardHeight.active || undefined} data-board-resized={boardHeight.hasCustomSize || undefined}
      data-places-resizable={placesHeight.active || undefined} data-places-resized={placesHeight.hasCustomSize || undefined} style={sizes}>
      <div className="lab-bench-pair">
        <FieldBoard {...board} project={project} canRun={canRun} onConnectGenerator={onConnectGenerator}
          mode={mode} onMode={changeMode} placesHost={placesHost} paneRef={boardPane} />
        {boardHeight.active && <ResizeHandle id="lab-board-height-resize" controls="lab-bench-board" direction="vertical" ariaLabel={showsPlaces ? 'Resize board and places' : 'Resize board and scope'} valueUnit="pixels" {...handleProps(boardHeight)} heir={STATUS_LINE} />}
        {!isPhone && places}
        {columns.active && <ResizeHandle id="lab-bench-resize" controls="lab-bench-board" direction="horizontal" ariaLabel="Resize board and scope" valueUnit="percent" {...handleProps(columns)} stickyGrip />}
        <LabScope report={report} field={field} general eventsHost={eventsHost} />
      </div>
      {isPhone && places}
    </div>
    {height.active && <ResizeHandle id="lab-scope-height-resize" controls={isSideBySide ? 'lab-bench-grid' : 'lab-scope-grid'} direction="vertical" ariaLabel={isSideBySide ? 'Resize bench height' : stackedHeightLabel} valueUnit="pixels" {...handleProps(height)} flexGutter />}
    <div id="lab-bench-events" ref={showEventsHost} data-resized={events.hasCustomSize || undefined}
      style={events.hasCustomSize ? { '--lab-events-stack-height': `${events.value}px` } as CSSProperties : undefined} />
    {events.active && <ResizeHandle id="lab-events-stack-resize" controls="lab-events" direction="vertical" ariaLabel="Resize events and checks" valueUnit="pixels" {...handleProps(events)} flexGutter />}
  </>
}
