export const PANEL_SIZES_STORAGE_KEY = 'trace-panel-sizes';
export const GUTTER_PX = 9;
export const BENCH_PLACES_COL_PX = 300;
/** From this width on, band and paired add a 300px Places column. The same number is in LabBench.css. */
export const BENCH_ULTRAWIDE_PX = 1360;
/** From this width on, Board I/O stands beside Serial. The same number is in LabRunDetail.css. */
export const FIRMWARE_IO_SPLIT_PX = 720;
/** From this width on, sparse-io places Serial beside Pins. The same number is in LabRunDetail.css. */
export const FIRMWARE_SIGNALS_SPLIT_PX = 1040;
/** From this width on, row-bento uses three columns (Board I/O, Serial, Pins). The same number is in LabRunDetail.css. */
export const FIRMWARE_ULTRAWIDE_PX = 1360;
const FIRMWARE_IO_MIN_PX = 334;
const BENCH_STACKED_EVENTS_MIN_PX = 180 + 120 + GUTTER_PX;
export const MIN_USABLE_RESIZE_RANGE_PX = 64;
const EVENTS_MIN_PX = 140;
const EVENTS_MAX_PX = 480;
const EVENTS_DEFAULT_PX = 220;
const BOARD_MIN_CANVAS_PX = 160;
/** An entry of an open run fits below the heading and the time limit. */
const FIRMWARE_RUNS_MIN_PX = 240;

export type ResizeUnit = 'pixels' | 'percent';
export interface SplitBounds {
  active: boolean;
  defaultValue: number;
  min: number;
  max: number;
  spanPx: number;
}

export function readPanelSizes(): Record<string, number> {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(PANEL_SIZES_STORAGE_KEY) ?? '{}');
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed) || Object.getPrototypeOf(parsed) !== Object.prototype) return {};
    return Object.fromEntries(Object.entries(parsed).filter(([, value]) => typeof value === 'number' && Number.isFinite(value) && value > 0));
  } catch {
    return {};
  }
}

export function readPanelSize(id: string): number | undefined {
  return readPanelSizes()[id];
}

export function writePanelSize(id: string, value: number): void {
  if (!Number.isFinite(value) || value <= 0) return;
  try {
    localStorage.setItem(PANEL_SIZES_STORAGE_KEY, JSON.stringify({ ...readPanelSizes(), [id]: value }));
  } catch {
    // Storage can be unavailable or disabled.
  }
}

export function clearPanelSize(id: string): void {
  try {
    const sizes = readPanelSizes();
    delete sizes[id];
    localStorage.setItem(PANEL_SIZES_STORAGE_KEY, JSON.stringify(sizes));
  } catch {
    // Storage can be unavailable or disabled.
  }
}

