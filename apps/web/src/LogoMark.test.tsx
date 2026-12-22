import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { LogoMark } from './LogoMark.tsx'

function maskIds(markup: string): string[] {
  return [...markup.matchAll(/<mask id="([^"]+)"/g)].map(match => match[1])
}

describe('LogoMark', () => {
  it('renders a decorative currentColor svg at the requested size', () => {
    const markup = renderToStaticMarkup(createElement(LogoMark, { size: 24 }))
    expect(markup).toContain('data-logo-mark')
    expect(markup).toContain('width="24"')
    expect(markup).toContain('viewBox="0 0 24 24"')
    expect(markup).toContain('fill="currentColor"')
    expect(markup).toContain('aria-hidden="true"')
    expect(markup).toContain('focusable="false"')
    expect(markup).not.toMatch(/#[0-9a-fA-F]{3,6}\b/)
  })

  it('cuts the via out explicitly so a light currentColor cannot hide it', () => {
    const markup = renderToStaticMarkup(createElement(LogoMark, { size: 24 }))
    expect(markup).toMatch(/<circle[^>]*r="5.4"[^>]*fill="black"/)
  })

  it('gives each instance in one tree its own sanitised mask ids', () => {
    const markup = renderToStaticMarkup(createElement('div', null, createElement(LogoMark, { size: 24 }), createElement(LogoMark, { size: 24 })))
    const ids = maskIds(markup)
    expect(ids).toHaveLength(4)
    expect(new Set(ids).size).toBe(4)
    for (const id of ids) {
      expect(id).toMatch(/^[a-zA-Z0-9_-]+$/)
      expect(markup).toContain(`url(#${id})`)
    }
  })
})
