import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { LabSerial } from './LabSerial.tsx'

it('does not show serial output to viewers', () => {
  const html = renderToStaticMarkup(createElement(LabSerial, { allowed: false, live: false, caption: 'Complete', resolvedTheme: 'light', text: 'secret' }))
  expect(html).toContain('Only owners and editors can read serial output, because firmware can print passwords.')
  expect(html).not.toContain('role="log"')
  expect(html).not.toContain('secret')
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
