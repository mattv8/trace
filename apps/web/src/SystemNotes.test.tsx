import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { createRoot, type Root } from 'react-dom/client'
import { SystemNotes, SystemNotesView } from './SystemNotes.tsx'
import { createTestPage } from './reactTestPage'
import type { SystemNotesState, SystemNotesStore } from './systemNotes'

const store = { retry: vi.fn(), startOutline: vi.fn(), dismissError: vi.fn() } as unknown as SystemNotesStore
const initial: SystemNotesState = { notes: null, loadFailed: false, draft: null, viewing: null, message: '', focusId: null }
const writer = { kind: 'person' as const, client: null }
const saved = '2026-12-26T12:00:00Z'
const notes = { version: 2, saved, writer, text: '## Parts\n- Diode', versions: [
  { version: 2, saved, writer }, { version: 1, saved, writer },
], guide: { topics: [{ id: 'parts', title: 'Parts', hint: 'Parts on hand' }], setup_prompt: 'Setup prompt', add_parts_prompt: 'Add prompt' } }
const now = new Date(saved)
const render = (state: SystemNotesState, personal = false, isWide = false) => renderToStaticMarkup(<SystemNotesView state={state} store={store} personal={personal} isWide={isWide} now={now} />)

describe('SystemNotesView', () => {
  it('offers retry only after a failed load', () => {
    expect(render(initial)).toContain('id="system-notes-loading"')
    expect(render({ ...initial, loadFailed: true })).toContain('id="system-notes-load-error"')
  })
  it('shows the setup prompt and audience appropriate to the account mode', () => {
    const state = { ...initial, notes: { ...notes, version: 0, text: '', saved: null, writer: null, versions: [] } }
    expect(render(state)).toContain('Anyone who can open Trace here')
    expect(render(state, true)).toContain('Only you and the agents you connect')
    expect(render(state)).toContain('Setup prompt')
    expect(render(state)).not.toContain('id="system-notes-versions"')
  })
  it('shows version history and the saved text when reading', () => {
    const html = render({ ...initial, notes })
    expect(html).toContain('id="system-notes-edit"')
    expect(html).toContain('Diode')
    expect(html).toContain('Current')
    expect(html).toContain('id="system-notes-version-1"')
  })
  it('shows a conflict and prevents history navigation during editing', () => {
    const draft = { base: { version: 1, text: '## Parts\n- Resistor' }, start: '## Parts\n- Resistor', text: 'my edit', status: 'open' as const, error: null }
    const html = render({ ...initial, notes, draft }, true, true)
    expect(html).toContain('id="system-notes-conflict"')
    expect(html).toContain('Removed:')
    expect(html).toContain('Added:')
    expect(html).toContain('Replace with mine')
    expect(html).toContain('aria-disabled="true"')
  })
  it('marks an earlier version as viewing and offers to use different text', () => {
    const viewing = { version: 1, shown: { version: 1, saved, writer, text: '## Parts\n- Resistor' }, status: 'open' as const, error: null }
    const html = render({ ...initial, notes, viewing })
    expect(html).toContain('aria-current="true"')
    expect(html).toContain('viewing version 1 from today')
    expect(html).toContain('id="system-notes-use-version"')
    expect(html).toContain('Resistor')
  })
  it('does not allow dismissing an error when the requested version is unavailable', () => {
    const viewing = { version: 1, shown: null, status: 'open' as const, error: 'This version is no longer kept.' }
    const html = render({ ...initial, notes, viewing })
    expect(html).toContain('This version is no longer kept.')
    expect(html).toContain('Back to current')
    expect(html).not.toContain('Dismiss')
    expect(html).not.toContain('Loading this version')
  })
  it('names version actions with a lower-case personal writer and a timestamp', () => {
    const html = render({ ...initial, notes })
    expect(html).toMatch(/aria-label="View version 1 from today [^"]+ by you"/)
    expect(html).toMatch(/<strong><time dateTime="[^"]+" title="[^"]+">Today [^<]+<\/time><\/strong>/)
    expect(html).toContain('Version 2')
    expect(html).toContain('Version 1')
  })
  it('keeps history available after clearing and omits the guide', () => {
    const html = render({ ...initial, notes: { ...notes, text: '' } })
    expect(html).toContain('id="system-notes-empty"')
    expect(html).toContain('id="system-notes-versions"')
    expect(html).not.toContain('id="system-notes-guide"')
  })
  it('shows only the available viewing actions while loading or saving', () => {
    const loading = { version: 1, shown: null, status: 'open' as const, error: null }
    expect(render({ ...initial, notes, viewing: loading })).toContain('Loading this version…')
    const shown = { version: 1, saved, writer, text: notes.text }
    const same = render({ ...initial, notes, viewing: { ...loading, shown } })
    expect(same).toContain('It has the same text as the current version.')
    expect(same).not.toContain('id="system-notes-use-version"')
    const saving = render({ ...initial, notes, viewing: { ...loading, shown: { ...shown, text: 'other' }, status: 'saving' } })
    expect(saving).toContain('Saving…')
    expect(saving).not.toContain('id="system-notes-edit"')
  })
  it('groups and limits changed lines with readable signs', () => {
    const text = `## New heading\n${Array.from({ length: 14 }, (_, i) => `- Item ${i}`).join('\n')}`
    const draft = { base: { version: 1, text: '' }, start: '', text: 'draft', status: 'open' as const, error: null }
    const html = render({ ...initial, notes: { ...notes, text }, draft })
    expect(html).toContain('data-diff-section="New heading"')
    expect(html).not.toContain('Under New heading')
    expect(html.match(/data-diff-line=/g)).toHaveLength(12)
    expect(html).toContain('and 3 more')
    expect(html).toContain('Added: ')
  })
  it('describes the editor with exactly the present hints and locks it while saving', () => {
    const draft = { base: { version: 2, text: notes.text }, start: notes.text, text: 'x'.repeat(31_000), status: 'saving' as const, error: 'Cannot save' }
    const html = render({ ...initial, notes, draft })
    expect(html).toContain('aria-describedby="system-notes-hint system-notes-length system-notes-form-error"')
    expect(html).toContain('readOnly=""')
    expect(html).toContain('Saving…')
    expect(html).not.toContain('id="system-notes-edit"')
  })
  it('places conflict actions before the draft and ordinary actions after it', () => {
    const draft = { base: { version: 1, text: 'old' }, start: 'old', text: 'mine', status: 'open' as const, error: null }
    const conflict = render({ ...initial, notes, draft })
    expect(conflict).toContain('id="system-notes-form-actions"')
    expect(conflict.indexOf('id="system-notes-form-actions"')).toBeLessThan(conflict.indexOf('id="system-notes-text"'))
    expect(conflict).toContain('A newer version was saved in another window while you were editing.')
    const discarding = render({ ...initial, notes, draft: { ...draft, status: 'discarding' } })
    expect(discarding.indexOf('id="system-notes-discard"')).toBeLessThan(discarding.indexOf('id="system-notes-text"'))
    const ordinary = render({ ...initial, notes, draft: { ...draft, base: { version: 2, text: notes.text } } })
    expect(ordinary.indexOf('id="system-notes-form-actions"')).toBeGreaterThan(ordinary.indexOf('id="system-notes-text"'))
  })
  it('reports the agent writer and omits section labels for lines without headings', () => {
    const draft = { base: { version: 1, text: 'old' }, start: 'old', text: 'mine', status: 'open' as const, error: null }
    const html = render({ ...initial, notes: { ...notes, text: 'new', writer: { kind: 'agent', client: 'OpenCode' } }, draft })
    expect(html).toContain('OpenCode saved a new version while you were editing.')
    expect(html).not.toContain('Under ')
  })
  it('identifies agents by name only when their client is known', () => {
    const versions = [
      { version: 2, saved, writer: { kind: 'agent' as const, client: 'OpenCode' } },
      { version: 1, saved, writer: { kind: 'agent' as const, client: null } },
    ]
    const html = render({ ...initial, notes: { ...notes, versions } })
    expect(html.match(/>Agent<\/span>/g)).toHaveLength(1)
  })
})

