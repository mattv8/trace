import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { LabSerial } from './LabSerial.tsx'
import { appendSerial, EMPTY_TAIL } from './serialTail'

it('does not show serial output to viewers', () => {
  const html = renderToStaticMarkup(createElement(LabSerial, { allowed: false, live: false, caption: 'Complete', resolvedTheme: 'light', text: 'secret' }))
  expect(html).toContain('Only owners and editors can read serial output, because firmware can print passwords.')
  expect(html).not.toContain('role="log"')
  expect(html).not.toContain('secret')
  expect(html).toContain('data-serial-mode="viewer"')
})

it('chooses the serial mode from the run state', () => {
  const base = { allowed: true, caption: '', resolvedTheme: 'light' as const, text: '' }
  const modeOf = (props: Partial<Parameters<typeof LabSerial>[0]> & { live: boolean }) =>
    renderToStaticMarkup(createElement(LabSerial, { ...base, ...props }))
  expect(modeOf({ live: false })).toContain('data-serial-mode="compact"')
  expect(modeOf({ live: true })).toContain('data-serial-mode="terminal"')
  expect(modeOf({ live: false, isLoading: true })).toContain('data-serial-mode="terminal"')
  expect(modeOf({ live: false, text: 'printed' })).toContain('data-serial-mode="terminal"')
  const pages = { part: 1, count: 2, wanted: null, hasProblem: false, onPart: () => {} }
  expect(modeOf({ live: false, pages })).toContain('data-serial-mode="terminal"')
  expect(modeOf({ live: false, mode: 'viewer' })).toContain('data-serial-mode="viewer"')
  expect(modeOf({ live: false, mode: 'terminal' })).toContain('data-serial-mode="terminal"')
})

it('renders escaped plain text while the terminal loads', () => {
  const html = renderToStaticMarkup(createElement(LabSerial, { allowed: true, live: false, caption: 'Complete text', note: 'A note', resolvedTheme: 'dark', text: '\x1b[31m<b>x</b>\x1b[0m' }))
  expect(html).toContain('<pre class="lab-serial-fallback mono">&lt;b&gt;x&lt;/b&gt;</pre>')
  expect(html).toContain('role="log" aria-label="Serial output" aria-live="off" tabindex="0"')
  expect(html).toContain('<pre class="sr-only">&lt;b&gt;x&lt;/b&gt;</pre>')
  expect(html).toContain('aria-hidden="true"')
  expect(html).toContain('Complete text')
  expect(html).toContain('A note')
})

it('keeps the terminal mounted and shows one empty note', () => {
  const props = { allowed: true, live: true, caption: '', resolvedTheme: 'light' as const, text: '', linked: true }
  const html = renderToStaticMarkup(createElement(LabSerial, { ...props, note: 'Awaiting output.' }))
  expect(html).toContain('data-linked="true"')
  expect(html).toContain('data-serial-layer')
  expect(html.match(/Awaiting output\./g)).toHaveLength(1)
  expect(renderToStaticMarkup(createElement(LabSerial, props))).toContain('Nothing printed yet.')
  expect(renderToStaticMarkup(createElement(LabSerial, { ...props, isLoading: true }))).not.toContain('Nothing printed yet.')
})

it('does not claim paginated output is empty while a part loads or fails', () => {
  const props = { allowed: true, live: false, caption: '', resolvedTheme: 'light' as const, text: '' }
  const pages = { part: 1, count: 2, wanted: 1, hasProblem: false, onPart: () => {} }
  for (const hasProblem of [false, true]) {
    const html = renderToStaticMarkup(createElement(LabSerial, { ...props, pages: { ...pages, hasProblem } }))
    expect(html).not.toContain('No serial output stored.')
  }
})

it('renders a text that grows, and the parts of a long one', () => {
  const tail = appendSerial(EMPTY_TAIL, 0, new TextEncoder().encode('\x1b[31mready\x1b[0m'))
  expect(renderToStaticMarkup(createElement(LabSerial, { allowed: true, live: true, caption: 'As printed', resolvedTheme: 'light', tail }))).toContain('<pre class="sr-only">ready</pre>')
  const pages = { part: 48, count: 48, wanted: null, hasProblem: false, onPart: () => {} }
  const html = renderToStaticMarkup(createElement(LabSerial, { allowed: true, live: false, caption: 'Not on the time axis', resolvedTheme: 'light', text: 'end', pages }))
  expect(html).toContain('id="firmware-serial-pages"')
  expect(html).toMatch(/<label>Part <input id="firmware-serial-part"[^>]*value="48"[^>]*\/> of 48<\/label>/)
  expect(html).toMatch(/<button[^>]*aria-disabled="true"[^>]*>Later/)
  expect(html).not.toMatch(/<button[^>]*aria-disabled="true"[^>]*>Earlier/)
})

it('keeps the number of the part that is shown while another one loads or fails', () => {
  const props = { allowed: true, live: false, caption: 'Not on the time axis', resolvedTheme: 'light' as const, text: 'second' }
  const pages = { part: 2, count: 3, wanted: 1, hasProblem: false, onPart: () => {} }
  const loading = renderToStaticMarkup(createElement(LabSerial, { ...props, pages }))
  expect(loading).toMatch(/id="firmware-serial-part"[^>]*value="2"/)
  expect(loading).toContain('Loading part 1…')
  const failed = renderToStaticMarkup(createElement(LabSerial, { ...props, pages: { ...pages, hasProblem: true } }))
  expect(failed).toMatch(/id="firmware-serial-part"[^>]*value="2"/)
  expect(failed).toContain('Part 1 could not be loaded.')
})
