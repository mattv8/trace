import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { LogoMark } from './LogoMark.tsx'

function maskIds(markup: string): string[] {
  return [...markup.matchAll(/<mask id="([^"]+)"/g)].map(match => match[1])
}

describe('LogoMark', () => {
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
