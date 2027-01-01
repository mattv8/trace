import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { LabUpload } from './LabUpload.tsx'
import { FakeNode, installTestPage } from './reactTestPage'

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

  it('announces invalid rows once and clears the description when the user replaces the file', async () => {
    const page = installTestPage()
    Object.defineProperty(FakeNode.prototype, 'options', { value: [], configurable: true })
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    const root = createRoot(page.place as unknown as HTMLElement)
    const nodes = () => page.place.all().filter(node => node.nodeType === 1)
    const get = (tag: string) => nodes().find(node => node.nodeName === tag)!
    const replacement = (chip: number) => {
      const bytes = new Uint8Array(4194304)
      bytes.set([0xe9, 3])
      bytes[12] = chip
      bytes.set([0xaa, 0x50], 0x8000)
      return new File([bytes], 'flash.bin')
    }
    const choose = async (file: File) => {
      await act(async () => get('INPUT').handlers.onChange({ target: { files: [file], value: file.name } }))
    }
    const uploaded = vi.fn()
    try {
      await act(async () => root.render(<LabUpload {...props} target="esp32-c6-mini-1-n4" onUpload={uploaded} />))
      const live = nodes().find(node => node.getAttribute('role') === 'status')
      await choose(replacement(0))
      const select = get('SELECT')
      expect(select.getAttribute('aria-invalid')).toBe('true')
      const descriptionId = select.getAttribute('aria-describedby')
      expect(descriptionId).toBeTruthy()
      const description = nodes().find(node => node.getAttribute('id') === descriptionId)
      expect(description?.text).toContain('different chip')
      expect(live?.getAttribute('role')).toBe('status')
      expect(live?.text).toBe(description?.text)
      const announcements = nodes().filter(node => {
        const role = node.getAttribute('role')
        return role === 'status' || role === 'alert'
      })
      expect(announcements).toEqual([live])
      expect(get('INPUT').hasAttribute('hidden')).toBe(true)
      const submit = () => act(async () => get('FORM').handlers.onSubmit({ preventDefault() {} }))
      await submit()
      expect(uploaded).not.toHaveBeenCalled()

      await choose(replacement(13))
      expect(get('SELECT').hasAttribute('aria-invalid')).toBe(false)
      expect(get('SELECT').hasAttribute('aria-describedby')).toBe(false)
      expect(live?.text).toBe('')
      await submit()
      expect(uploaded).toHaveBeenCalledOnce()
    } finally {
      await act(async () => root.unmount())
      Reflect.deleteProperty(FakeNode.prototype, 'options')
      vi.unstubAllGlobals()
    }
  })
})
