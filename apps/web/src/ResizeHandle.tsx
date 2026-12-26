import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import { useFocusHeir } from './useFocusHeir';

export interface ResizeHandleProps {
  id: string;
  direction: 'horizontal' | 'vertical';
  ariaLabel: string;
  value: number;
  defaultValue: number;
  min: number;
  max: number;
  valueUnit: 'pixels' | 'percent';
  onResize: (deltaPx: number) => void;
  onResizeTo: (value: number) => void;
  onResizeEnd?: () => void;
  onResizeCancel?: () => void;
  onResizeReset?: () => void;
  controls?: string;
  flexGutter?: boolean;
  stickyGrip?: boolean;
  /** A selector: what gets the focus when the handle goes while it has it. */
  heir?: string;
}

const STEP_PX = 8;
const SHIFT_STEP_PX = 32;

export function ResizeHandle({ id, direction, ariaLabel, value, defaultValue, min, max, valueUnit, onResize, onResizeTo, onResizeEnd, onResizeCancel, onResizeReset, controls, flexGutter, stickyGrip, heir }: ResizeHandleProps) {
  const handleRef = useRef<HTMLDivElement>(null);
  useFocusHeir(handleRef, heir);
  const startPos = useRef(0);
  const dragStartValueRef = useRef(value);
  const activePointerIdRef = useRef<number | null>(null);
  const isDragging = useRef(false);
  const didMoveRef = useRef(false);
  const [dragging, setDragging] = useState(false);
  const pendingDelta = useRef(0);
  const resizeFrame = useRef<number | null>(null);
  const onResizeRef = useRef(onResize);
  const onResizeToRef = useRef(onResizeTo);
  const onResizeCancelRef = useRef(onResizeCancel);
  onResizeRef.current = onResize;
  onResizeToRef.current = onResizeTo;
  onResizeCancelRef.current = onResizeCancel;

  const flushPendingResize = useCallback(() => {
    if (resizeFrame.current !== null) window.cancelAnimationFrame(resizeFrame.current);
    resizeFrame.current = null;
    const delta = pendingDelta.current;
    pendingDelta.current = 0;
    if (delta !== 0) {
      didMoveRef.current = true;
      onResizeRef.current(delta);
    }
  }, []);

  const cancelPendingResize = useCallback(() => {
    if (resizeFrame.current !== null) window.cancelAnimationFrame(resizeFrame.current);
    resizeFrame.current = null;
    pendingDelta.current = 0;
  }, []);

  const releaseCapture = useCallback(() => {
    const pointerId = activePointerIdRef.current;
    activePointerIdRef.current = null;
    try {
      if (pointerId !== null && handleRef.current?.hasPointerCapture(pointerId)) handleRef.current.releasePointerCapture(pointerId);
    } catch {
      // Capture can already be lost.
    }
  }, []);

  const clearDrag = useCallback(() => {
    isDragging.current = false;
    releaseCapture();
    document.body.style.cursor = '';
    document.body.style.userSelect = '';
    setDragging(false);
  }, [releaseCapture]);

  const cancelDrag = useCallback((unmounting = false) => {
    if (!isDragging.current) return;
    cancelPendingResize();
    isDragging.current = false;
    didMoveRef.current = false;
    releaseCapture();
    document.body.style.cursor = '';
    document.body.style.userSelect = '';
    if (!unmounting) setDragging(false);
    if (onResizeCancelRef.current) onResizeCancelRef.current();
    else onResizeToRef.current(dragStartValueRef.current);
  }, [cancelPendingResize, releaseCapture]);

  useEffect(() => {
    const onWindowKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape' || !isDragging.current) return;
      event.preventDefault();
      event.stopPropagation();
      cancelDrag();
    };
    window.addEventListener('keydown', onWindowKeyDown, true);
    return () => {
      window.removeEventListener('keydown', onWindowKeyDown, true);
      if (isDragging.current) cancelDrag(true);
      else cancelPendingResize();
    };
  }, [cancelDrag, cancelPendingResize]);

  const handlePointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (isDragging.current) return;
    event.preventDefault();
    event.stopPropagation();
    event.currentTarget.setPointerCapture(event.pointerId);
    activePointerIdRef.current = event.pointerId;
    didMoveRef.current = false;
    dragStartValueRef.current = value;
    startPos.current = direction === 'horizontal' ? event.clientX : event.clientY;
    document.body.style.cursor = direction === 'horizontal' ? 'col-resize' : 'row-resize';
    document.body.style.userSelect = 'none';
    isDragging.current = true;
    setDragging(true);
  };

  const handlePointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (!isDragging.current || activePointerIdRef.current !== event.pointerId || !event.currentTarget.hasPointerCapture(event.pointerId)) return;
    event.preventDefault();
    const position = direction === 'horizontal' ? event.clientX : event.clientY;
    pendingDelta.current += position - startPos.current;
    startPos.current = position;
    if (resizeFrame.current === null) resizeFrame.current = window.requestAnimationFrame(flushPendingResize);
  };

  const finishPointerDrag = (event: PointerEvent<HTMLDivElement>) => {
    if (!isDragging.current || activePointerIdRef.current !== event.pointerId) return;
    flushPendingResize();
    clearDrag();
    if (didMoveRef.current) onResizeEnd?.();
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (isDragging.current) return;
    const step = event.shiftKey ? SHIFT_STEP_PX : STEP_PX;
    if ((direction === 'horizontal' && event.key === 'ArrowLeft') || (direction === 'vertical' && event.key === 'ArrowUp')) onResize(-step);
    else if ((direction === 'horizontal' && event.key === 'ArrowRight') || (direction === 'vertical' && event.key === 'ArrowDown')) onResize(step);
    else if (event.key === 'Home') onResizeTo(min);
    else if (event.key === 'End') onResizeTo(max);
    else return;
    setDragging(true);
    event.preventDefault();
    event.stopPropagation();
    event.nativeEvent.stopPropagation();
    onResizeEnd?.();
  };

  const clearKeyboardDrag = () => {
    if (!isDragging.current) setDragging(false);
  };
  const roundedValue = Math.round(value);
  const cls = `resize-handle resize-handle-${direction}`;
  return (
    <div id={id} ref={handleRef} className={cls} role="separator" aria-label={ariaLabel} aria-controls={controls}
      aria-orientation={direction === 'horizontal' ? 'vertical' : 'horizontal'}
      aria-valuemin={Math.round(min)} aria-valuemax={Math.round(max)} aria-valuenow={roundedValue}
      aria-valuetext={valueUnit === 'percent' ? `${roundedValue}%` : `${roundedValue} pixels`} tabIndex={0}
      data-value-unit={valueUnit} data-flex-gutter={flexGutter || undefined} data-sticky-grip={stickyGrip || undefined}
      data-dragging={dragging || undefined} onPointerDown={handlePointerDown} onPointerMove={handlePointerMove}
      onPointerUp={finishPointerDrag} onPointerCancel={event => { if (activePointerIdRef.current === event.pointerId) cancelDrag(); }}
      onLostPointerCapture={event => { if (isDragging.current && activePointerIdRef.current === event.pointerId) cancelDrag(); }} onKeyDown={handleKeyDown}
      onKeyUp={clearKeyboardDrag} onBlur={clearKeyboardDrag}
      onDoubleClick={() => { if (onResizeReset) onResizeReset(); else { onResizeTo(defaultValue); onResizeEnd?.(); } }}>
      <span className="resize-handle-grip" aria-hidden="true">
        <span className="resize-handle-grip-dot" /><span className="resize-handle-grip-dot" /><span className="resize-handle-grip-dot" />
      </span>
    </div>
  );
}
