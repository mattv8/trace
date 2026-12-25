import { useCallback, useRef, useState, type CSSProperties } from 'react'
import { FieldBoard } from './FieldBoard'
import type { FieldBoardProps } from './FieldBoard'
import type { LabReport } from './lab'
import { areFieldsPending } from './labCircuitState'
import { readLabState, writeLabState } from './labPart'
import type { BoardMode } from './labPart'
import { LabScope } from './LabScope.tsx'
import { labBenchBounds, labBenchHeightBounds, labEventsStackBounds, labScopeHeightBounds } from './panelSizes'
import { ResizeHandle } from './ResizeHandle'
import { useResizablePane, type ResizablePaneState } from './useResizablePane'
import './LabBench.css'

/** What Lab hands through to the board of its bench. */
export type BenchBoard = Pick<FieldBoardProps, 'field' | 'layout' | 'load' | 'selected' | 'onSelect' | 'selectedNet' | 'chosenNet' | 'onNet' | 'onPlaceNet' | 'onOpen'> & {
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

/** The three dividers of a bench: board and scope, the bench and what follows, and scope and events where they stand below each other. */
function useBenchDividers(hasEvents: boolean, isVisible: boolean) {
  const grid = useRef<HTMLDivElement>(null)
  const board = useRef<HTMLElement>(null)
  const eventsPane = useRef<HTMLDivElement>(null)
  const containerWidth = () => grid.current?.clientWidth ?? 0
  const isSideBySide = () => containerWidth() >= SIDE_BY_SIDE_PX
  const scopeHeight = () => grid.current?.querySelector('#lab-scope-grid')?.getBoundingClientRect().height ?? 0
  const columns = useResizablePane({
    id: 'lab-bench-resize', unit: 'percent', enabled: true, containerRef: grid,
    measureBounds: () => labBenchBounds({ containerWidth: containerWidth() }),
  })
  const height = useResizablePane({
    id: 'lab-scope-height-resize', unit: 'pixels', enabled: true, containerRef: grid, observeRef: board, measureKey: isVisible,
    measureCurrent: () => isSideBySide() ? grid.current?.getBoundingClientRect().height ?? 0 : scopeHeight(),
    measureBounds: () => {
      const size = { containerWidth: containerWidth(), viewportWidth: window.innerWidth, viewportHeight: window.innerHeight }
      return isSideBySide() ? labBenchHeightBounds({ ...size, boardHeight: board.current?.offsetHeight ?? 0 }) : labScopeHeightBounds(size)
    },
  })
  const events = useResizablePane({
    id: 'lab-events-stack-resize', unit: 'pixels', invert: true, enabled: hasEvents, containerRef: grid,
    measureCurrent: () => eventsPane.current?.getBoundingClientRect().height ?? 0,
    measureBounds: () => labEventsStackBounds({ containerWidth: containerWidth(), viewportWidth: window.innerWidth }),
  })
  return { grid, board, eventsPane, columns, height, events }
}

const handleProps = ({ value, defaultValue, min, max, onResize, onResizeTo, onResizeEnd, onResizeCancel, onResizeReset }: ResizablePaneState) =>
  ({ value, defaultValue, min, max, onResize, onResizeTo, onResizeEnd, onResizeCancel, onResizeReset })

export function LabBench({ board, report, canHaveFields, storageKey, project, canRun, onConnectGenerator }: LabBenchProps) {
  const { field } = board
  const [mode, setMode] = useState<BoardMode>(() => readLabState(storageKey).boardMode ?? 'traces')
  const [placesHost, setPlacesHost] = useState<HTMLElement | null>(null)
  const [eventsHost, setEventsHost] = useState<HTMLElement | null>(null)
  const hasPlaces = !!(field.data ?? field.summary)
  const { grid, board: boardPane, eventsPane, columns, height, events } = useBenchDividers(report.events.length > 0, board.visible)
  const sizes = {
    ...(columns.hasCustomSize && { '--lab-bench-board': `${columns.value}` }),
    ...(height.hasCustomSize && { '--lab-scope-height': `${height.value}px` }),
  } as CSSProperties
  const showEventsHost = useCallback((host: HTMLDivElement | null) => {
    eventsPane.current = host
    setEventsHost(host)
  }, [eventsPane])
  const isPending = canHaveFields && !hasPlaces && areFieldsPending(field.state)

  function changeMode(next: BoardMode) {
    setMode(next)
    writeLabState(storageKey, { boardMode: next })
  }
  return <>
    <div id="lab-bench-grid" className="lab-bench-grid" ref={grid} data-resizable={columns.active || undefined}
      data-columns-resized={columns.hasCustomSize || undefined} data-height-resized={height.hasCustomSize || undefined} style={sizes}>
      <div className="lab-bench-pair">
        <FieldBoard {...board} project={project} canRun={canRun} onConnectGenerator={onConnectGenerator}
          mode={mode} onMode={changeMode} placesHost={placesHost} paneRef={boardPane} />
        {columns.active && <ResizeHandle id="lab-bench-resize" controls="lab-bench-board" direction="horizontal" ariaLabel="Resize board and scope" valueUnit="percent" {...handleProps(columns)} stickyGrip />}
        <LabScope report={report} field={field} general eventsHost={eventsHost} />
      </div>
      <div id="lab-bench-places" className="panel" hidden={!hasPlaces && !isPending}>
        {isPending && <div className="lab-bench-pending"><h3>Places</h3><p className="muted">They appear when the fields are calculated.</p></div>}
        <div ref={setPlacesHost} />
      </div>
    </div>
    {height.active && <ResizeHandle id="lab-scope-height-resize" controls="lab-bench-grid" direction="vertical" ariaLabel="Resize bench height" valueUnit="pixels" {...handleProps(height)} flexGutter />}
    {events.active && <ResizeHandle id="lab-events-stack-resize" controls="lab-events" direction="vertical" ariaLabel="Resize scope and events" valueUnit="pixels" {...handleProps(events)} flexGutter />}
    <div id="lab-bench-events" ref={showEventsHost} data-resized={events.hasCustomSize || undefined}
      style={events.hasCustomSize ? { '--lab-events-stack-height': `${events.value}px` } as CSSProperties : undefined} />
  </>
}