describe('System notes interactions', () => {
  const page = createTestPage()
  let root: Root
  const actions = { ...store, save: vi.fn(), close: vi.fn(), view: vi.fn(), backToCurrent: vi.fn(), keepEditing: vi.fn(), discard: vi.fn() } as unknown as SystemNotesStore
  const draft = { base: { version: 2, text: notes.text }, start: notes.text, text: 'changed', status: 'open' as const, error: null }
  const find = (id: string) => page.place.all().find(node => node.handlers?.id === id)!
  const show = async (state: SystemNotesState, isWide = false) => {
    root.render(<SystemNotesView state={state} store={actions} personal={false} isWide={isWide} now={now} />)
    await page.someTasks()
  }
  const key = (key: string, options: { ctrlKey?: boolean; metaKey?: boolean; composing?: boolean; keyCode?: number } = {}) => ({
    key, ctrlKey: !!options.ctrlKey, metaKey: !!options.metaKey,
    nativeEvent: { isComposing: !!options.composing, keyCode: options.keyCode ?? 0 },
    preventDefault: vi.fn(), stopPropagation: vi.fn(),
  })
  beforeEach(() => {
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    vi.clearAllMocks()
    root = createRoot(page.place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await page.someTasks(); vi.unstubAllGlobals() })

  it('handles save shortcuts and Escape without swallowing composition', async () => {
    await show({ ...initial, notes, draft })
    const form = find('system-notes-form')
    for (const options of [{ ctrlKey: true }, { metaKey: true }]) {
      const event = key('Enter', options)
      form.handlers.onKeyDown(event)
      expect(event.preventDefault).toHaveBeenCalledOnce()
    }
    expect(actions.save).toHaveBeenCalledTimes(2)
    form.handlers.onKeyDown(key('Enter', { ctrlKey: true, composing: true }))
    form.handlers.onKeyDown(key('Enter', { metaKey: true, keyCode: 229 }))
    expect(actions.save).toHaveBeenCalledTimes(2)
    const escape = key('Escape')
    form.handlers.onKeyDown(escape)
    expect(escape.stopPropagation).toHaveBeenCalledOnce()
    expect(actions.close).toHaveBeenCalledOnce()
  })
  it('requires explicit conflict submission and blocks version navigation', async () => {
    await show({ ...initial, notes, draft: { ...draft, base: { version: 1, text: 'old' } } })
    find('system-notes-form').handlers.onKeyDown(key('Enter', { ctrlKey: true }))
    expect(actions.save).not.toHaveBeenCalled()
    find('system-notes-version-1').handlers.onClick()
    expect(actions.view).not.toHaveBeenCalled()
    find('system-notes-form').handlers.onSubmit({ preventDefault: vi.fn() })
    expect(actions.save).toHaveBeenCalledOnce()
    page.press('Keep theirs')
    expect(actions.close).toHaveBeenCalledOnce()
  })
  it.each(['Save', 'Cancel'])('moves focus from %s to the field when a conflict appears', async label => {
    const focus = vi.fn()
    Object.assign(page.globals.document, { querySelector: (selector: string) => selector === '#system-notes-text' ? { focus } : null })
    await show({ ...initial, notes, draft })
    const button = page.place.all().find(node => node.nodeName === 'BUTTON' && node.text === label)!
    Object.assign(page.globals.document, { activeElement: button })
    await show({ ...initial, notes, draft: { ...draft, base: { version: 1, text: 'old' } } })
    expect(focus).toHaveBeenCalledWith({ preventScroll: true })
    Object.assign(page.globals.document, { activeElement: null })
  })
  it('asks before discarding and offers both actions', async () => {
    await show({ ...initial, notes, draft: { ...draft, status: 'discarding' } })
    expect(find('system-notes-discard').text).toContain('Discard your changes?')
    page.press('Keep editing')
    page.press('Discard changes')
    expect(actions.keepEditing).toHaveBeenCalledOnce()
    expect(actions.discard).toHaveBeenCalledOnce()
  })
  it('expands and collapses the version list', async () => {
    const versions = Array.from({ length: 7 }, (_, index) => ({ version: 7 - index, saved, writer }))
    await show({ ...initial, notes: { ...notes, version: 7, versions } })
    expect(find('system-notes-version-list').childNodes).toHaveLength(5)
    page.press('Show all 7')
    await page.someTasks()
    expect(find('system-notes-version-list').childNodes).toHaveLength(7)
    page.press('Show fewer')
    await page.someTasks()
    expect(find('system-notes-version-list').childNodes).toHaveLength(5)
  })
  it('tracks the default guide state until a person changes it', async () => {
    const firstDraft = { ...draft, base: { version: 0, text: '' } }
    await show({ ...initial, notes, draft: firstDraft }, true)
    expect(find('system-notes-guide').handlers.open).toBe(true)
    await show({ ...initial, notes }, true)
    expect(find('system-notes-guide').handlers.open).toBe(false)
    const guide = find('system-notes-guide')
    guide.handlers.onToggle({ currentTarget: { open: true } })
    await page.someTasks()
    await show({ ...initial, notes, draft: firstDraft }, true)
    await show({ ...initial, notes }, true)
    expect(find('system-notes-guide').handlers.open).toBe(true)
  })
})

describe('System notes container', () => {
  const page = createTestPage()
  let root: Root
  let poll: () => void
  let visibility: () => void
  const requests = vi.fn(async () => notes)
  const api = { systemNotes: requests, systemNotesVersion: vi.fn(), saveSystemNotes: vi.fn() } as unknown as Parameters<typeof SystemNotes>[0]['api']
  const addWindow = vi.fn()
  const removeWindow = vi.fn()
  const escapeRef = { current: () => false }
  beforeEach(() => {
    vi.clearAllMocks()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    Object.assign(page.globals.document, {
      visibilityState: 'visible',
      getElementById: () => null,
      addEventListener: (name: string, handler: () => void) => { if (name === 'visibilitychange') visibility = handler },
      removeEventListener: () => {},
    })
    Object.assign(page.globals.window, {
      setInterval: (handler: () => void) => { poll = handler; return 1 },
      clearInterval: vi.fn(),
      addEventListener: addWindow,
      removeEventListener: removeWindow,
    })
    root = createRoot(page.place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await page.someTasks(); vi.unstubAllGlobals() })
  const show = async (isOpen: boolean) => { root.render(<SystemNotes api={api} isOpen={isOpen} personal={false} escapeRef={escapeRef} />); await page.someTasks() }
  it('polls only when open and visible and stops when closed', async () => {
    await show(true)
    expect(requests).toHaveBeenCalledTimes(1)
    poll()
    await page.someTasks()
    expect(requests).toHaveBeenCalledTimes(2)
    Object.assign(page.globals.document, { visibilityState: 'hidden' })
    poll()
    visibility()
    expect(requests).toHaveBeenCalledTimes(2)
    Object.assign(page.globals.document, { visibilityState: 'visible' })
    visibility()
    await page.someTasks()
    expect(requests).toHaveBeenCalledTimes(3)
    await show(false)
    expect(page.globals.window.clearInterval).toHaveBeenCalled()
  })
  it('registers beforeunload only when the draft becomes dirty', async () => {
    await show(true)
    expect(addWindow).not.toHaveBeenCalledWith('beforeunload', expect.anything())
    page.place.all().find(node => node.handlers?.id === 'system-notes-edit')!.handlers.onClick()
    await page.someTasks()
    page.place.all().find(node => node.handlers?.id === 'system-notes-text')!.handlers.onChange({ target: { value: 'changed' } })
    await page.someTasks()
    expect(addWindow).toHaveBeenCalledWith('beforeunload', expect.any(Function))
    page.place.all().find(node => node.handlers?.id === 'system-notes-text')!.handlers.onChange({ target: { value: notes.text } })
    await page.someTasks()
    expect(removeWindow).toHaveBeenCalledWith('beforeunload', expect.any(Function))
  })
  it('uses Escape only for a viewed version and clears its handler on unmount', async () => {
    await show(true)
    expect(escapeRef.current()).toBe(false)
    page.place.all().find(node => node.handlers?.id === 'system-notes-version-1')!.handlers.onClick()
    await page.someTasks()
    expect(escapeRef.current()).toBe(true)
    await page.someTasks()
    expect(escapeRef.current()).toBe(false)
    root.unmount()
    expect(escapeRef.current()).toBe(false)
  })
  it('announces a draft only after the page is reopened', async () => {
    await show(true)
    page.place.all().find(node => node.handlers?.id === 'system-notes-edit')!.handlers.onClick()
    await page.someTasks()
    page.place.all().find(node => node.handlers?.id === 'system-notes-text')!.handlers.onChange({ target: { value: 'unsaved' } })
    await page.someTasks()
    expect(page.place.text).not.toContain('Your unsaved changes are still here.')
    await show(false)
    await show(true)
    expect(page.place.text).toContain('Your unsaved changes are still here.')
  })
  it('places the caret at the start of existing notes or below the first outline heading', async () => {
    class TextArea {
      offsetParent = {}
      scrollTop = 50
      focus = vi.fn()
      setSelectionRange = vi.fn()
    }
    vi.stubGlobal('HTMLTextAreaElement', TextArea)
    const field = new TextArea()
    Object.assign(page.globals.document, { getElementById: (id: string) => id === 'system-notes-text' ? field : null })
    await show(true)
    page.place.all().find(node => node.handlers?.id === 'system-notes-edit')!.handlers.onClick()
    await page.someTasks()
    expect(field.setSelectionRange).toHaveBeenLastCalledWith(0, 0)
    expect(field.scrollTop).toBe(0)
    const emptyApi = {
      ...api,
      systemNotes: async () => ({ ...notes, version: 0, text: '', saved: null, writer: null, versions: [] }),
    }
    root.render(<SystemNotes api={emptyApi} isOpen personal={false} escapeRef={escapeRef} />)
    await page.someTasks()
    page.place.all().find(node => node.handlers?.id === 'system-notes-outline')!.handlers.onClick()
    await page.someTasks()
    expect(field.setSelectionRange).toHaveBeenLastCalledWith(9, 9)
  })
})
