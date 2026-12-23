import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { InfoTip, InfoTipButton, InfoTipNote } from './InfoTip'

describe('InfoTip', () => {
  it('connects the labelled button to its popover and renders its children', () => {
    const html = renderToStaticMarkup(<InfoTip id="example-info" label="About this example"><p>Example details</p></InfoTip>)
    const button = html.match(/<button\b[^>]*>/i)?.[0] ?? ''
    expect(button).toMatch(/\btype="button"/)
    expect(button).toMatch(/\bpopovertarget="example-info"/i)
    expect(button).toMatch(/\baria-label="About this example"/)
    expect(button).toMatch(/\btitle="About this example"/)
    expect(button).toMatch(/\bdata-info-tip-button\b/)
    const popover = html.match(/<div\b[^>]*>/i)?.[0] ?? ''
    expect(popover).toMatch(/\bid="example-info"/)
    expect(popover).toMatch(/\bpopover="auto"/)
    expect(popover).toMatch(/\brole="note"/)
    expect(popover).toMatch(/\baria-label="About this example"/)
    expect(popover).toMatch(/\bdata-info-tip\b/)
    expect(html).toContain('<p>Example details</p>')
    expect(html).toBe(renderToStaticMarkup(<><InfoTipButton id="example-info" label="About this example" /><InfoTipNote id="example-info" label="About this example"><p>Example details</p></InfoTipNote></>))
  })
})
