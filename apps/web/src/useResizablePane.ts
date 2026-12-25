import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { applyResizeDelta, clampSize, clearPanelSize, readPanelSize, writePanelSize, type ResizeUnit, type SplitBounds } from './panelSizes';

export interface UseResizablePaneOptions {
  id: string;
  unit: ResizeUnit;
  invert?: boolean;
  enabled: boolean;
  containerRef: RefObject<HTMLElement | null>;
  observeRef?: RefObject<HTMLElement | null>;
  measureKey?: string | number | boolean;
  measureBounds: () => SplitBounds;
  measureCurrent?: () => number;
}

export interface ResizablePaneState {
  active: boolean;
  hasCustomSize: boolean;
  value: number;
  min: number;
  max: number;
  defaultValue: number;
  onResize: (deltaPx: number) => void;
  onResizeTo: (target: number) => void;
  onResizeEnd: () => void;
  onResizeCancel: () => void;
  onResizeReset: () => void;
}

const EMPTY_BOUNDS: SplitBounds = { active: false, defaultValue: 0, min: 0, max: 0, spanPx: 0 };
const useIsomorphicLayoutEffect = typeof window === 'undefined' ? useEffect : useLayoutEffect;

function sameBounds(a: SplitBounds, b: SplitBounds): boolean {
  return a.active === b.active && a.defaultValue === b.defaultValue && a.min === b.min && a.max === b.max && a.spanPx === b.spanPx;
}

export function useResizablePane({ id, unit, invert, enabled, containerRef, observeRef, measureKey, measureBounds, measureCurrent }: UseResizablePaneOptions): ResizablePaneState {
  const [saved, setSaved] = useState<number | null>(() => readPanelSize(id) ?? null);
  const [draft, setDraft] = useState<number | null>(null);
  const [resetTick, setResetTick] = useState(0);
  const [bounds, setBounds] = useState<SplitBounds>(EMPTY_BOUNDS);
  const [measuredCurrent, setMeasuredCurrent] = useState<number | null>(null);
  const hasDraftRef = useRef(false);
  const hasExplicitSizeRef = useRef(draft !== null || saved !== null);
  hasExplicitSizeRef.current = draft !== null || saved !== null;
  const measureBoundsRef = useRef(measureBounds);
  const measureCurrentRef = useRef(measureCurrent);
  measureBoundsRef.current = measureBounds;
  measureCurrentRef.current = measureCurrent;
  const value = clampSize(draft ?? saved ?? measuredCurrent ?? bounds.defaultValue, bounds.min, bounds.max);
  const liveRef = useRef({ value, bounds });
  liveRef.current = { value, bounds };

  useIsomorphicLayoutEffect(() => {
    hasDraftRef.current = false;
    setSaved(readPanelSize(id) ?? null);
    setDraft(null);
  }, [id]);

  useIsomorphicLayoutEffect(() => {
    if (typeof window === 'undefined') return;
    const measure = () => {
      const next = enabled ? measureBoundsRef.current() : EMPTY_BOUNDS;
      if (enabled) {
        const current = measureCurrentRef.current?.() ?? 0;
        setMeasuredCurrent(current > 0 ? current : null);
      }
      setBounds(previous => sameBounds(previous, next) ? previous : next);
    };
    measure();
    window.addEventListener('resize', measure);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    for (const ref of [containerRef, observeRef]) {
      if (ref?.current) observer?.observe(ref.current);
    }
    return () => {
      window.removeEventListener('resize', measure);
      observer?.disconnect();
    };
  }, [enabled, containerRef, observeRef, measureKey, resetTick]);

  const onResizeTo = useCallback((target: number) => {
    const { bounds: currentBounds } = liveRef.current;
    const next = clampSize(target, currentBounds.min, currentBounds.max);
    liveRef.current.value = next;
    hasDraftRef.current = true;
    hasExplicitSizeRef.current = true;
    setDraft(next);
  }, []);

  const onResize = useCallback((deltaPx: number) => {
    const { value, bounds: currentBounds } = liveRef.current;
    let current = value;
    if (!hasExplicitSizeRef.current) {
      const rawCurrent = measureCurrentRef.current?.() ?? 0;
      const signedDelta = invert ? -deltaPx : deltaPx;
      if (rawCurrent > 0) {
        if ((rawCurrent <= currentBounds.min && signedDelta < 0) || (rawCurrent >= currentBounds.max && signedDelta > 0)) return;
        current = rawCurrent;
      }
    }
    onResizeTo(applyResizeDelta({ current, deltaPx, min: currentBounds.min, max: currentBounds.max, spanPx: currentBounds.spanPx, unit, invert }));
  }, [invert, onResizeTo, unit]);

  const onResizeEnd = useCallback(() => {
    if (!hasDraftRef.current) return;
    hasDraftRef.current = false;
    const next = liveRef.current.value;
    const rounded = unit === 'percent' ? Math.round(next * 100) / 100 : Math.round(next);
    setSaved(rounded);
    setDraft(null);
    writePanelSize(id, rounded);
  }, [id, unit]);

  const onResizeCancel = useCallback(() => {
    liveRef.current.value = clampSize(saved ?? measuredCurrent ?? liveRef.current.bounds.defaultValue, liveRef.current.bounds.min, liveRef.current.bounds.max);
    hasDraftRef.current = false;
    hasExplicitSizeRef.current = saved !== null;
    setDraft(null);
  }, [measuredCurrent, saved]);

  const onResizeReset = useCallback(() => {
    clearPanelSize(id);
    hasDraftRef.current = false;
    hasExplicitSizeRef.current = false;
    setSaved(null);
    setDraft(null);
    setResetTick(tick => tick + 1);
  }, [id]);

  return { active: enabled && bounds.active, hasCustomSize: enabled && bounds.active && (draft !== null || saved !== null), value, min: bounds.min, max: bounds.max, defaultValue: bounds.defaultValue, onResize, onResizeTo, onResizeEnd, onResizeCancel, onResizeReset };
}
