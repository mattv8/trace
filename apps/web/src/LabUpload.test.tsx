import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { LabUpload } from './LabUpload.tsx'

const props = { mcuRef: 'U1', target: 'esp32', flashBytes: 4194304, busy: false, error: '', onUpload: () => {}, onCancel: () => {} }

describe('LabUpload', () => {
  it('shows an initially disabled upload without an alert', () => {
    const html = renderToStaticMarkup(<LabUpload {...props} />)
    expect(html).toContain('Choose files')
    expect(html).toContain('one full flash image of 4 MiB')
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Upload<\/button>/)
    expect(html).not.toContain('role="alert"')
  })
  it('shows the busy state', () => {
    expect(renderToStaticMarkup(<LabUpload {...props} busy />)).toContain('Uploading…')
  })
  it('renders the supplied error as an alert', () => {
    expect(renderToStaticMarkup(<LabUpload {...props} error="Too many uploads. Wait a moment and try again." />))
      .toContain('<p role="alert">Too many uploads. Wait a moment and try again.</p>')
  })
})
