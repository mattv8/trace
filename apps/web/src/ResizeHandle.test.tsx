import { renderToStaticMarkup } from 'react-dom/server';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, vi } from 'vitest';
import { ResizeHandle, type ResizeHandleProps } from './ResizeHandle';
import { createTestPage } from './reactTestPage';

const props: ResizeHandleProps = {
  id: 'test-resize', direction: 'horizontal', ariaLabel: 'Resize panel', value: 42.4,
  defaultValue: 50, min: 20.2, max: 80.8, valueUnit: 'pixels', onResize: () => {}, onResizeTo: () => {},
};

describe('ResizeHandle', () => {
  it('renders an accessible horizontal pixel separator', () => {
    const html = renderToStaticMarkup(<ResizeHandle {...props} controls="target-pane" flexGutter stickyGrip />);
    expect(html).toContain('role="separator"');
    expect(html).toContain('aria-controls="target-pane"');
    expect(html).toContain('aria-orientation="vertical"');
    expect(html).toContain('aria-valuemin="20"');
    expect(html).toContain('aria-valuemax="81"');
    expect(html).toContain('aria-valuenow="42"');
    expect(html).toContain('aria-valuetext="42 pixels"');
    expect(html).toContain('tabindex="0"');
    expect(html).toContain('data-flex-gutter="true"');
    expect(html).toContain('data-sticky-grip="true"');
    expect(html).toContain('aria-hidden="true"');
    expect(html.match(/class="resize-handle-grip-dot"/g)).toHaveLength(3);
    expect(html).not.toContain('collapsed');
  });

  it('renders a vertical percentage separator', () => {
    const html = renderToStaticMarkup(<ResizeHandle {...props} direction="vertical" valueUnit="percent" />);
    expect(html).toContain('aria-orientation="horizontal"');
    expect(html).toContain('aria-valuetext="42%"');
  });

  it('resizes with keyboard and pointer input', () => {
    const page = createTestPage();
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const body = { style: { cursor: '', userSelect: '' } };
    Object.assign(page.globals.document, { body });
    Object.assign(page.globals.window, { requestAnimationFrame: () => 1, cancelAnimationFrame: () => {} });
    const onResize = vi.fn(), onResizeTo = vi.fn(), onResizeEnd = vi.fn();
    const root = createRoot(page.place as unknown as Element);
    try {
      act(() => root.render(<ResizeHandle {...props} onResize={onResize} onResizeTo={onResizeTo} onResizeEnd={onResizeEnd} />));
      const handle = page.place.all().find(node => (node.handlers as unknown as { role?: string } | undefined)?.role === 'separator')!;
      const keyboard = { key: 'ArrowRight', shiftKey: false, preventDefault: vi.fn(), stopPropagation: vi.fn(), nativeEvent: { stopPropagation: vi.fn() } };
      act(() => handle.handlers.onKeyDown(keyboard));
      expect(onResize).toHaveBeenCalledWith(8);
      act(() => handle.handlers.onKeyDown({ ...keyboard, key: 'End' }));
      expect(onResizeTo).toHaveBeenCalledWith(props.max);
      const target = { setPointerCapture: vi.fn(), hasPointerCapture: () => true, releasePointerCapture: vi.fn() };
      const pointer = { pointerId: 1, clientX: 10, currentTarget: target, preventDefault: vi.fn(), stopPropagation: vi.fn() };
      act(() => handle.handlers.onPointerDown(pointer));
      act(() => handle.handlers.onPointerMove({ ...pointer, clientX: 25 }));
      act(() => handle.handlers.onPointerUp({ ...pointer, clientX: 25 }));
      expect(onResize).toHaveBeenLastCalledWith(15);
      expect(onResizeEnd).toHaveBeenCalledTimes(3);
      expect(body.style.cursor).toBe('');
    } finally {
      act(() => root.unmount());
      vi.unstubAllGlobals();
    }
  });
});
