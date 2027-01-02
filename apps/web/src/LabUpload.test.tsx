import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { LabUpload } from './LabUpload.tsx'
import { FakeNode, installTestPage } from './reactTestPage'
import type { FirmwareUploadFormatProfile } from './firmwareLive'

const props = { mcuRef: 'U1', target: 'esp32', flashBytes: 4194304, busy: false, error: '', onUpload: () => {}, onCancel: () => {} }
const stm32: FirmwareUploadFormatProfile = { mode: 'single', family: 'STM32F4', roles: ['elf', 'raw'], accept: '.elf,.bin,application/octet-stream', max_flash_bytes: 524288, max_transfer_bytes: 4194304, flash_base: 0x08000000, sram_base: 0x20000000, sram_bytes: 131072 }

describe('LabUpload', () => {
  it('uses the single-file picker for an STM32 profile', () => {
    const html = renderToStaticMarkup(<LabUpload {...props} target="stm32f411ceu6" flashBytes={524288} uploadProfile={stm32} />)
    expect(html).toContain('>Choose file</button>')
    expect(html).not.toContain(' multiple=')
    expect(html).toContain('.elf,.bin,application/octet-stream')
  })
  it('validates, announces, and submits a single raw image', async () => {
    const page = installTestPage()
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    const root = createRoot(page.place as unknown as HTMLElement)
    const nodes = () => page.place.all().filter(node => node.nodeType === 1)
    const get = (tag: string) => nodes().find(node => node.nodeName === tag)!
    const uploaded = vi.fn()
    const bytes = new Uint8Array(16)
    const view = new DataView(bytes.buffer)
    view.setUint32(0, 0x20001000, true)
    view.setUint32(4, 0x08000009, true)
    const valid = new File([bytes], 'firmware.bin')
    const invalid = new File([new Uint8Array(16)], 'invalid.bin')
    const choose = async (file: File) => act(async () => get('INPUT').handlers.onChange({ target: { files: [file], value: file.name } }))
    try {
      await act(async () => root.render(<LabUpload {...props} target="stm32f411ceu6" flashBytes={524288} uploadProfile={stm32} onUpload={uploaded} />))
      await choose(invalid)
      const button = nodes().find(node => node.nodeName === 'BUTTON' && node.text === 'Choose file')!
      const id = button.getAttribute('aria-describedby')
      const description = nodes().find(node => node.getAttribute('id') === id)
      expect(description?.text).toBeTruthy()
      expect(nodes().find(node => node.getAttribute('role') === 'status')?.text).toBe(description?.text)
      expect(nodes().filter(node => node.getAttribute('role') === 'alert')).toHaveLength(0)
      expect(nodes().some(node => node.nodeName === 'SELECT')).toBe(false)
      expect(nodes().find(node => node.getAttribute('data-upload-role') === 'raw')?.text).toContain('Raw flash image')
      await choose(valid)
      expect(button.getAttribute('aria-describedby')).toBeFalsy()
      await act(async () => get('FORM').handlers.onSubmit({ preventDefault() {} }))
      expect(uploaded).toHaveBeenCalledWith({ flash: bytes })
      const elf = new Uint8Array(128)
      const elfView = new DataView(elf.buffer)
      elf.set([0x7f, 0x45, 0x4c, 0x46, 1, 1, 1])
      elfView.setUint16(16, 2, true); elfView.setUint16(18, 40, true); elfView.setUint32(20, 1, true)
      elfView.setUint32(28, 52, true); elfView.setUint16(42, 32, true); elfView.setUint16(44, 1, true)
      elfView.setUint32(52, 1, true); elfView.setUint32(56, 96, true)
      elfView.setUint32(60, 0x08000000, true); elfView.setUint32(64, 0x08000000, true)
      elfView.setUint32(68, 16, true); elfView.setUint32(72, 16, true)
      elf.set(bytes, 96)
      await choose(new File([elf], 'firmware.elf'))
      expect(nodes().find(node => node.getAttribute('data-upload-role') === 'elf')?.text).toContain('ELF file')
      expect(nodes().find(node => node.getAttribute('data-upload-file') === 'firmware.elf')?.getAttribute('data-upload-role')).toBe('elf')
      await act(async () => get('FORM').handlers.onSubmit({ preventDefault() {} }))
      expect(uploaded).toHaveBeenCalledWith({ flash: elf })
      await act(async () => get('FORM').handlers.onDrop({ preventDefault() {}, dataTransfer: { files: [valid, valid] } }))
      const alerts = nodes().filter(node => node.getAttribute('role') === 'alert')
      expect(alerts).toHaveLength(1)
      expect(alerts[0].text).toBe('Upload one firmware file, not 2. Choose it again.')
      expect(nodes().filter(node => node.getAttribute('data-upload-file') !== null)).toHaveLength(0)
      expect(nodes().find(node => node.getAttribute('role') === 'status')?.text).toBe('')
      expect(nodes().find(node => node.nodeName === 'BUTTON' && node.text === 'Upload')?.hasAttribute('disabled')).toBe(true)
      expect(nodes().some(node => node.nodeName === 'SELECT')).toBe(false)
      expect(button.getAttribute('aria-describedby')).toBeFalsy()
    } finally {
      await act(async () => root.unmount())
      vi.unstubAllGlobals()
    }
  })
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
