import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { ResizeHandle, type ResizeHandleProps } from './ResizeHandle';
// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs';

const tokens = readFileSync(new URL('./styles/tokens.css', import.meta.url), 'utf8') as string;
const primitives = readFileSync(new URL('./styles/primitives.css', import.meta.url), 'utf8') as string;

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

  it('keeps sash CSS within its accessibility contracts', () => {
    for (const token of ['--sash-size', '--sash-bar', '--sash-hit-coarse', '--color-sash-hover', '--z-sash', '--sash-dot']) expect(tokens).toContain(`${token}:`);
    for (const token of ['var(--z-sash)', 'var(--sash-dot)', '--resize-gutter']) expect(primitives).toContain(token);
    const rules = primitives.split('\n').filter(line => line.includes('.resize-handle')).join('\n');
    expect(rules).not.toMatch(/var\([^)]*,/);
    expect(rules).not.toMatch(/outline:\s*none/);
    expect(primitives).not.toMatch(/scrollbar-(?:width|color|gutter)|::-webkit-scrollbar/);
    const coarse = primitives.match(/@media \(pointer: coarse\) \{\s*\.resize-handle::before[\s\S]*?\n  \}/)?.[0] ?? '';
    expect(coarse).toContain('.resize-handle::before');
    expect(coarse).toContain(".resize-handle:focus-visible:where(:not(:hover):not([data-dragging='true']))::after { opacity: 0.55; }");
    expect(primitives.replace(coarse, '')).not.toMatch(/\.resize-handle(?:-horizontal|-vertical)?::before/);
    const forcedColors = primitives.match(/@media \(forced-colors: active\) \{[\s\S]*?\n  \}/)?.[0] ?? '';
    expect(forcedColors).toMatch(/\.resize-handle \{ forced-color-adjust: none/);
    expect(forcedColors).toMatch(/\.resize-handle:focus-visible::after \{ background: Highlight; opacity: 1; \}/);
    expect(primitives).toMatch(/@media \(prefers-reduced-motion: reduce\) \{ \.resize-handle::after \{ transition: none;/);
  });
});