export function readTokenPx(name: string, fallback: number): number {
  if (typeof window === 'undefined' || typeof getComputedStyle === 'undefined') return fallback;
  const parsed = parseFloat(getComputedStyle(document.documentElement).getPropertyValue(name));
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

export function clampSize(value: number, min: number, max: number): number {
  if (!Number.isFinite(value)) return min;
  return Math.max(min, Math.min(value, Math.max(min, max)));
}

export function hasUsableRange(minPx: number, maxPx: number): boolean {
  return maxPx - minPx >= MIN_USABLE_RESIZE_RANGE_PX;
}

export function applyResizeDelta({ current, deltaPx, min, max, unit, spanPx, invert }: {
  current: number; deltaPx: number; min: number; max: number; unit: ResizeUnit; spanPx: number; invert?: boolean;
}): number {
  if (unit === 'percent' && spanPx <= 0) return clampSize(current, min, max);
  const delta = (invert ? -deltaPx : deltaPx) * (unit === 'percent' ? 100 / spanPx : 1);
  return clampSize(unit === 'percent' ? current + delta : Math.round(current + delta), min, max);
}

function pixelBounds({ available, min, rawMax, defaultValue, spanPx }: {
  available: boolean; min: number; rawMax: number; defaultValue: number; spanPx: number;
}): SplitBounds {
  return { active: available && hasUsableRange(min, rawMax), min, max: Math.max(min, rawMax), defaultValue, spanPx };
}

function percentBounds({ available, spanPx, minPx, maxPx }: {
  available: boolean; spanPx: number; minPx: number; maxPx: number;
}): SplitBounds {
  const min = spanPx > 0 ? minPx / spanPx * 100 : 0;
  const rawMax = spanPx > 0 ? maxPx / spanPx * 100 : 100;
  const max = Math.max(min, rawMax);
  return { active: available && spanPx > 0 && hasUsableRange(minPx, maxPx), min, max, defaultValue: clampSize(41.7, min, max), spanPx };
}

export function inspectorBounds({ workspaceWidth, viewportWidth, isCanvas, drawersOpen, railWidth, drawerWidth }: {
  workspaceWidth: number; viewportWidth: number; isCanvas: boolean; drawersOpen: boolean; railWidth: number; drawerWidth: number;
}): SplitBounds {
  const mainMin = isCanvas ? railWidth + (drawersOpen ? GUTTER_PX + drawerWidth + GUTTER_PX : GUTTER_PX) + 360 : 480;
  return pixelBounds({ available: workspaceWidth > 0 && (viewportWidth >= 1024 || (viewportWidth >= 720 && !isCanvas)), min: 240, rawMax: Math.min(560, workspaceWidth - GUTTER_PX * 3 - mainMin), defaultValue: 275, spanPx: workspaceWidth });
}

export function drawersBounds({ mainViewWidth, viewportWidth, railWidth }: { mainViewWidth: number; viewportWidth: number; railWidth: number }): SplitBounds {
  return pixelBounds({ available: viewportWidth >= 1024 && mainViewWidth > 0, min: 220, rawMax: Math.min(440, mainViewWidth - railWidth - GUTTER_PX * 2 - 360), defaultValue: 274, spanPx: mainViewWidth });
}

export function viewPanelBounds({ drawersHeight, viewportWidth }: { drawersHeight: number; viewportWidth: number }): SplitBounds {
  const max = drawersHeight - GUTTER_PX - 180;
  return pixelBounds({ available: viewportWidth >= 720 && drawersHeight > 0, min: 120, rawMax: max, defaultValue: clampSize(Math.round(drawersHeight * 0.5), 120, max), spanPx: drawersHeight });
}

/** `keptHeights` are the panels above the notes that keep their height, each followed by its gutter. */
export function designNotesBounds({ panelHeight, keptHeights, notesSummaryHeight, viewportWidth }: {
  panelHeight: number; keptHeights: number[]; notesSummaryHeight: number; viewportWidth: number;
}): SplitBounds {
  const keptTotal = keptHeights.reduce((total, height) => total + height + GUTTER_PX, 0);
  const max = panelHeight - keptTotal - notesSummaryHeight - GUTTER_PX - 260 - 2;
  return pixelBounds({ available: viewportWidth >= 720 && panelHeight > 0, min: 120, rawMax: max, defaultValue: clampSize(Math.round(panelHeight * 0.45), 120, max), spanPx: panelHeight });
}

export function labFirmwareBenchBounds({ containerWidth }: { containerWidth: number }): SplitBounds {
  return pixelBounds({ available: containerWidth >= 960, min: 280, rawMax: Math.min(480, containerWidth - GUTTER_PX - 520), defaultValue: 320, spanPx: containerWidth });
}

export function firmwarePinsColPx(containerWidth: number): number {
  return clampSize(Math.round(containerWidth * 0.55 - 290), 460, 760);
}

export function labIoBounds({ containerWidth, hasPinsCol = false }: {
  containerWidth: number; hasPinsCol?: boolean;
}): SplitBounds {
  const spanPx = hasPinsCol
    ? containerWidth - firmwarePinsColPx(containerWidth) - GUTTER_PX * 2
    : containerWidth - GUTTER_PX;
  const bounds = percentBounds({
    available: containerWidth >= (hasPinsCol ? FIRMWARE_ULTRAWIDE_PX : FIRMWARE_IO_SPLIT_PX),
    spanPx,
    minPx: FIRMWARE_IO_MIN_PX,
    maxPx: Math.min(560, spanPx - (hasPinsCol ? 360 : 310)),
  });
  const defaultPx = hasPinsCol
    ? clampSize(containerWidth * 0.24, FIRMWARE_IO_MIN_PX, 460)
    : clampSize(containerWidth * 0.42, FIRMWARE_IO_MIN_PX, 500);
  const defaultValue = spanPx > 0 ? clampSize(defaultPx / spanPx * 100, bounds.min, bounds.max) : bounds.min;
  return { ...bounds, defaultValue };
}

export function labCircuitSidebarBounds({ containerWidth }: { containerWidth: number }): SplitBounds {
  return pixelBounds({ available: containerWidth >= 960, min: 280, rawMax: Math.min(420, containerWidth - GUTTER_PX - 520), defaultValue: 300, spanPx: containerWidth });
}

export function labNewSimulationBounds({ containerWidth, budgetHeight, summaryHeight, viewportWidth, viewportHeight, contentHeight }: {
  containerWidth: number; budgetHeight: number; summaryHeight: number; viewportWidth: number; viewportHeight: number; contentHeight: number;
}): SplitBounds {
  if (containerWidth >= 960) {
    const max = budgetHeight - summaryHeight - GUTTER_PX - 160;
    return pixelBounds({ available: budgetHeight > 0, min: 160, rawMax: max, defaultValue: clampSize(Math.round(budgetHeight * 0.58), 160, max), spanPx: budgetHeight });
  }
  const min = 160;
  const rawMax = Math.min(Math.round(contentHeight), Math.round(viewportHeight * 0.85) - summaryHeight);
  return pixelBounds({ available: viewportWidth >= 720 && containerWidth > 0 && viewportHeight > 0 && contentHeight > 0, min, rawMax, defaultValue: clampSize(Math.round(viewportHeight * 0.58), min, Math.max(min, rawMax)), spanPx: viewportHeight });
}

export function labEventsBounds({ containerWidth }: { containerWidth: number }): SplitBounds {
  return pixelBounds({ available: containerWidth >= 880, min: 220, rawMax: Math.min(420, containerWidth - GUTTER_PX - 480), defaultValue: 260, spanPx: containerWidth });
}

export function notesComposerBounds({ panelHeight, toolbarHeight, viewportWidth }: {
  panelHeight: number; toolbarHeight: number; viewportWidth: number;
}): SplitBounds {
  const min = 160;
  const rawMax = panelHeight - toolbarHeight - GUTTER_PX * 2 - 180;
  return pixelBounds({ available: viewportWidth >= 720 && panelHeight > 0, min, rawMax, defaultValue: clampSize(240, min, Math.max(min, rawMax)), spanPx: panelHeight });
}

export function labFirmwareRunsBounds({ containerWidth, budgetHeight }: { containerWidth: number; budgetHeight: number }): SplitBounds {
  const min = 160;
  const rawMax = budgetHeight - GUTTER_PX - FIRMWARE_RUNS_MIN_PX;
  return pixelBounds({ available: containerWidth >= 960 && budgetHeight > 0, min, rawMax, defaultValue: clampSize(Math.round(budgetHeight * 0.5), min, Math.max(min, rawMax)), spanPx: budgetHeight });
}

export function labRunColumnsBounds({ containerWidth, viewportWidth, viewportHeight, naturalHeight = 0 }: {
  containerWidth: number; viewportWidth: number; viewportHeight: number; naturalHeight?: number;
}): SplitBounds {
  const min = 220;
  const rawMax = Math.max(Math.min(760, Math.max(480, Math.round(viewportHeight * 0.75))), Math.round(naturalHeight));
  return pixelBounds({ available: containerWidth > 0 && viewportWidth >= 720 && viewportHeight > 0, min, rawMax, defaultValue: clampSize(380, min, Math.max(min, rawMax)), spanPx: viewportHeight });
}

export function labScopeHeightBounds({ containerWidth, viewportWidth, viewportHeight }: {
  containerWidth: number; viewportWidth: number; viewportHeight: number;
}): SplitBounds {
  const min = 240;
  const rawMax = Math.min(820, Math.max(520, Math.round(viewportHeight * 0.78)));
  return pixelBounds({ available: viewportWidth >= 720 && containerWidth > 0 && viewportHeight > 0, min, rawMax, defaultValue: clampSize(480, min, Math.max(min, rawMax)), spanPx: viewportHeight });
}

export function labEventsStackBounds({ containerWidth, viewportWidth }: { containerWidth: number; viewportWidth: number }): SplitBounds {
  return pixelBounds({ available: viewportWidth >= 720 && containerWidth > 0 && containerWidth < 880, min: EVENTS_MIN_PX, rawMax: EVENTS_MAX_PX, defaultValue: EVENTS_DEFAULT_PX, spanPx: EVENTS_MAX_PX });
}

/** The board gets 0.8 parts and the scope 1 part, until the person moves the divider. */
const BENCH_BOARD_PERCENT = 100 * 0.8 / 1.8;

export function labBenchBounds({ containerWidth, hasPlacesColumn = false }: {
  containerWidth: number; hasPlacesColumn?: boolean;
}): SplitBounds {
  const spanPx = hasPlacesColumn ? containerWidth - BENCH_PLACES_COL_PX - GUTTER_PX * 2 : containerWidth - GUTTER_PX;
  const bounds = percentBounds({ available: containerWidth >= (hasPlacesColumn ? BENCH_ULTRAWIDE_PX : 960), spanPx, minPx: 360, maxPx: spanPx - 520 });
  return { ...bounds, defaultValue: clampSize(BENCH_BOARD_PERCENT, bounds.min, bounds.max) };
}

/** A bench row beside its board: keeps invariant room for the board chrome and canvas (and stacked events in ultrawide A5). */
export function labBenchHeightBounds({ boardChrome, boardVisible, containerWidth, viewportWidth, viewportHeight, hasStackedEventsColumn = false, benchHeight = 0 }: {
  boardChrome: number; boardVisible: boolean; containerWidth: number; viewportWidth: number; viewportHeight: number; hasStackedEventsColumn?: boolean; benchHeight?: number;
}): SplitBounds {
  const bounds = labScopeHeightBounds({ containerWidth, viewportWidth, viewportHeight });
  const boardFloor = boardVisible ? Math.round(boardChrome) + BOARD_MIN_CANVAS_PX : 0;
  const floor = Math.max(boardFloor, hasStackedEventsColumn ? BENCH_STACKED_EVENTS_MIN_PX : 0);
  const min = Math.max(bounds.min, floor);
  const rawMax = Math.max(bounds.max, min + 360, Math.round(benchHeight));
  return pixelBounds({ available: bounds.active, min, rawMax, defaultValue: clampSize(bounds.defaultValue, min, rawMax), spanPx: viewportHeight });
}

export function labBoardHeightBounds({ containerWidth, viewportWidth, viewportHeight, isCompactSideBySide = false }: {
  containerWidth: number; viewportWidth: number; viewportHeight: number; isCompactSideBySide?: boolean;
}): SplitBounds {
  const isSideBySide = containerWidth >= 960;
  const available = viewportWidth >= 720 && containerWidth > 0 && viewportHeight > 0 && (!isSideBySide || isCompactSideBySide);
  const min = BOARD_MIN_CANVAS_PX;
  const rawMax = Math.min(720, Math.round(viewportHeight * 0.7));
  return pixelBounds({ available, min, rawMax, defaultValue: clampSize(280, min, Math.max(min, rawMax)), spanPx: viewportHeight });
}

export function labPlacesHeightBounds({ containerWidth, viewportWidth, viewportHeight }: {
  containerWidth: number; viewportWidth: number; viewportHeight: number;
}): SplitBounds {
  const min = 140;
  const rawMax = Math.max(380, Math.min(900, Math.round(viewportHeight * 0.8)));
  return pixelBounds({ available: viewportWidth >= 720 && containerWidth > 0 && containerWidth < 960 && viewportHeight > 0, min, rawMax, defaultValue: clampSize(380, min, Math.max(min, rawMax)), spanPx: viewportHeight });
}

export function labBenchEventsBounds({ containerWidth, viewportWidth }: { containerWidth: number; viewportWidth: number }): SplitBounds {
  return pixelBounds({ available: viewportWidth >= 720 && containerWidth > 0, min: EVENTS_MIN_PX, rawMax: EVENTS_MAX_PX, defaultValue: EVENTS_DEFAULT_PX, spanPx: EVENTS_MAX_PX });
}

export function labResultListBounds({ containerWidth, viewportWidth, viewportHeight, contentHeight }: {
  containerWidth: number; viewportWidth: number; viewportHeight: number; contentHeight: number;
}): SplitBounds {
  const min = 120;
  const rawMax = Math.min(Math.round(contentHeight), 640, Math.round(viewportHeight * 0.7));
  return pixelBounds({ available: viewportWidth >= 720 && containerWidth > 0 && containerWidth < 960 && viewportHeight > 0 && contentHeight > 0, min, rawMax, defaultValue: clampSize(Math.min(280, Math.round(contentHeight)), min, Math.max(min, rawMax)), spanPx: viewportHeight });
}
