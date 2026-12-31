import { afterEach, describe, expect, it, vi } from 'vitest';
import { applyResizeDelta, clampSize, clearPanelSize, designNotesBounds, drawersBounds, firmwarePinsColPx, hasUsableRange, inspectorBounds, labCircuitSidebarBounds, labEventsBounds, labFirmwareBenchBounds, labIoBounds, labNewSimulationBounds, PANEL_SIZES_STORAGE_KEY, readPanelSize, readPanelSizes, writePanelSize } from './panelSizes';
import { labBenchEventsBounds, labBoardHeightBounds, labPlacesHeightBounds, labResultListBounds, notesComposerBounds, labFirmwareRunsBounds, labRunColumnsBounds, labScopeHeightBounds, labEventsStackBounds, readTokenPx } from './panelSizes';

afterEach(() => vi.unstubAllGlobals());

describe('panel sizing', () => {
  it('reserves canvas and drawer space without a rail', () => {
    const params = { workspaceWidth: 1000, viewportWidth: 1024, isCanvas: true, drawersOpen: false, drawerWidth: 274 };
    expect(inspectorBounds(params).max).toBe(560);
    expect(inspectorBounds({ ...params, workspaceWidth: 800 }).max).toBe(413);
    expect(inspectorBounds({ ...params, drawersOpen: true }).max).toBe(330);
    expect(drawersBounds({ mainViewWidth: 700, viewportWidth: 1024 }).max).toBe(331);
  });

  it('clamps the firmware pins column to its CSS bounds', () => {
    expect(firmwarePinsColPx(1000)).toBe(460);
    expect(firmwarePinsColPx(1360)).toBe(460);
    expect(firmwarePinsColPx(1422)).toBe(492);
    expect(firmwarePinsColPx(1902)).toBe(756);
    expect(firmwarePinsColPx(2200)).toBe(760);
  });

  it('bounds firmware I/O beside the pins column at ultrawide widths', () => {
    expect(labIoBounds({ containerWidth: 1359, hasPinsCol: true }).active).toBe(false);
    for (const [containerWidth, spanPx, maxPx] of [[1360, 882, 522], [1422, 912, 552], [1902, 1128, 560]]) {
      const min = 334 / spanPx * 100;
      const max = maxPx / spanPx * 100;
      expect(labIoBounds({ containerWidth, hasPinsCol: true })).toEqual({
        active: true, min, max, defaultValue: clampSize(clampSize(containerWidth * 0.24, 334, 460) / spanPx * 100, min, max), spanPx,
      });
    }
  });

  it.each([[720, 334], [1200, 500], [1359, 500], [1360, 334], [1422, 341.28], [1902, 456.48]])(
    'matches the CSS I/O default at %i pixels', (containerWidth, defaultPx) => {
      const hasPinsCol = containerWidth >= 1360;
      const bounds = labIoBounds({ containerWidth, hasPinsCol });
      expect(bounds.defaultValue).toBeCloseTo(defaultPx / bounds.spanPx * 100, 8);
    },
  );

  it('bounds the notes composer against its toolbar and list', () => {
    const params = { viewportWidth: 720, toolbarHeight: 40, panelHeight: 462 };
    expect(notesComposerBounds(params)).toEqual({ active: true, min: 160, max: 224, defaultValue: 224, spanPx: 462 });
    expect(notesComposerBounds({ ...params, panelHeight: 461 }).active).toBe(false);
    expect(notesComposerBounds({ ...params, panelHeight: 0 })).toMatchObject({ active: false, max: 160, defaultValue: 160 });
    expect(notesComposerBounds({ ...params, viewportWidth: 719 }).active).toBe(false);
    expect(notesComposerBounds({ ...params, panelHeight: 600 }).defaultValue).toBe(240);
  });

  it('bounds firmware runs at the usable range and width thresholds', () => {
    const params = { containerWidth: 960, budgetHeight: 473 };
    expect(labFirmwareRunsBounds(params)).toEqual({ active: true, min: 160, max: 224, defaultValue: 224, spanPx: 473 });
    expect(labFirmwareRunsBounds({ ...params, budgetHeight: 472 }).active).toBe(false);
    expect(labFirmwareRunsBounds({ ...params, budgetHeight: 0 })).toMatchObject({ active: false, max: 160, defaultValue: 160 });
    expect(labFirmwareRunsBounds({ ...params, containerWidth: 959 }).active).toBe(false);
  });

  it('bounds run columns using viewport height', () => {
    const params = { containerWidth: 720, viewportWidth: 720, viewportHeight: 1000 };
    expect(labRunColumnsBounds(params)).toEqual({ active: true, min: 220, max: 750, defaultValue: 380, spanPx: 1000 });
    expect(labRunColumnsBounds({ ...params, viewportHeight: 100 }).max).toBe(480);
    expect(labRunColumnsBounds({ ...params, viewportHeight: 2000 }).max).toBe(760);
    expect(labRunColumnsBounds({ ...params, naturalHeight: 900.4 })).toEqual({ active: true, min: 220, max: 900, defaultValue: 380, spanPx: 1000 });
    expect(labRunColumnsBounds({ ...params, viewportWidth: 719, naturalHeight: 900 }).active).toBe(false);
    expect(labRunColumnsBounds({ ...params, viewportWidth: 719 }).active).toBe(false);
    expect(labRunColumnsBounds({ ...params, viewportHeight: 0 }).active).toBe(false);
    expect(labRunColumnsBounds({ ...params, containerWidth: 0 }).active).toBe(false);
  });

  it('bounds scope height using viewport height and container width', () => {
    const params = { viewportWidth: 720, containerWidth: 880, viewportHeight: 1000 };
    expect(labScopeHeightBounds(params)).toEqual({ active: true, min: 240, max: 780, defaultValue: 480, spanPx: 1000 });
    expect(labScopeHeightBounds({ ...params, viewportHeight: 100 }).max).toBe(520);
    expect(labScopeHeightBounds({ ...params, viewportHeight: 2000 }).max).toBe(820);
    expect(labScopeHeightBounds({ ...params, viewportWidth: 719 }).active).toBe(false);
    expect(labScopeHeightBounds({ ...params, containerWidth: 879 }).active).toBe(true);
    expect(labScopeHeightBounds({ ...params, containerWidth: 500 }).active).toBe(true);
    expect(labScopeHeightBounds({ ...params, containerWidth: 0 }).active).toBe(false);
    expect(labScopeHeightBounds({ ...params, viewportHeight: 0 }).active).toBe(false);
  });

  it('bounds stacked events only at the intermediate layout width', () => {
    const params = { viewportWidth: 720, containerWidth: 879 };
    expect(labEventsStackBounds(params)).toEqual({ active: true, min: 140, max: 480, defaultValue: 220, spanPx: 480 });
    expect(labEventsStackBounds({ ...params, viewportWidth: 719 }).active).toBe(false);
    expect(labEventsStackBounds({ ...params, containerWidth: 880 }).active).toBe(false);
    expect(labEventsStackBounds({ ...params, containerWidth: 0 }).active).toBe(false);
  });

  it('bounds the board height when stacked', () => {
    const params = { containerWidth: 959, viewportWidth: 720, viewportHeight: 1000 };
    expect(labBoardHeightBounds(params)).toEqual({ active: true, min: 160, max: 700, defaultValue: 280, spanPx: 1000 });
    expect(labBoardHeightBounds({ ...params, viewportHeight: 2000 }).max).toBe(720);
    expect(labBoardHeightBounds({ ...params, viewportWidth: 719 }).active).toBe(false);
    expect(labBoardHeightBounds({ ...params, containerWidth: 0 }).active).toBe(false);
    expect(labBoardHeightBounds({ ...params, viewportHeight: 0 }).active).toBe(false);
    expect(labBoardHeightBounds({ ...params, viewportHeight: 320 })).toMatchObject({ active: true, max: 224, defaultValue: 224 });
    expect(labBoardHeightBounds({ ...params, viewportHeight: 318 }).active).toBe(false);
  });

  it('allows board resizing side by side only in the compact layout', () => {
    const params = { containerWidth: 960, viewportWidth: 1440, viewportHeight: 1000 };
    expect(labBoardHeightBounds(params).active).toBe(false);
    expect(labBoardHeightBounds({ ...params, isCompactSideBySide: false }).active).toBe(false);
    expect(labBoardHeightBounds({ ...params, isCompactSideBySide: true })).toMatchObject({ active: true, min: 160, max: 700 });
  });

  it('bounds the places height only when stacked', () => {
    const params = { containerWidth: 959, viewportWidth: 720, viewportHeight: 1000 };
    expect(labPlacesHeightBounds(params)).toEqual({ active: true, min: 140, max: 800, defaultValue: 380, spanPx: 1000 });
    expect(labPlacesHeightBounds({ ...params, viewportHeight: 100 }).max).toBe(380);
    expect(labPlacesHeightBounds({ ...params, viewportHeight: 2000 }).max).toBe(900);
    expect(labPlacesHeightBounds({ ...params, containerWidth: 960 }).active).toBe(false);
    expect(labPlacesHeightBounds({ ...params, containerWidth: 0 }).active).toBe(false);
    expect(labPlacesHeightBounds({ ...params, viewportWidth: 719 }).active).toBe(false);
    expect(labPlacesHeightBounds({ ...params, viewportHeight: 0 }).active).toBe(false);
  });

  it('bounds bench events at every container width', () => {
    const params = { containerWidth: 879, viewportWidth: 720 };
    expect(labBenchEventsBounds(params)).toEqual({ active: true, min: 140, max: 480, defaultValue: 220, spanPx: 480 });
    expect(labBenchEventsBounds({ ...params, containerWidth: 880 }).active).toBe(true);
    expect(labBenchEventsBounds({ ...params, containerWidth: 0 }).active).toBe(false);
    expect(labBenchEventsBounds({ ...params, viewportWidth: 719 }).active).toBe(false);
  });

  it('bounds the stacked new simulation by its content and the viewport', () => {
    const params = { containerWidth: 959, budgetHeight: 0, summaryHeight: 40, viewportWidth: 720, viewportHeight: 1000, contentHeight: 700 };
    expect(labNewSimulationBounds(params)).toEqual({ active: true, min: 160, max: 700, defaultValue: 580, spanPx: 1000 });
    expect(labNewSimulationBounds({ ...params, contentHeight: 2000 }).max).toBe(810);
    expect(labNewSimulationBounds({ ...params, contentHeight: 224 })).toMatchObject({ active: true, max: 224, defaultValue: 224 });
    expect(labNewSimulationBounds({ ...params, contentHeight: 223 }).active).toBe(false);
    expect(labNewSimulationBounds({ ...params, viewportWidth: 719 }).active).toBe(false);
    expect(labNewSimulationBounds({ ...params, containerWidth: 0 }).active).toBe(false);
  });

  it('keeps the side-by-side new simulation independent of the stacked measurements', () => {
    const params = { containerWidth: 960, budgetHeight: 1000, summaryHeight: 40, viewportWidth: 0, viewportHeight: 0, contentHeight: 0 };
    const expected = { active: true, min: 160, max: 791, defaultValue: 580, spanPx: 1000 };
    expect(labNewSimulationBounds(params)).toEqual(expected);
    expect(labNewSimulationBounds({ ...params, viewportWidth: 1440, viewportHeight: 500, contentHeight: 200 })).toEqual(expected);
  });

  it('bounds the result list only when stacked and long enough', () => {
    const params = { containerWidth: 959, viewportWidth: 720, viewportHeight: 1000, contentHeight: 500 };
    expect(labResultListBounds(params)).toEqual({ active: true, min: 120, max: 500, defaultValue: 280, spanPx: 1000 });
    expect(labResultListBounds({ ...params, contentHeight: 2000 }).max).toBe(640);
    expect(labResultListBounds({ ...params, contentHeight: 2000, viewportHeight: 800 }).max).toBe(560);
    expect(labResultListBounds({ ...params, contentHeight: 184 })).toMatchObject({ active: true, max: 184, defaultValue: 184 });
    expect(labResultListBounds({ ...params, contentHeight: 183 }).active).toBe(false);
    expect(labResultListBounds({ ...params, containerWidth: 960 }).active).toBe(false);
    expect(labResultListBounds({ ...params, containerWidth: 0 }).active).toBe(false);
    expect(labResultListBounds({ ...params, viewportWidth: 719 }).active).toBe(false);
  });

  it('safely reads without browser storage', () => {
    vi.stubGlobal('window', undefined);
    vi.stubGlobal('localStorage', undefined);
    expect(readPanelSizes()).toEqual({});
    expect(readTokenPx('--example', 9)).toBe(9);
  });

  it('clamps and applies deltas within usable ranges', () => {
    expect(clampSize(1, 5, 2)).toBe(5);
    expect(clampSize(NaN, 5, 20)).toBe(5);
    expect(clampSize(Infinity, 5, 20)).toBe(5);
    expect(clampSize(-Infinity, 5, 20)).toBe(5);
    expect(hasUsableRange(0, 63)).toBe(false);
    expect(hasUsableRange(0, 64)).toBe(true);
    expect(applyResizeDelta({ current: 40, deltaPx: 10, min: 0, max: 100, unit: 'percent', spanPx: 200 })).toBe(45);
    expect(applyResizeDelta({ current: 40, deltaPx: 1, min: 0, max: 100, unit: 'percent', spanPx: 2400 })).toBeCloseTo(40.0416667);
  });

  it('resizes the I/O columns from 720 pixels', () => {
    expect(labIoBounds({ containerWidth: 719 }).active).toBe(false);
    expect(labIoBounds({ containerWidth: 720 })).toEqual({ active: true, min: 334 / 711 * 100, max: 401 / 711 * 100, defaultValue: 334 / 711 * 100, spanPx: 711 });
  });

  it('validates stored values and preserves other entries', () => {
    let data = '{"one":10,"bad":-1,"text":"3","nil":null}';
    vi.stubGlobal('localStorage', {
      getItem: () => data,
      setItem: (key: string, value: string) => { expect(key).toBe(PANEL_SIZES_STORAGE_KEY); data = value; },
    });
    expect(readPanelSizes()).toEqual({ one: 10 });
    expect(readPanelSize('one')).toBe(10);
    writePanelSize('two', 20);
    expect(readPanelSizes()).toEqual({ one: 10, two: 20 });
    writePanelSize('bad', NaN);
    clearPanelSize('one');
    expect(readPanelSizes()).toEqual({ two: 20 });
    data = '[]';
    expect(readPanelSizes()).toEqual({});
    data = '{';
    expect(readPanelSizes()).toEqual({});
  });

  it('survives unavailable or throwing storage', () => {
    vi.stubGlobal('localStorage', { getItem: () => { throw Error('disabled'); }, setItem: () => { throw Error('disabled'); } });
    expect(readPanelSizes()).toEqual({});
    expect(() => writePanelSize('x', 1)).not.toThrow();
    expect(() => clearPanelSize('x')).not.toThrow();
  });

  it('handles inverted and zero-span deltas', () => {
    expect(applyResizeDelta({ current: 100, deltaPx: 10, min: 0, max: 200, unit: 'pixels', spanPx: 200, invert: true })).toBe(90);
    expect(applyResizeDelta({ current: 110, deltaPx: 10, min: 0, max: 100, unit: 'percent', spanPx: 0 })).toBe(100);
  });

  it('resizes the inspector from 720 pixels outside the canvas', () => {
    const params = { viewportWidth: 720, workspaceWidth: 811, isCanvas: false, drawersOpen: false, drawerWidth: 274 };
    expect(inspectorBounds(params)).toMatchObject({ active: true, min: 240, max: 304, defaultValue: 275 });
    expect(inspectorBounds({ ...params, viewportWidth: 1023 }).active).toBe(true);
    expect(inspectorBounds({ ...params, workspaceWidth: 810 }).active).toBe(false);
    expect(inspectorBounds({ ...params, viewportWidth: 719 }).active).toBe(false);
    expect(inspectorBounds({ ...params, viewportWidth: 1023, workspaceWidth: 1600, isCanvas: true }).active).toBe(false);
    expect(inspectorBounds({ ...params, viewportWidth: 1024, workspaceWidth: 1600, isCanvas: true }).active).toBe(true);
  });

  it('enforces responsive thresholds and actual usable range', () => {
    const inspector = (viewportWidth: number, workspaceWidth: number) => inspectorBounds({ viewportWidth, workspaceWidth, isCanvas: false, drawersOpen: false, drawerWidth: 274 });
    const drawers = (viewportWidth: number, mainViewWidth: number) => drawersBounds({ viewportWidth, mainViewWidth });
    const notes = (viewportWidth: number, panelHeight: number) => designNotesBounds({ viewportWidth, panelHeight, keptHeights: [40], notesSummaryHeight: 40 });
    const simulation = (containerWidth: number, budgetHeight: number) => labNewSimulationBounds({ containerWidth, budgetHeight, summaryHeight: 40, viewportWidth: 0, viewportHeight: 0, contentHeight: 0 });
    for (const bounds of [inspector(719, 1600), drawers(1023, 1200), notes(719, 1000), simulation(959, 1000), labFirmwareBenchBounds({ containerWidth: 959 }), labCircuitSidebarBounds({ containerWidth: 959 }), labEventsBounds({ containerWidth: 879 })]) expect(bounds.active).toBe(false);
    for (const bounds of [inspector(720, 1600), drawers(1024, 1200), notes(720, 1000), simulation(960, 1000), labFirmwareBenchBounds({ containerWidth: 960 }), labCircuitSidebarBounds({ containerWidth: 960 }), labEventsBounds({ containerWidth: 880 }), labIoBounds({ containerWidth: 720 })]) expect(bounds.active).toBe(true);
    for (const bounds of [inspector(1024, 700), drawers(1024, 650), notes(720, 400), simulation(960, 300), labIoBounds({ containerWidth: 500 })]) {
      expect(bounds.active).toBe(false);
      expect(bounds.max).toBeGreaterThanOrEqual(bounds.min);
    }
  });

  it('checks the 63-to-64 pixel boundary for each adjustable pixel range', () => {
    for (const [narrow, exact] of [
      [inspectorBounds({ workspaceWidth: 810, viewportWidth: 1024, isCanvas: false, drawersOpen: false, drawerWidth: 274 }), inspectorBounds({ workspaceWidth: 811, viewportWidth: 1024, isCanvas: false, drawersOpen: false, drawerWidth: 274 })],
      [drawersBounds({ mainViewWidth: 652, viewportWidth: 1024 }), drawersBounds({ mainViewWidth: 653, viewportWidth: 1024 })],
      [designNotesBounds({ panelHeight: 503, keptHeights: [40], notesSummaryHeight: 0, viewportWidth: 720 }), designNotesBounds({ panelHeight: 504, keptHeights: [40], notesSummaryHeight: 0, viewportWidth: 720 })],
      [labNewSimulationBounds({ containerWidth: 960, budgetHeight: 432, summaryHeight: 40, viewportWidth: 0, viewportHeight: 0, contentHeight: 0 }), labNewSimulationBounds({ containerWidth: 960, budgetHeight: 433, summaryHeight: 40, viewportWidth: 0, viewportHeight: 0, contentHeight: 0 })],
    ]) {
      expect(narrow.active).toBe(false);
      expect(exact.active).toBe(true);
      expect(exact.max - exact.min).toBe(64);
    }
  });

  it('leaves room for every panel that keeps its height, each with its gutter', () => {
    const base = { viewportWidth: 720, panelHeight: 1000, notesSummaryHeight: 40 };
    expect(designNotesBounds({ ...base, keptHeights: [40] }).max).toBe(640);
    expect(designNotesBounds({ ...base, keptHeights: [40, 36, 120] }).max).toBe(466);
    expect(designNotesBounds({ ...base, keptHeights: [] }).max).toBe(689);
  });

  it('covers wide and breakpoint states for fixed-minimum range calculators', () => {
    expect(labFirmwareBenchBounds({ containerWidth: 960 }).active).toBe(true);
    expect(labFirmwareBenchBounds({ containerWidth: 1800 }).active).toBe(true);
    expect(labCircuitSidebarBounds({ containerWidth: 960 }).active).toBe(true);
    expect(labCircuitSidebarBounds({ containerWidth: 1800 }).active).toBe(true);
    expect(labEventsBounds({ containerWidth: 880 }).active).toBe(true);
    expect(labEventsBounds({ containerWidth: 1800 }).active).toBe(true);
    expect(labIoBounds({ containerWidth: 719 }).active).toBe(false);
    expect(labIoBounds({ containerWidth: 2000 }).active).toBe(true);
    expect(notesComposerBounds({ viewportWidth: 720, panelHeight: 1000, toolbarHeight: 40 }).active).toBe(true);
    expect(labFirmwareRunsBounds({ containerWidth: 1600, budgetHeight: 1000 }).active).toBe(true);
  });
});
